"""GET /api/v1/topology: the compact, address-free form of the maps."""
from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from app import main, topology_api

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
LAYERS = ("network", "compute", "storage", "power")


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(main, "API_TOKEN", TOKEN)
    monkeypatch.setitem(main.lab, "api", {})
    monkeypatch.setattr(main, "_off_sources", set)
    with TestClient(main.app) as c:
        c.portal.call(main._refresh, True)
        yield c


def get(c, layer):
    r = c.get(f"/api/v1/topology?layer={layer}", headers=AUTH)
    assert r.status_code == 200
    return r.json()


def test_gate(client, monkeypatch):
    assert client.get("/api/v1/topology").status_code == 401
    assert client.get("/api/v1/topology", headers={"Authorization": "Bearer x"}).status_code == 401
    assert client.get("/api/v1/topology?layer=nope", headers=AUTH).status_code == 422
    assert client.post("/api/v1/topology", headers=AUTH).status_code in (401, 403, 405)
    monkeypatch.setattr(main, "API_TOKEN", "")
    assert client.get("/api/v1/topology", headers=AUTH).status_code == 404


@pytest.mark.parametrize("layer", LAYERS)
def test_no_addresses_or_ids(client, layer):
    t = get(client, layer)
    assert t["ok"] and t["nodes"] and t["links"]
    text = json.dumps(t)
    assert not re.search(r"\d+\.\d+\.\d+\.\d+|([0-9a-f]{2}:){5}|https?://|<ip>|\"(dev|end|grp|guest|st):", text)
    known = {n["name"] for n in t["nodes"]}
    assert {x for e in t["links"] for x in (e["from"], e["to"])} <= known


def test_clients_are_only_counted(client):
    raw = main._network_map()
    names = {c["name"] for g in raw["groups"] for c in g["clients"]}
    for layer in ("network", "power"):
        text = json.dumps(get(client, layer))
        assert "Garage Camera" in names and not [n for n in names if f'"{n}"' in text]
    t = get(client, "network")
    assert sum(n.get("clients", 0) for n in t["nodes"]) == sum(g["count"] for g in raw["groups"]) and not t["groups"]


def test_content(client):
    net = get(client, "network")
    assert any(e["status"] == "blocked" for e in net["links"]) and net["problems"]
    slow = next(e for e in net["links"] if e["status"] == "slow")
    assert slow["possible_mbps"] > slow["speed_mbps"]
    comp = get(client, "compute")
    assert any("caddy" == m["name"] for g in comp["groups"] for m in g["members"])
    assert any(str(n.get("info", {}).get("Last backup", "")).endswith("ago") for n in comp["nodes"])
    power = get(client, "power")
    ups = next(n for n in power["nodes"] if n["type"] == "ups")
    assert ups["under"] == "Mains" and ups["info"]["Battery"].endswith("%")


def test_same_pool_on_every_node_is_told_apart(client):
    t = get(client, "storage")
    names = [n["name"] for n in t["nodes"]]
    assert len(names) == len(set(names)) and [n for n in names if n.endswith(")")]
    assert all(e["from"] != e["to"] for e in t["links"])
    assert {g["on"] for g in t["groups"] if g["label"] == "Guest disks"} <= set(names)


def test_free_text_is_redacted():
    node = {"id": "a", "type": "pc", "name": "box 192.0.2.7", "info": [["Seen", 1000, "ago"], ["Used", [1, 4], "of"],
                                                                      ["None", None], ["Empty", [None, 0], "of"]]}
    t = topology_api.compact({"layer": "compute", "layers": [], "ok": False, "error": "GET https://nas.example/ failed",
                              "fetched": None, "summary": "", "nodes": [node], "edges": [], "groups": [],
                              "problems": [{"level": "warn", "text": "02:00:00:00:00:01 is down"}], "notes": []}, 1600)
    assert t["nodes"][0] == {"name": "box <ip>", "type": "pc", "info": {"Seen": "10 min ago", "Used": "25% used"}}
    assert t["error"] == "GET <url> failed" and t["problems"][0]["text"] == "<mac> is down"
