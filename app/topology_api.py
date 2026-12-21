"""The topology maps in a compact form for machine clients (GET /api/v1/topology).

Follows the summary's promise: names, links and states only. No addresses, no internal ids, and no
client names: phones, cameras and other clients of a switch or access point become one number.
"""
from __future__ import annotations

import time
from collections import Counter
from typing import Any

from .redact import redact

CLIENT_LAYERS = {"network", "power"}      # their groups hold UniFi clients, so members stay out
NAMED_IN_POWER = {"outlet"}               # except outlets, which are the UPS's own


def _age(ts: float, now: float) -> str:
    s = max(0, now - ts)
    return f"{s / 60:.0f} min ago" if s < 5400 else f"{s / 3600:.0f} h ago" if s < 172800 else f"{s / 86400:.0f} d ago"


def _row(value: Any, unit: str | None, now: float) -> Any:
    if unit == "ago" and isinstance(value, (int, float)):
        return _age(value, now)
    if unit == "of" and isinstance(value, (list, tuple)) and len(value) == 2:
        return f"{100 * value[0] / value[1]:.0f}% used" if value[0] is not None and value[1] else None
    return redact(value, 200) if isinstance(value, str) else value if isinstance(value, (int, float)) else None


def _info(rows: Any, now: float) -> dict:
    out = {str(r[0]): _row(r[1], r[2] if len(r) > 2 else None, now) for r in rows or [] if r}
    return {k: v for k, v in out.items() if v is not None}


def _slim(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", {}, [], False)}


def _text(v: Any) -> str | None:
    return redact(str(v).replace("\n", " · "), 200) if v else None


def _names(nodes: list[dict]) -> dict[str, str]:
    """id -> name. Names used twice (one storage pool per node) get their parent's name, so links stay readable."""
    plain = {n["id"]: redact(n.get("name"), 120) for n in nodes}
    seen = Counter(plain.values())
    return {n["id"]: f"{plain[n['id']]} ({plain[n['parent']]})" if seen[plain[n["id"]]] > 1
            and n.get("parent") in plain else plain[n["id"]] for n in nodes}


def compact(t: dict, now: float | None = None) -> dict:
    now = now or time.time()
    layer = t["layer"]
    names = _names(t["nodes"])
    clients: dict[str, int] = {}
    groups = []
    for g in t["groups"]:
        if layer in CLIENT_LAYERS and g.get("unit") not in NAMED_IN_POWER:
            if layer == "network":
                clients[g["parent"]] = clients.get(g["parent"], 0) + g["count"]
                continue
            members = None
        else:
            members = [_slim({"name": redact(c.get("name"), 120), "detail": _text(c.get("detail")),
                              "problem": bool(c.get("bad"))}) for c in g["clients"]]
        groups.append(_slim({"on": names.get(g["parent"]), "label": _text(g["label"]), "count": g["count"],
                             "down": g.get("down"), "members": members}))
    nodes = [_slim({"name": names[n["id"]], "type": n["type"], "under": names.get(n.get("parent")),
                    "state": _text(n.get("state")), "health": n.get("health"), "model": _text(n.get("model")),
                    "clients": clients.get(n["id"]), "info": _info(n.get("info"), now)}) for n in t["nodes"]]
    links = [_slim({"from": names.get(e["source"]), "to": names.get(e["target"]), "from_port": e.get("source_port"),
                    "to_port": e.get("target_port"), "speed_mbps": e.get("speed"),
                    "possible_mbps": e.get("max") if e.get("status") == "slow" else None, "poe_w": e.get("poe_w"),
                    "kind": e.get("kind"), "status": e.get("status"), "label": _text(e.get("text")),
                    "extra": bool(e.get("extra")), "warning_hidden": bool(e.get("muted")),
                    "info": _info(e.get("info"), now)}) for e in t["edges"]]
    fetched = t.get("fetched")
    return {"layer": layer, "layers": t["layers"], "ok": t["ok"], "error": _text(t.get("error")),
            "age_seconds": int(now - fetched) if isinstance(fetched, (int, float)) else None,
            "summary": _text(t["summary"]), "nodes": nodes, "links": links, "groups": groups,
            "problems": [{"level": p.get("level"), "text": redact(p.get("text"), 300)} for p in t["problems"]],
            "notes": [redact(x, 300) for x in t["notes"]]}
