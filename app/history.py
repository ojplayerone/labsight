"""History: what the lab looked like over time (2.0.0).

Two kinds of history:
- Proxmox already keeps CPU, memory, disk and network per node and guest (its RRD), so those charts are
  read from Proxmox on demand (connectors/proxmox.fetch_rrd) and nothing is stored here.
- Storage use is recorded here, and Proxmox's RRD fills in the time before Labsight started recording.
- Everything else Labsight sees (UPS, storage and datastore use, disk temperatures and wear, service and
  website response times, container and alert counts) is sampled into SQLite in DASH_DATA_DIR/history.db,
  plus a timeline of events (alerts raised and cleared, backups, migrations, reboots, network events).

Keys and labels are names only, never addresses, like the machine API. Retention: raw samples (one per
`sample_seconds`) for `raw_days`, 5-minute averages with min/max for `five_min_days`, hourly for
`hourly_days`, and a size cap that trims the oldest raw data first. One writer (the app has one worker);
every call runs in a thread so the event loop never waits on the disk.
"""
from __future__ import annotations

import contextlib
import logging
import math
import re
import sqlite3
import threading
import time
from collections.abc import Iterable
from pathlib import Path

log = logging.getLogger("labsight.history")

DEFAULTS = {"sample_seconds": 60, "raw_days": 7, "five_min_days": 90, "hourly_days": 730, "max_mb": 500,
            "network_events": True}
TABLES = (("raw", 0), ("r5", 300), ("r60", 3600))      # table, bucket seconds (0 = as sampled)
MAX_POINTS = 800
RANGES = {"1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400,
          "90d": 90 * 86400, "1y": 365 * 86400, "2y": 730 * 86400}

SCHEMA = """
CREATE TABLE IF NOT EXISTS metric (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, label TEXT NOT NULL,
  unit TEXT NOT NULL, grp TEXT NOT NULL, last REAL);
CREATE TABLE IF NOT EXISTS raw (metric_id INTEGER NOT NULL, ts INTEGER NOT NULL, v REAL NOT NULL,
  PRIMARY KEY (metric_id, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS r5 (metric_id INTEGER NOT NULL, ts INTEGER NOT NULL, v REAL NOT NULL, lo REAL NOT NULL,
  hi REAL NOT NULL, PRIMARY KEY (metric_id, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS r60 (metric_id INTEGER NOT NULL, ts INTEGER NOT NULL, v REAL NOT NULL, lo REAL NOT NULL,
  hi REAL NOT NULL, PRIMARY KEY (metric_id, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS event (id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, kind TEXT NOT NULL,
  level TEXT NOT NULL, text TEXT NOT NULL, ref TEXT NOT NULL UNIQUE);
CREATE INDEX IF NOT EXISTS event_ts ON event (ts);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""

EVENT_KINDS = ("alert", "security", "backup", "migration", "power", "update", "network", "note")
# Kinds the machine API leaves out unless config allows them (physical-security information).
PRIVATE_KINDS = {"security": "include_security", "network": "network_events"}
_ADDR = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b|https?://\S+", re.I)


def config(raw: object) -> dict | None:
    """The history: block from config.yaml with defaults. None when history is turned off."""
    if raw is False:
        return None
    cfg = {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}
    if cfg.get("enabled") is False:
        return None
    cfg["sample_seconds"] = max(15, int(cfg["sample_seconds"]))
    cfg["raw_days"] = max(1.0, float(cfg["raw_days"]))
    cfg["five_min_days"] = max(cfg["raw_days"], float(cfg["five_min_days"]))
    cfg["hourly_days"] = max(cfg["five_min_days"], float(cfg["hourly_days"]))
    cfg["max_mb"] = max(20, int(cfg["max_mb"]))
    return cfg


def clean(text: object, limit: int = 160) -> str:
    """Names only: addresses and URLs become <ip>/<url>, and long text is cut."""
    s = _ADDR.sub(lambda m: "<url>" if m.group(0).lower().startswith("http") else "<ip>", str(text or ""))
    return s.strip()[:limit]


class Store:
    def __init__(self, path: Path, cfg: dict) -> None:
        self.path, self.cfg = Path(path), cfg
        self._lock = threading.Lock()
        self.status: dict = {"ok": False, "error": None, "size_mb": 0.0, "oldest": None, "last_write": None,
                             "trimmed": False}
        self.db = self._open()

    # ------------------------------------------------------------ open / repair
    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        return db

    def _open(self) -> sqlite3.Connection:
        """Open, check and, if the file is damaged, move it aside and start fresh: history is useful, not critical."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            db = self._connect()
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("quick_check failed")
        except sqlite3.DatabaseError as exc:
            with contextlib.suppress(Exception):
                db.close()
            broken = self.path.with_name(f"{self.path.name}.broken-{int(time.time())}")
            for suffix in ("", "-wal", "-shm"):
                p = Path(f"{self.path}{suffix}")
                if p.exists():
                    p.rename(Path(f"{broken}{suffix}"))
            log.error("history: %s, moved the damaged file to %s and started a new one", exc, broken.name)
            db = self._connect()
        db.executescript(SCHEMA)
        self.status["ok"] = True
        return db

    def close(self) -> None:
        with self._lock, contextlib.suppress(Exception):
            self.db.close()

    # ------------------------------------------------------------ writing
    def _metric_id(self, key: str, label: str, unit: str, grp: str) -> int:
        row = self.db.execute("SELECT id, label, unit, grp FROM metric WHERE key = ?", (key,)).fetchone()
        if row:
            if (row[1], row[2], row[3]) != (label, unit, grp):
                self.db.execute("UPDATE metric SET label = ?, unit = ?, grp = ? WHERE id = ?",
                                (label, unit, grp, row[0]))
            return row[0]
        return self.db.execute("INSERT INTO metric (key, label, unit, grp) VALUES (?, ?, ?, ?)",
                               (key, label, unit, grp)).lastrowid

    def write(self, samples: Iterable[tuple[str, str, str, str, float]], ts: float | None = None) -> int:
        """samples: (key, label, unit, group, value). Values that aren't finite numbers are skipped."""
        return self.write_many([(ts if ts is not None else time.time(), samples)])

    def write_many(self, batches: Iterable[tuple[float, Iterable[tuple[str, str, str, str, float]]]]) -> int:
        """Several timestamps in one transaction (demo seeding, tests)."""
        n, ids, last = 0, {}, 0
        with self._lock:
            self.db.execute("BEGIN")
            try:
                for ts, samples in batches:
                    t = int(ts)
                    for key, label, unit, grp, value in samples:
                        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
                            continue
                        if key not in ids:
                            ids[key] = self._metric_id(key, clean(label, 120), unit, clean(grp, 60))
                        self.db.execute("INSERT OR REPLACE INTO raw (metric_id, ts, v) VALUES (?, ?, ?)",
                                        (ids[key], t, float(value)))
                        n += 1
                    last = max(last, t)
                if ids:
                    self.db.executemany("UPDATE metric SET last = MAX(COALESCE(last, 0), ?) WHERE id = ?",
                                        [(last, i) for i in ids.values()])
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        if n:
            self.status["last_write"] = last
        return n

    def add_events(self, events: Iterable[dict]) -> int:
        """events: {ts, kind, level, text, ref}. ref makes them idempotent (a task or alert is stored once)."""
        n = 0
        with self._lock:
            self.db.execute("BEGIN")
            try:
                for e in events:
                    kind = e.get("kind") if e.get("kind") in EVENT_KINDS else "note"
                    level = e.get("level") if e.get("level") in ("critical", "warning", "info", "ok") else "info"
                    cur = self.db.execute(
                        "INSERT OR IGNORE INTO event (ts, kind, level, text, ref) VALUES (?, ?, ?, ?, ?)",
                        (int(e["ts"]), kind, level, clean(e.get("text"), 200), str(e["ref"])[:200]))
                    n += cur.rowcount
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        return n

    def meta(self, key: str, value: str | None = None) -> str | None:
        with self._lock:
            if value is None:
                row = self.db.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
                return row[0] if row else None
            self.db.execute("INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)", (key, value))
            return value

    # ------------------------------------------------------------ upkeep
    def rollup(self, now: float | None = None, since: float | None = None) -> None:
        """Average finished 5-minute buckets from raw, finished hours from r5 (avg of avgs, min of mins, max of maxes).
        Normally only the last few buckets are redone; `since` redoes everything from that time (demo seeding)."""
        now = int(now if now is not None else time.time())
        with self._lock:
            for table, src, size, value, lo, hi in (
                ("r5", "raw", 300, "AVG(v)", "MIN(v)", "MAX(v)"),
                ("r60", "r5", 3600, "AVG(v)", "MIN(lo)", "MAX(hi)"),
            ):
                done = now - now % size            # buckets before this are finished
                self.db.execute(
                    f"INSERT OR REPLACE INTO {table} (metric_id, ts, v, lo, hi) "  # noqa: S608 (fixed table names)
                    f"SELECT metric_id, (ts / {size}) * {size} AS b, {value}, {lo}, {hi} FROM {src} "
                    f"WHERE ts >= ? AND ts < ? GROUP BY metric_id, b",
                    (int(since) if since is not None else done - 2 * size - (6 * 3600 if table == "r60" else 0), done))

    def prune(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        c = self.cfg
        with self._lock:
            self.db.execute("DELETE FROM raw WHERE ts < ?", (now - c["raw_days"] * 86400,))
            self.db.execute("DELETE FROM r5 WHERE ts < ?", (now - c["five_min_days"] * 86400,))
            self.db.execute("DELETE FROM r60 WHERE ts < ?", (now - c["hourly_days"] * 86400,))
            self.db.execute("DELETE FROM event WHERE ts < ?", (now - c["hourly_days"] * 86400,))
            self.db.execute("DELETE FROM metric WHERE last < ? AND id NOT IN (SELECT metric_id FROM r60)",
                            (now - c["hourly_days"] * 86400,))
        self.enforce_cap(now)

    def size_mb(self) -> float:
        total = 0
        for suffix in ("", "-wal"):
            with contextlib.suppress(OSError):
                total += Path(f"{self.path}{suffix}").stat().st_size
        return total / 1024 / 1024

    def _used_mb(self) -> float:
        """Space the data takes (file size minus free pages), so a cap check works before VACUUM."""
        with self._lock:
            pages, free, size = (self.db.execute(f"PRAGMA {p}").fetchone()[0]
                                 for p in ("page_count", "freelist_count", "page_size"))
        return (pages - free) * size / 1024 / 1024

    def enforce_cap(self, now: float | None = None) -> bool:
        """Over max_mb: drop the oldest day of raw samples (keeping at least one day), then of 5-minute data."""
        now = time.time() if now is None else now
        trimmed = False
        for table, keep in (("raw", 86400), ("r5", 7 * 86400), ("r60", 30 * 86400)):
            while self._used_mb() > self.cfg["max_mb"]:
                with self._lock:
                    oldest = self.db.execute(f"SELECT MIN(ts) FROM {table}").fetchone()[0]  # noqa: S608
                    if oldest is None or oldest >= now - keep:
                        break
                    self.db.execute(f"DELETE FROM {table} WHERE ts < ?", (oldest + 86400,))  # noqa: S608
                trimmed = True
        self.status["trimmed"] = trimmed or (self.status["trimmed"] and self._used_mb() > self.cfg["max_mb"] * 0.9)
        return trimmed

    def vacuum(self) -> None:
        with self._lock:
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.db.execute("VACUUM")

    def backup(self, target: Path) -> None:
        """A consistent copy for the host's nightly backup to pick up (a live file copied mid-write may not be)."""
        tmp = target.with_suffix(".tmp")
        dst = sqlite3.connect(tmp)
        try:
            with self._lock:
                self.db.backup(dst)
        finally:
            dst.close()
        tmp.replace(target)

    def refresh_status(self) -> dict:
        with self._lock:
            oldest = self.db.execute("SELECT MIN(m) FROM (SELECT MIN(ts) AS m FROM raw UNION ALL "
                                     "SELECT MIN(ts) FROM r5 UNION ALL SELECT MIN(ts) FROM r60)").fetchone()[0]
            metrics = self.db.execute("SELECT COUNT(*) FROM metric").fetchone()[0]
            events = self.db.execute("SELECT COUNT(*) FROM event").fetchone()[0]
        self.status.update(size_mb=round(self.size_mb(), 1), oldest=oldest, metrics=metrics, events=events,
                           max_mb=self.cfg["max_mb"])
        return self.status

    # ------------------------------------------------------------ reading
    def metrics(self) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT key, label, unit, grp, last FROM metric ORDER BY grp, label").fetchall()
        return [{"key": k, "label": lab, "unit": u, "group": g, "last": last, "source": "labsight"}
                for k, lab, u, g, last in rows]

    def series(self, keys: list[str], start: float, end: float) -> dict:
        """Points for each key between start and end, at most MAX_POINTS per series: [ts, avg, min, max]."""
        span = max(60.0, end - start)
        now = time.time()
        if span <= 2 * 86400 and start >= now - self.cfg["raw_days"] * 86400:
            table, base = "raw", self.cfg["sample_seconds"]
        elif span <= 60 * 86400 and start >= now - self.cfg["five_min_days"] * 86400:
            table, base = "r5", 300
        else:
            table, base = "r60", 3600
        step = max(base, int(math.ceil(span / MAX_POINTS / base)) * base)
        lo, hi = ("MIN(v)", "MAX(v)") if table == "raw" else ("MIN(lo)", "MAX(hi)")
        out = []
        with self._lock:
            for key in keys:
                row = self.db.execute("SELECT id, label, unit, grp FROM metric WHERE key = ?", (key,)).fetchone()
                if not row:
                    continue
                pts = self.db.execute(
                    f"SELECT (ts / {step}) * {step} AS b, AVG(v), {lo}, {hi} FROM {table} "  # noqa: S608
                    "WHERE metric_id = ? AND ts >= ? AND ts <= ? GROUP BY b ORDER BY b",
                    (row[0], int(start), int(end))).fetchall()
                out.append({"key": key, "label": row[1], "unit": row[2], "group": row[3], "source": "labsight",
                            "points": [[b, round(v, 3), round(a, 3), round(z, 3)] for b, v, a, z in pts]})
        return {"step": step, "table": table, "series": out}

    def events(self, start: float, end: float, kinds: Iterable[str] | None = None, limit: int = 500) -> list[dict]:
        kinds = [k for k in (EVENT_KINDS if kinds is None else kinds) if k in EVENT_KINDS]   # [] means none
        if not kinds:
            return []
        marks = ",".join("?" * len(kinds))
        with self._lock:
            rows = self.db.execute(
                f"SELECT ts, kind, level, text FROM event WHERE ts >= ? AND ts <= ? AND kind IN ({marks}) "  # noqa: S608
                "ORDER BY ts DESC LIMIT ?", (int(start), int(end), *kinds, int(limit))).fetchall()
        return [{"ts": t, "kind": k, "level": lv, "text": tx} for t, k, lv, tx in rows]


# ---------------------------------------------------------------- what to record
def _pct(a: object, b: object) -> float | None:
    return a / b * 100 if isinstance(a, (int, float)) and isinstance(b, (int, float)) and b else None


def storage_key(s: dict) -> tuple[str, str]:
    """(key without the field, label) of one Proxmox storage: one series per node, or one in all when it is shared."""
    name, node = s.get("storage"), s.get("node")
    return (f"storage/{name}", str(name)) if s.get("shared") else (f"storage/{name}/{node}", f"{name} ({node})")


def extend_back(own: list[list], older: list[list]) -> list[list]:
    """Labsight's own points, with older ones from Proxmox in front, thinned to about MAX_POINTS."""
    first = own[0][0] if own else math.inf
    pts = [p for p in older if p[0] < first]
    size = math.ceil(len(pts) / MAX_POINTS) if pts else 1
    if size > 1:
        groups = [pts[i:i + size] for i in range(0, len(pts), size)]
        pts = [[g[0][0], round(sum(p[1] for p in g) / len(g), 3), min(p[1] for p in g), max(p[1] for p in g)]
               for g in groups]
    return pts + own


def _num(x: object) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _ups_samples(ups: list[dict] | None) -> list[tuple[str, str, str, str, float | None]]:
    out: list[tuple[str, str, str, str, float | None]] = []
    for u in ups or []:
        n, rt = u.get("name") or "UPS", _num(u.get("runtime_s"))
        out += [(f"ups/{n}/battery", f"{n} battery", "%", "Power", _num(u.get("battery_pct"))),
                (f"ups/{n}/runtime", f"{n} runtime", "min", "Power", rt / 60 if rt is not None else None),
                (f"ups/{n}/load", f"{n} load", "W", "Power", _num(u.get("load_w"))),
                (f"ups/{n}/input_v", f"{n} input voltage", "V", "Power", _num(u.get("input_v"))),
                (f"ups/{n}/on_battery", f"{n} on battery", "bool", "Power",
                 1.0 if u.get("on_battery") else 0.0 if u.get("online") else None)]
    return out


def samples(cache: dict, done: dict[str, float]) -> list[tuple[str, str, str, str, float]]:
    """Metrics from the sources in Labsight's cache. A source is only sampled when it has new data since the
    last call (done: source -> fetched time), so slow sources (disks every 30 min) don't repeat old values."""
    out: list[tuple[str, str, str, str, float | None]] = []

    def fresh(name: str) -> dict | None:
        entry = cache.get(name) or {}
        fetched, data = entry.get("fetched"), entry.get("data")
        if not entry.get("ok") or not data or not fetched or done.get(name) == fetched:
            return None
        done[name] = fetched
        return data

    if px := fresh("proxmox"):
        out.append(("pve/guests_running", "Guests running", "count", "Proxmox",
                    sum(1 for g in px.get("guests", []) if g.get("status") == "running")))
        out.append(("pve/nodes_online", "Nodes online", "count", "Proxmox",
                    sum(1 for n in px.get("nodes", []) if n.get("status") == "online")))
        for s in px.get("storage", []):
            key, name = storage_key(s)
            out.append((f"{key}/used_pct", f"{name} used", "%", "Storage", _pct(s.get("disk"), s.get("maxdisk"))))
            out.append((f"{key}/used", f"{name} used", "B", "Storage", _num(s.get("disk"))))
    if pb := fresh("pbs"):
        for d in pb.get("datastores", []):
            if d.get("error"):
                continue
            out.append((f"pbs/{d.get('store')}/used_pct", f"PBS {d.get('store')} used", "%", "Storage",
                        _pct(d.get("used"), d.get("total"))))
            out.append((f"pbs/{d.get('store')}/used", f"PBS {d.get('store')} used", "B", "Storage",
                        _num(d.get("used"))))
    if un := fresh("unas"):
        for p in un.get("pools", []):
            out.append((f"nas/pool{p.get('number')}/used_pct", f"NAS pool {p.get('number')} used", "%", "Storage",
                        _pct(p.get("usage"), p.get("capacity"))))
            out.append((f"nas/pool{p.get('number')}/used", f"NAS pool {p.get('number')} used", "B", "Storage",
                        _num(p.get("usage"))))
        for d in un.get("disks", []):
            where = f"NAS {'cache' if d.get('cache') else 'bay'} {d.get('slot')}"
            out.append((f"disk/nas/{d.get('slot')}/temp", f"{where} temperature", "°C", "Disks", _num(d.get("temp_c"))))
    if dk := fresh("disks"):
        for d in dk.get("disks", []):
            dev = str(d.get("dev") or d.get("serial") or "disk").removeprefix("/dev/")
            where, key = f"{d.get('node')} {dev}", f"disk/{d.get('node')}/{dev}"
            out.append((f"{key}/temp", f"{where} temperature", "°C", "Disks", _num(d.get("temp_c"))))
            out.append((f"{key}/wear", f"{where} wear", "%", "Disks", _num(d.get("used_pct"))))
    if uf := fresh("unifi"):
        out.append(("unifi/clients", "Network clients", "count", "Network", _num(uf.get("clients"))))
        out += _ups_samples(uf.get("ups"))
    if nt := fresh("nut"):
        out += _ups_samples(nt.get("ups"))
    if sv := fresh("services"):
        for s in sv.get("services", []):
            n = s.get("name")
            out.append((f"service/{n}/ms", f"{n} response", "ms", "Services", _num(s.get("ms"))))
            out.append((f"service/{n}/up", f"{n} up", "bool", "Services", 1.0 if s.get("state") == "up" else 0.0))
    if ws := fresh("websites"):
        for s in ws.get("sites", []):
            http = s.get("http") or {}
            n = s.get("name")
            out.append((f"website/{n}/ms", f"{n} response", "ms", "Websites", _num(http.get("ms"))))
            out.append((f"website/{n}/up", f"{n} up", "bool", "Websites", 1.0 if http.get("state") == "up" else 0.0))
    if pt := fresh("portainer"):
        for inst in pt.get("instances", []):
            cs = [c for h in inst.get("hosts", []) for c in h.get("containers", [])]
            out.append((f"docker/{inst.get('name')}/running", f"{inst.get('name')} containers running", "count",
                        "Containers", sum(1 for c in cs if c.get("state") == "running")))
    return [s for s in out if s[4] is not None]  # type: ignore[misc]


def alert_counts(alerts: list[dict]) -> list[tuple[str, str, str, str, float]]:
    return [(f"alerts/{lv}", f"{lv.capitalize()} alerts", "count", "Alerts",
             float(sum(1 for a in alerts if a.get("level") == lv))) for lv in ("critical", "warning")]


def alert_events(alerts: list[dict], before: dict[str, dict], now: float) -> tuple[list[dict], dict[str, dict]]:
    """Alerts that appeared or cleared since the last look. before/after: id -> {level, title, since}."""
    after = {str(a.get("id")): {"level": a.get("level"), "title": a.get("title") or a.get("text") or "",
                                "kind": "security" if a.get("source") == "protect" else "alert",
                                "since": before.get(str(a.get("id")), {}).get("since", now)}
             for a in alerts if a.get("id") and a.get("level") in ("critical", "warning")}
    events = []
    for aid, a in after.items():
        if aid not in before:
            events.append({"ts": now, "kind": a["kind"], "level": a["level"] or "warning",
                           "text": f"Alert: {a['title']}", "ref": f"alert:{aid}:{int(now)}"})
    for aid, a in before.items():
        if aid not in after:
            events.append({"ts": now, "kind": a.get("kind", "alert"), "level": "ok", "text": f"Cleared: {a['title']}",
                           "ref": f"clear:{aid}:{int(now)}"})
    return events, after


TASKS = {"vzdump": ("backup", "Backup"), "qmigrate": ("migration", "Migrated"), "vzmigrate": ("migration", "Migrated"),
         "hamigrate": ("migration", "HA migration"), "hastart": ("power", "HA start"), "hastop": ("power", "HA stop"),
         "qmstart": ("power", "Started"), "vzstart": ("power", "Started"), "qmstop": ("power", "Stopped"),
         "vzstop": ("power", "Stopped"), "qmshutdown": ("power", "Shut down"), "vzshutdown": ("power", "Shut down"),
         "qmreboot": ("power", "Rebooted"), "vzreboot": ("power", "Rebooted"), "startall": ("power", "Node start-up"),
         "stopall": ("power", "Node shutdown"), "srvreload": ("update", "Service reload"),
         "aptupgrade": ("update", "Packages upgraded")}


def task_events(px: dict) -> list[dict]:
    """Finished Proxmox tasks worth a mark on the timeline (from the cluster task list Labsight already reads)."""
    names = {str(g.get("vmid")): g.get("name") for g in px.get("guests", [])}
    out = []
    for t in px.get("recent_tasks", []):
        kind = TASKS.get(str(t.get("type")))
        if not kind or not t.get("end") or not t.get("upid"):
            continue
        what = names.get(str(t.get("id"))) or (f"guest {t.get('id')}" if t.get("id") else "all guests")
        ok = str(t.get("status")) == "OK"
        text = f"{kind[1]}: {what} on {t.get('node')}" + ("" if ok else f" ({t.get('status')})")
        out.append({"ts": t["end"], "kind": kind[0], "level": "info" if ok else "warning", "text": text,
                    "ref": f"task:{t['upid']}"})
    return out


_NET_KEEP = re.compile(r"DISCONNECT|OFFLINE|LOST|LINK|RESTART|ADOPT|UPGRADE|BLOCK", re.I)


def network_events(rows: list[dict]) -> list[dict]:
    """UniFi system-log events worth keeping: disconnects, links, restarts, upgrades. No roams or connects."""
    out = []
    for e in rows:
        key = str(e.get("key") or "")
        if not _NET_KEEP.search(key) or not isinstance(e.get("time"), (int, float)):
            continue
        level = "warning" if re.search(r"DISCONNECT|OFFLINE|LOST|DOWN", key, re.I) else "info"
        out.append({"ts": e["time"], "kind": "network", "level": level,
                    "text": e.get("text") or e.get("title") or key,
                    "ref": f"net:{e['time']}:{key}:{e.get('client') or e.get('device') or ''}"})
    return out


# ---------------------------------------------------------------- forecast (used by 2.1.0 alerts; tested now)
def forecast_full(points: list[list[float]], limit: float = 100.0, min_days: float = 3.0) -> float | None:
    """When a growing series reaches `limit`, by a least-squares line. None if flat, shrinking or too short."""
    pts = [(p[0], p[1]) for p in points if p[1] is not None]
    if len(pts) < 10 or pts[-1][0] - pts[0][0] < min_days * 86400:
        return None
    n = len(pts)
    mx = sum(t for t, _ in pts) / n
    my = sum(v for _, v in pts) / n
    var = sum((t - mx) ** 2 for t, _ in pts)
    if not var:
        return None
    slope = sum((t - mx) * (v - my) for t, v in pts) / var
    if slope <= 0:
        return None
    when = mx + (limit - my) / slope
    return when if when > pts[-1][0] else None
