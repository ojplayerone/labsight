"""Read-only machine API (GET /api/v1/summary): off by default, bearer token, IP allowlist, no secrets."""
from __future__ import annotations

import json

import pytest

from app import main
from app.connectors.base import ConnectorError

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(main, "API_TOKEN", TOKEN)
    monkeypatch.setitem(main.lab, "api", {})
    with TestClient(main.app) as c:
        yield c


def test_off_without_token(monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(main, "API_TOKEN", "")
    with TestClient(main.app) as c:
        assert c.get("/api/v1/summary", headers=AUTH).status_code == 404


def test_short_token_counts_as_off(monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(main, "API_TOKEN", "short")
    with TestClient(main.app) as c:
        assert c.get("/api/v1/summary", headers={"Authorization": "Bearer short"}).status_code == 404


def test_wrong_or_missing_token(client):
    assert client.get("/api/v1/summary").status_code == 401
    assert client.get("/api/v1/summary", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_ip_allowlist(client, monkeypatch):
    monkeypatch.setitem(main.lab, "api", {"from": ["10.99.0.0/16"]})
    assert client.get("/api/v1/summary", headers=AUTH).status_code == 403


def test_summary_is_curated(client):
    r = client.get("/api/v1/summary", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    for key in ("site", "labsight_version", "sources", "alerts", "updates", "compute", "backups",
                "containers", "network", "websites", "disks"):
        assert key in body, key
    text = json.dumps(body)
    # No addresses, client lists, URLs of internal services or physical-security data by default.
    for banned in ('"ip"', '"mac"', "client_list", '"url"', "192.168.", "protect", "arm_status", "/snapshot/",
                   '"serial"', "/dev/"):
        assert banned not in text, banned


def test_security_data_only_when_enabled(client, monkeypatch):
    monkeypatch.setitem(main.lab, "api", {"include_security": True})
    body = client.get("/api/v1/summary", headers=AUTH).json()
    assert "protect" in body


def test_session_cookie_not_needed_and_not_enough(client):
    # The API ignores the browser session: a logged-in cookie without the bearer token is refused.
    client.post("/api/login", json={"username": "tester", "password": "test-password-123"},
                headers={"X-Requested-With": "homelab-dashboard"})
    assert client.get("/api/v1/summary").status_code == 401


# ---------------------------------------------------------------- 1.18.0 diagnostic detail
def test_summary_has_diagnostic_detail(client):
    c = client.get("/api/v1/summary", headers=AUTH).json()["compute"]
    assert c["ha"]["quorum"] == "OK" and c["ha"]["lrm"] and c["ha"]["services"]
    assert c["replication"] and "last_sync_minutes_ago" in c["replication"][0]
    assert c["recent_tasks"] and c["recent_tasks"][0]["upid"].startswith("UPID:")


def test_task_log_needs_the_token(client):
    upid = client.get("/api/v1/summary", headers=AUTH).json()["compute"]["recent_tasks"][0]["upid"]
    assert client.get("/api/v1/task-log", params={"upid": upid}).status_code == 401
    r = client.get("/api/v1/task-log", params={"upid": upid}, headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["lines"] and body["exitstatus"] == "OK"


def test_task_log_refused_when_api_off(monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(main, "API_TOKEN", "")
    with TestClient(main.app) as c:
        assert c.get("/api/v1/task-log", params={"upid": "UPID:x"}, headers=AUTH).status_code == 404


def test_task_log_rejects_garbage(client):
    for bad in ("../../etc", "UPID:../etc", "UPID:pve1:zz:0:0:vzdump:1:root@pam:"):
        assert client.get("/api/v1/task-log", params={"upid": bad}, headers=AUTH).status_code == 400, bad


def test_machine_api_errors_are_fixed_texts(client, monkeypatch, caplog):
    """The caller hears which source failed and roughly why; paths and details stay in Labsight's log."""
    upid = "UPID:pve1:0000AAAA:0000BBBB:6700CCCC:vzdump:100:root@pam:"
    monkeypatch.setattr(main.settings, "demo", False)
    monkeypatch.setitem(main.lab, "proxmox", {"url": "https://pve.test", "token": "x"})
    monkeypatch.setitem(main.lab, "unifi", {"url": "https://unifi.test", "api_key": "x"})
    monkeypatch.setitem(main.lab, "api", {"network_events": True})
    monkeypatch.setitem(main._cache, "proxmox", {"ok": True, "data": {"nodes": [{"name": "pve1"}]}})
    path = "/api2/json/nodes/pve1/tasks"
    said = {}

    async def fail(*a, **k):
        raise ConnectorError(said["text"])
    monkeypatch.setattr(main.proxmox, "fetch_task_log", fail)
    monkeypatch.setattr(main.unifi, "fetch_events", fail)
    for text, want in ((f"HTTP 403 on {path}: check the token and its permissions", "refused the request"),
                       (f"timeout calling {path}", "can't be reached"),
                       ("connection refused or host unreachable", "can't be reached"),
                       ("ReadTimeout reading the UniFi system log", "can't be reached"),
                       (f"HTTP 500 on {path}", "no usable answer")):
        said["text"] = text
        for url, name in ((f"/api/v1/task-log?upid={upid}", "Proxmox"), ("/api/v1/network-events", "UniFi")):
            r = client.get(url, headers=AUTH)
            detail = r.json()["detail"]
            assert r.status_code == 502 and detail.startswith(name) and want in detail and path not in detail
        assert text in caplog.text
    other = upid.replace("pve1", "elsewhere")
    r = client.get(f"/api/v1/task-log?upid={other}", headers=AUTH)
    assert r.status_code == 400 and r.json()["detail"] == "unknown node in task id"


def test_task_log_post_not_allowed(client):
    assert client.post("/api/v1/task-log", headers=AUTH).status_code in (403, 405)


def test_network_events_off_by_default(client):
    assert client.get("/api/v1/network-events", headers=AUTH).status_code == 404


def test_network_events_when_enabled(client, monkeypatch):
    monkeypatch.setitem(main.lab, "api", {"network_events": True})
    assert client.get("/api/v1/network-events").status_code == 401
    body = client.get("/api/v1/network-events", headers=AUTH).json()
    assert body["total"] >= 3
    text = json.dumps(body)
    assert "192.0.2.15" not in text and "<ip>" in text          # addresses masked
    only = client.get("/api/v1/network-events", params={"match": "doorbell"}, headers=AUTH).json()
    assert only["events"] and all("Doorbell" in e["text"] for e in only["events"])


def test_render_event_uses_names_only():
    from app.connectors.unifi import render_event
    x = {"key": "CLIENT_CONNECTED_WIRELESS_2", "timestamp": 1797700000000, "category": "CLIENT_DEVICES",
         "title_raw": "WiFi Client Connected",
         "message_raw": "{CLIENT} connected to {WLAN} on {DEVICE}. IP: {IP}",
         "parameters": {"CLIENT": {"name": "Garden Cam", "ip": "192.0.2.19", "hostname": "x"},
                        "WLAN": {"id": "w", "name": "Cameras"},
                        "DEVICE": {"name": "AP Hall", "ip": "192.0.2.6", "model": "AP1"},
                        "IP": {"name": "192.0.2.19"},
                        "NETWORK": {"name": "Security", "subnet": "192.0.2.0/24", "vlan_id": 2}}}
    e = render_event(x)
    assert e["text"] == "Garden Cam connected to Cameras on AP Hall. IP: <ip>"
    assert e["time"] == 1797700000 and e["client"] == "Garden Cam" and e["wlan"] == "Cameras"
    assert "192.0.2." not in json.dumps(e)
