"""History (2.0.0): the SQLite store, what gets recorded, events, forecasts and the APIs. Fake data only."""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import demo, history, main
from app.connectors import proxmox

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ADDR = re.compile(r"\d+\.\d+\.\d+\.\d+|([0-9a-f]{2}:){5}|https?://", re.I)


@pytest.fixture()
def store(tmp_path):
    s = history.Store(tmp_path / "h.db", history.config({"max_mb": 20}))
    yield s
    s.close()


def sample(key="ups/A/load", value=100.0, unit="W"):
    return [(key, "A load", unit, "Power", value)]


# ---------------------------------------------------------------- config
def test_config_defaults_and_off():
    assert history.config(False) is None
    assert history.config({"enabled": False}) is None
    c = history.config(None)
    assert c["sample_seconds"] == 60 and c["raw_days"] == 7 and c["five_min_days"] == 90 and c["max_mb"] == 500
    odd = history.config({"sample_seconds": 1, "raw_days": 30, "five_min_days": 2, "max_mb": 1})
    assert odd["sample_seconds"] == 15 and odd["five_min_days"] == 30
    assert odd["hourly_days"] >= 30 and odd["max_mb"] == 20


# ---------------------------------------------------------------- store
def test_write_skips_values_that_are_not_numbers(store):
    n = store.write([("a", "A", "%", "G", 1.5), ("b", "B", "%", "G", float("nan")), ("c", "C", "%", "G", None),
                     ("d", "D", "bool", "G", True), ("e", "E", "%", "G", float("inf"))], ts=1000)
    assert n == 1 and [m["key"] for m in store.metrics()] == ["a"]


def test_series_from_raw_and_downsampled(store):
    now = time.time()
    store.write_many((now - 3600 + i * 60, sample(value=float(i))) for i in range(60))
    d = store.series(["ups/A/load", "missing"], now - 3600, now)
    assert d["table"] == "raw" and len(d["series"]) == 1
    pts = d["series"][0]["points"]
    assert len(pts) == 60 and pts[0][1] == 0 and pts[-1][1] == 59
    wide = store.series(["ups/A/load"], now - 2 * 86400, now)        # still raw, coarser buckets
    assert wide["step"] >= 60 and len(wide["series"][0]["points"]) <= history.MAX_POINTS


def test_rollup_keeps_average_min_and_max(store):
    base = 1_800_000_000 - 1_800_000_000 % 3600
    store.write_many((base + i * 60, sample(value=float(v))) for i, v in enumerate([10, 20, 30, 40, 50] + [0] * 55))
    store.rollup(now=base + 2 * 3600, since=base)
    rows = store.db.execute("SELECT ts, v, lo, hi FROM r5 ORDER BY ts").fetchall()
    assert rows[0] == (base, 30.0, 10.0, 50.0)                      # first 5 minutes: 10..50
    hour = store.db.execute("SELECT v, lo, hi FROM r60").fetchone()
    assert hour[1] == 0 and hour[2] == 50 and 0 < hour[0] < 30


def test_prune_follows_retention(store):
    now = time.time()
    store.write(sample(), ts=now - 10 * 86400)
    store.write(sample(), ts=now - 60)
    store.db.execute("INSERT INTO r5 VALUES (1, ?, 1, 1, 1)", (int(now - 100 * 86400),))
    store.prune(now)
    assert [r[0] for r in store.db.execute("SELECT ts FROM raw")] == [int(now - 60)]
    assert store.db.execute("SELECT COUNT(*) FROM r5").fetchone()[0] == 0


def test_size_cap_trims_oldest_raw_first(store, monkeypatch):
    now = time.time()
    for day in range(5):
        store.write(sample(), ts=now - (5 - day) * 86400)
    sizes = iter([30, 30, 10])                                         # over the 20 MB cap twice, then fine
    monkeypatch.setattr(store, "_used_mb", lambda: next(sizes, 10))
    assert store.enforce_cap(now)
    assert store.status["trimmed"]
    left = [r[0] for r in store.db.execute("SELECT ts FROM raw ORDER BY ts")]
    assert len(left) == 3 and left[0] > now - 4 * 86400


def test_events_are_stored_once_and_filtered(store):
    e = {"ts": 100, "kind": "backup", "level": "info", "ref": "task:1",
         "text": "Backup of 10.1.2.3 via https://x.example/y"}
    assert store.add_events([e, e, {**e, "ref": "task:2", "kind": "bogus", "level": "loud"}]) == 2
    rows = store.events(0, 200)
    assert {r["kind"] for r in rows} == {"backup", "note"} and {r["level"] for r in rows} == {"info"}
    assert "10.1.2.3" not in json.dumps(rows) and "<ip>" in rows[0]["text"] and "<url>" in rows[0]["text"]
    assert store.events(0, 200, ["backup"])[0]["kind"] == "backup" and store.events(0, 200, ["nope"]) == []
    assert store.events(0, 200, []) == []


def test_damaged_file_is_moved_aside(tmp_path):
    p = tmp_path / "h.db"
    p.write_bytes(b"this is not a database" * 100)
    s = history.Store(p, history.config(None))
    assert s.status["ok"] and s.write(sample(), ts=1) == 1
    assert list(tmp_path.glob("h.db.broken-*"))
    s.close()


def test_backup_is_a_readable_copy(store, tmp_path):
    store.write(sample(), ts=5)
    store.backup(tmp_path / "copy.db")
    with sqlite3.connect(tmp_path / "copy.db") as c:
        assert c.execute("SELECT COUNT(*) FROM raw").fetchone()[0] == 1


def test_meta_round_trip(store):
    assert store.meta("x") is None
    store.meta("x", "1")
    assert store.meta("x") == "1"


# ---------------------------------------------------------------- what gets recorded
def demo_cache():
    return {name: {"ok": True, "fetched": 1.0, "data": fn()} for name, fn in demo.SOURCES.items()}


def test_samples_are_names_only_and_only_when_fresh():
    cache, done = demo_cache(), {}
    rows = history.samples(cache, done)
    keys = {r[0] for r in rows}
    assert {"unifi/clients", "pve/guests_running"} <= keys
    assert any(k.startswith("ups/") for k in keys) and any(k.startswith("storage/") for k in keys)
    assert any(k.startswith("service/") for k in keys) and any(k.startswith("disk/") for k in keys)
    assert not [k for k in keys if "/dev/" in k or "//" in k]
    assert not ADDR.search(json.dumps(rows))
    assert all(isinstance(r[4], float | int) for r in rows)
    assert history.samples(cache, done) == []                       # nothing new since the last look
    cache["unifi"]["fetched"] = 2.0
    assert {r[0].split("/")[0] for r in history.samples(cache, done)} <= {"unifi", "ups"}


def test_failed_sources_are_not_sampled():
    cache = demo_cache()
    cache["unifi"]["ok"] = cache["nut"]["ok"] = False      # the two sources that know a UPS
    assert not [r for r in history.samples(cache, {}) if r[0].startswith("ups/")]


def test_alert_events_raise_and_clear():
    a = [{"id": "1", "level": "critical", "source": "proxmox", "text": "Node down"},
         {"id": "2", "level": "warning", "source": "protect", "text": "Doorbell offline"},
         {"id": "3", "level": "info", "source": "homeassistant", "text": "waiting"}]
    ev, state = history.alert_events(a, {}, 100)
    assert [(e["kind"], e["level"]) for e in ev] == [("alert", "critical"), ("security", "warning")]
    assert set(state) == {"1", "2"}
    ev2, state2 = history.alert_events(a[:1], state, 200)
    assert [(e["kind"], e["level"], e["text"]) for e in ev2] == [("security", "ok", "Cleared: Doorbell offline")]
    assert history.alert_events(a[:1], state2, 300)[0] == []
    assert [x[0] for x in history.alert_counts(a)] == ["alerts/critical", "alerts/warning"]


def test_task_events():
    px = {"guests": [{"vmid": 100, "name": "web"}], "recent_tasks": [
        {"upid": "U1", "type": "vzdump", "id": "100", "node": "n1", "status": "OK", "start": 1, "end": 9},
        {"upid": "U2", "type": "qmigrate", "id": "100", "node": "n1", "status": "migration aborted",
         "start": 1, "end": 9},
        {"upid": "U3", "type": "vzdump", "id": "", "node": "n2", "status": "running", "start": 1, "end": None},
        {"upid": "U4", "type": "aptupdate", "id": "", "node": "n2", "status": "OK", "start": 1, "end": 9}]}
    ev = history.task_events(px)
    assert [(e["kind"], e["level"], e["ref"]) for e in ev] == [
        ("backup", "info", "task:U1"), ("migration", "warning", "task:U2")]
    assert ev[0]["text"] == "Backup: web on n1" and "aborted" in ev[1]["text"]


def test_network_events_keep_disconnects_not_roams():
    ev = history.network_events(demo.network_events())
    assert ev and all(e["kind"] == "network" for e in ev)
    assert not [e for e in ev if "roamed" in e["text"]] and {e["level"] for e in ev} <= {"warning", "info"}


# ---------------------------------------------------------------- forecast
def test_forecast():
    day = 86400
    grow = [[i * day / 4, 50 + i * 0.5] for i in range(40)]           # +2 % a day
    when = history.forecast_full(grow)
    assert when and abs(when - 25 * day) < day                       # 69.5 % on day 9.75, +2 %/day: 100 % on day 25
    assert history.forecast_full([[i * day, 50] for i in range(20)]) is None
    assert history.forecast_full([[i * day, 50 - i] for i in range(20)]) is None
    assert history.forecast_full(grow[:5]) is None


# ---------------------------------------------------------------- Proxmox RRD
def test_rrd_values_and_frames():
    assert proxmox.rrd_value("node", "cpu", {"cpu": 0.25}) == 25
    assert proxmox.rrd_value("node", "mem", {"memused": 4, "memtotal": 16}) == 25
    assert proxmox.rrd_value("guest", "mem", {"mem": 1, "maxmem": 4}) == 25
    assert proxmox.rrd_value("guest", "netin", {"netin": "x"}) is None
    assert proxmox.rrd_value("node", "cpu", {"cpu": float("nan")}) is None
    assert [proxmox.rrd_frame(s) for s in (600, 3600, 86400 * 1.01, 7 * 86400, 30 * 86400, 2 * 365 * 86400)] == [
        "hour", "hour", "day", "week", "month", "year"]


def test_storage_rrd_values():
    row = {"used": 25, "total": 100}
    assert proxmox.rrd_value("storage", "used_pct", row) == 25 and proxmox.rrd_value("storage", "used", row) == 25
    # A storage that was offline reports nothing or 0 of 0: a gap in the chart, not an empty disk.
    assert proxmox.rrd_value("storage", "used", {"used": 0, "total": 0}) is None
    assert proxmox.rrd_value("storage", "used_pct", {"time": 1}) is None


def test_extend_back_never_overlaps_and_thins():
    own = [[1000, 5, 4, 6], [1060, 5, 4, 6]]
    older = [[t, 1.0, None, None] for t in (800, 900, 1000, 1030)]
    assert [p[0] for p in history.extend_back(own, older)] == [800, 900, 1000, 1060]
    assert history.extend_back(own, []) == own and history.extend_back([], older) == older
    many = history.extend_back([], [[i, float(i), None, None] for i in range(1440)])
    assert len(many) == 720 and many[0] == [0, 0.5, 0.0, 1.0]


def test_storage_rrd_request(monkeypatch):
    asked = []

    def answer(request):
        asked.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, json={"data": [{"time": 1, "used": 1, "total": 2}, {"time": None}]})

    monkeypatch.setattr(proxmox, "client", lambda url, headers=None, verify=True: httpx.AsyncClient(
        base_url=url, transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(proxmox, "_RRD_CACHE", {})
    cfg = {"url": "https://pve.test", "token": "x"}
    rows = asyncio.run(proxmox.fetch_rrd(cfg, "storage", "pve1", frame="year", storage="tank-zfs"))
    assert rows == [{"time": 1, "used": 1, "total": 2}]
    assert asked == [("/api2/json/nodes/pve1/storage/tank-zfs/rrddata", {"timeframe": "year", "cf": "AVERAGE"})]
    for bad in ("", "../x", "a/b"):
        with pytest.raises(proxmox.ConnectorError):
            asyncio.run(proxmox.fetch_rrd(cfg, "storage", "pve1", storage=bad))


# ---------------------------------------------------------------- API
@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(main, "API_TOKEN", TOKEN)
    monkeypatch.setitem(main.lab, "api", {})
    monkeypatch.setattr(main, "_off_sources", set)
    with TestClient(main.app) as c:
        c.portal.call(main._refresh, True)
        if main.history_store:
            main.history_store.add_events([
                {"ts": time.time() - 60, "kind": "network", "level": "warning", "text": "Doorbell gone",
                 "ref": "t:n"},
                {"ts": time.time() - 60, "kind": "security", "level": "warning", "text": "Window open", "ref": "t:s"},
                {"ts": time.time() - 60, "kind": "backup", "level": "info", "text": "Backup: web", "ref": "t:b"}])
        yield c


def login(c):
    from tests.conftest import PASSWORD
    r = c.post("/api/login", json={"username": "tester", "password": PASSWORD},
               headers={"X-Requested-With": "homelab-dashboard"})
    assert r.status_code == 200


def test_session_api(client):
    assert client.get("/api/history/metrics").status_code == 401
    login(client)
    m = client.get("/api/history/metrics").json()
    assert m["enabled"] and {x["source"] for x in m["metrics"]} == {"labsight", "proxmox"}
    node = next(x["key"] for x in m["metrics"] if x["key"].startswith("pve/node/") and x["key"].endswith("/cpu"))
    own = next(x["key"] for x in m["metrics"] if x["source"] == "labsight")
    d = client.get(f"/api/history?range=7d&keys={node},{own},nope").json()
    assert [s["key"] for s in d["series"]] == [node, own] and all(s["points"] for s in d["series"])
    assert d["to"] - d["from"] == 7 * 86400
    assert client.get("/api/history?range=24h&start=10&end=5").status_code == 400
    ev = client.get("/api/events?range=24h").json()["events"]
    assert {"network", "security", "backup"} <= {e["kind"] for e in ev}
    data = client.get("/api/data").json()["history"]
    assert data["enabled"] and data["sample_seconds"] == 60


def test_machine_api_hides_private_kinds_unless_allowed(client, monkeypatch):
    assert client.get("/api/v1/events").status_code == 401
    kinds = {e["kind"] for e in client.get("/api/v1/events?range=24h", headers=AUTH).json()["events"]}
    assert "backup" in kinds and not kinds & {"network", "security"}
    assert not client.get("/api/v1/events?range=24h&kinds=network", headers=AUTH).json()["events"]
    monkeypatch.setitem(main.lab, "api", {"network_events": True, "include_security": True})
    kinds = {e["kind"] for e in client.get("/api/v1/events?range=24h", headers=AUTH).json()["events"]}
    assert {"network", "security"} <= kinds


def test_machine_api_history_is_address_free(client):
    m = client.get("/api/v1/history/metrics", headers=AUTH).json()["metrics"]
    keys = ",".join(x["key"] for x in m[:12])
    d = client.get(f"/api/v1/history?range=24h&keys={keys}", headers=AUTH)
    assert d.status_code == 200 and d.json()["series"]
    assert not ADDR.search(json.dumps(m)) and not ADDR.search(d.text)
    assert client.get("/api/v1/history?range=24h&start=5&end=1", headers=AUTH).status_code == 400


def _storage(node="pve1", shared=False, name="tank", status="online"):
    return {"nodes": [{"name": "pve1", "status": status}, {"name": "pve2", "status": "online"}],
            "storage": [{"storage": name, "node": node, "shared": shared}, {"storage": name, "node": "pve2",
                                                                            "shared": shared}]}


def test_shared_storage_asks_the_nodes_that_are_up(monkeypatch):
    def nodes(**kw):
        monkeypatch.setitem(main._cache, "proxmox", {"ok": True, "data": _storage(**kw)})
        return {k: m["_nodes"] for k, m in main._storage_metrics().items() if k.endswith("/used")}
    assert nodes(shared=True) == {"storage/tank/used": ["pve1", "pve2"]}
    assert nodes(shared=True, status="offline") == {"storage/tank/used": ["pve2"]}
    assert nodes() == {"storage/tank/pve1/used": ["pve1"], "storage/tank/pve2/used": ["pve2"]}
    assert nodes(status="offline")["storage/tank/pve1/used"] == ["pve1"]      # nobody else has it


def _shared_past(monkeypatch, records):
    async def fetch(cfg, kind, node, frame="day", storage=""):
        x = records[node]
        if isinstance(x, Exception):
            raise x
        return [{"time": t, "used": u, "total": 100} for t, u in x]
    monkeypatch.setattr(main.settings, "demo", False)
    monkeypatch.setitem(main.lab, "proxmox", {"url": "https://pve.test", "token": "x"})
    monkeypatch.setattr(proxmox, "fetch_rrd", fetch)
    monkeypatch.setitem(main._cache, "proxmox", {"ok": True, "data": _storage(shared=True)})
    s = asyncio.run(main._with_storage_past([], ["storage/tank/used"], 0, 1000))[0]
    return [p[:2] for p in s["points"]], s


def test_shared_storage_uses_the_longest_record_and_fills_its_gaps(monkeypatch):
    refused = proxmox.ConnectorError("permission denied")
    # pve1 is first in the list but was installed later; pve2 was down at 300 and reported nothing at 100
    pts, s = _shared_past(monkeypatch, {"pve1": [(300, 31), (400, 41)], "pve2": [(100, None), (200, 20), (400, 40)]})
    assert pts == [[200, 20], [300, 31], [400, 40]]
    assert s["source"] == "proxmox" and not [k for k in s if k.startswith("_")]
    assert _shared_past(monkeypatch, {"pve1": refused, "pve2": [(200, 20)]})[0] == [[200, 20]]
    assert _shared_past(monkeypatch, {"pve1": [], "pve2": [(200, 20)]})[0] == [[200, 20]]
    pts, s = _shared_past(monkeypatch, {"pve1": refused, "pve2": refused})
    assert pts == [] and s["error"] == "permission denied"


def test_storage_chart_continues_proxmox_with_own_samples(client):
    login(client)
    key = "storage/tank/pve1/used_pct"
    now = time.time()
    main.history_store.write([(key, "tank (pve1) used", "%", "Storage", 17.0)], now - 600)
    got = client.get(f"/api/history?range=1y&keys={key}").json()["series"][0]
    times = [p[0] for p in got["points"]]
    assert got["source"] in ("proxmox", "proxmox+labsight") and times == sorted(set(times))
    assert now - times[0] > 100 * 86400                                       # long before Labsight's first sample
    assert not [k for k in got if k.startswith("_")]
    shared = client.get("/api/v1/history?range=90d&keys=storage/nas-files/used", headers=AUTH).json()["series"][0]
    assert shared["points"] and "proxmox" in shared["source"]


def test_storage_chart_survives_a_refusal(client, monkeypatch):
    async def refuse(*a, **k):
        raise proxmox.ConnectorError("permission denied")
    monkeypatch.setattr(main.settings, "demo", False)
    monkeypatch.setitem(main.lab, "proxmox", {"url": "https://pve.test", "token": "x"})
    monkeypatch.setattr(proxmox, "fetch_rrd", refuse)
    now, key = time.time(), "storage/tank/pve1/used"
    own = {"key": key, "label": "l", "unit": "B", "group": "Storage", "source": "labsight",
           "points": [[int(now), 1, 1, 1]]}
    assert asyncio.run(main._with_storage_past([own], [key], now - 86400, now)) == [own]
    alone = asyncio.run(main._with_storage_past([], [key], now - 86400, now))
    assert alone[0]["points"] == [] and alone[0]["error"] == "permission denied"
