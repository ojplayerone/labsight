"""Alert ids, acknowledge/silence, notification events and ntfy messages (1.7.0)."""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import alerting, auth
from app.alerting import AlertState, Notifier, alert_id, build_messages
from app.connectors import proxmox
from app.main import app

HDR = {"X-Requested-With": "homelab-dashboard"}


def login(c):
    r = c.post("/api/login", json={"username": "tester", "password": "test-password-123"}, headers=HDR)
    assert r.status_code == 200


def _a(text, level="warning", source="proxmox", key=None):
    return {"id": alert_id(source, key or text), "level": level, "source": source, "text": text}


@pytest.fixture()
def st(tmp_path):
    s = AlertState(tmp_path / "alerts.json")
    s.fresh = False
    return s


def test_ids_are_stable_with_a_key():
    assert alert_id("pbs", "age:vm/100") == alert_id("pbs", "age:vm/100")
    assert alert_id("pbs", "a") != alert_id("docker", "a")
    assert len(alert_id("x", "y")) == 12


def test_waits_for_delay_then_sends_once(st):
    a = _a("Node oj memory above 90%")
    assert st.evaluate([a], delay=120) == []
    st.active[a["id"]]["first"] -= 121
    ev = st.evaluate([a], delay=120)
    assert [e["kind"] for e in ev] == ["new"]
    assert st.evaluate([a], delay=120) == []          # no repeats


def test_blip_shorter_than_delay_sends_nothing(st):
    a = _a("Cannot reach pbs: timed out", level="critical", source="pbs", key="unreachable")
    st.evaluate([a], delay=120)
    assert st.evaluate([], delay=120) == []           # cleared before it was ever sent: no "resolved" either


def test_worse_and_resolved(st):
    w = _a("TLS expires in 10 day(s)", "warning", "websites", "cert:site")
    st.evaluate([w], delay=0)
    c = _a("TLS expires in 5 day(s)", "critical", "websites", "cert:site")
    assert [e["kind"] for e in st.evaluate([c], delay=0)] == ["worse"]
    assert [e["kind"] for e in st.evaluate([], delay=0)] == ["resolved"]


def test_text_change_with_same_key_is_not_new(st):
    st.evaluate([_a("Last backup of vm/100 is 27 h old", source="pbs", key="age:vm/100")], delay=0)
    assert st.evaluate([_a("Last backup of vm/100 is 28 h old", source="pbs", key="age:vm/100")], delay=0) == []


def test_min_level_and_security_filter(st):
    info = _a("missing header", "info", "websites")
    siren = _a("Siren Front is sounding", "critical", "protect")
    assert st.evaluate([info, siren], delay=0) == []
    assert [e["source"] for e in st.evaluate([siren], delay=0, include_security=True)] == ["protect"]
    crit_only = _a("Storage full", "warning")
    assert st.evaluate([siren, crit_only], delay=0, min_level="critical", include_security=True) == []


def test_ack_suppresses_until_level_changes(st):
    w = _a("Replication 100-0 failing (1x)", key="repl:100-0")
    st.ack(w["id"], "warning")
    assert st.evaluate([w], delay=0) == []
    open_, quiet = st.split([w], ready=True)
    assert open_ == [] and quiet[0]["acked_at"]
    c = {**w, "level": "critical"}
    open_, quiet = st.split([c], ready=True)            # changed: the ack is gone
    assert open_ == [c] and w["id"] not in st.acks
    assert [e["kind"] for e in st.evaluate([c], delay=0)] == ["new"]


def test_ack_dropped_when_alert_clears_but_not_before_ready(st):
    w = _a("x")
    st.ack(w["id"], "warning")
    st.split([], ready=False)
    assert w["id"] in st.acks
    st.split([], ready=True)
    assert w["id"] not in st.acks


def test_mute_hides_and_skips_resolved(st):
    w = _a("y")
    st.evaluate([w], delay=0)                          # sent
    st.mute(w["id"], 4)
    assert st.split([w], ready=True)[1][0]["muted_until"] > time.time()
    assert st.evaluate([], delay=0) == []              # muted: no "resolved" message
    st.mutes[w["id"]]["until"] = time.time() - 1
    assert st.split([w], ready=True)[0] == [w]         # expired


def test_mute_hours_are_clamped(st):
    until = st.mute("abc", 99999)
    assert until <= time.time() + alerting.MAX_MUTE_HOURS * 3600 + 1


def test_first_run_sends_existing_alerts_and_state_survives_restart(tmp_path):
    s = AlertState(tmp_path / "alerts.json")
    assert s.fresh
    a = _a("Node oj3 is offline", "critical", key="node-status:oj3")
    assert [e["kind"] for e in s.evaluate([a], delay=120)] == ["new"]
    again = AlertState(tmp_path / "alerts.json")       # restart
    assert not again.fresh and again.evaluate([a], delay=120) == []


def test_unwritable_state_still_works(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    s = AlertState(blocker / "alerts.json")            # parent is a file: cannot write
    s.ack("abc", "warning")
    assert not s.saved and "abc" in s.acks


def test_messages_single_and_summary():
    ev = [{"kind": "new", "level": "critical", "source": "proxmox", "text": "Node oj is offline\nreally"}]
    m = build_messages(ev, "Lab")
    assert m[0]["priority"] == 5 and "CRITICAL" in m[0]["title"] and "\n" not in m[0]["message"]
    many = [{"kind": "new", "level": "warning", "source": "docker", "text": f"c{i} unhealthy"} for i in range(8)]
    many.append({"kind": "resolved", "level": "warning", "source": "pbs", "text": "old"})
    m = build_messages(many, "Lab", max_per_cycle=5)
    assert len(m) == 1 and m[0]["title"] == "Lab: 8 new alerts, 1 resolved"
    gone = [{"kind": "resolved", "level": "warning", "source": "s", "text": "t"}]
    assert build_messages(gone, "Lab")[0]["priority"] == 2


def test_ntfy_send_uses_json_and_token(monkeypatch):
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url, req.headers.get("authorization"), json.loads(req.content)))
        return httpx.Response(200, json={"id": "x"})

    real = httpx.AsyncClient

    def fake(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(alerting.httpx, "AsyncClient", fake)
    n = Notifier({"ntfy": {"url": "https://ntfy.example/", "topic": "lab-abc", "token": "tk_test", "link": "https://lab"}},
                 "Lab")
    assert n.problems() == []
    asyncio.run(n.deliver([{"kind": "new", "level": "warning", "source": "pbs", "text": "old backup"}]))
    url, authz, body = seen[0]
    assert str(url) == "https://ntfy.example" and authz == "Bearer tk_test"
    assert body["topic"] == "lab-abc" and body["click"] == "https://lab" and body["priority"] == 4
    assert n.sent == 1 and n.last_error is None
    assert n.info()["topic"] == "lab-…" and "tk_" not in json.dumps(n.info())


def test_ntfy_errors_are_recorded(monkeypatch):
    real = httpx.AsyncClient

    def fake(*a, **kw):
        kw["transport"] = httpx.MockTransport(lambda r: httpx.Response(403))
        return real(*a, **kw)

    monkeypatch.setattr(alerting.httpx, "AsyncClient", fake)
    n = Notifier({"ntfy": {"topic": "t"}}, "Lab")
    asyncio.run(n.deliver([{"kind": "new", "level": "warning", "source": "s", "text": "t"}]))
    assert "HTTP 403" in n.last_error


def test_bad_config_is_reported():
    assert Notifier({}, "Lab").problems()
    assert Notifier({"ntfy": {"topic": "a/b"}}, "Lab").problems()
    assert Notifier({"ntfy": {"topic": "ok", "url": "ftp://x"}}, "Lab").problems()


# ---------------------------------------------------------------- API (demo mode)
@pytest.fixture()
def client(tmp_path, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "alert_state", AlertState(tmp_path / "alerts.json"))
    auth._failures.clear()
    auth._locked_until.clear()
    with TestClient(app) as c:
        yield c


def test_api_ack_mute_clear(client):
    login(client)
    d = client.get("/api/data").json()
    assert d["notify"] == {"enabled": False} and d["silenced"] == []
    assert d["alerts"], "demo data should have alerts"
    a = d["alerts"][0]
    ids = lambda key: {x["id"] for x in client.get("/api/data").json()[key]}  # noqa: E731
    assert client.post(f"/api/alerts/{a['id']}/ack", headers=HDR).json()["ok"]
    assert a["id"] in ids("silenced") and a["id"] not in ids("alerts")
    assert client.post(f"/api/alerts/{a['id']}/clear", headers=HDR).json()["ok"]
    assert a["id"] in ids("alerts")
    assert client.post(f"/api/alerts/{a['id']}/mute", headers=HDR, json={"hours": 1}).json()["until"] > time.time()
    assert a["id"] in ids("silenced")


def test_api_guards(client):
    assert client.post("/api/alerts/abcdef123456/ack", headers=HDR).status_code == 401   # not signed in
    login(client)
    assert client.post("/api/alerts/abcdef123456/ack").status_code == 403                # no custom header
    assert client.post("/api/alerts/abcdef123456/ack", headers=HDR).status_code == 404   # unknown alert
    assert client.post("/api/alerts/not-hex/clear", headers=HDR).status_code == 400
    assert client.post("/api/notify/test", headers=HDR).status_code == 409               # not configured


def test_ha_first_push_grace(monkeypatch):
    from app.connectors import homeassistant as ha
    monkeypatch.setitem(ha._push, "data", None)
    monkeypatch.setattr(ha, "_STARTED", time.time())
    with pytest.raises(ha.ConnectorError, match="waiting"):
        asyncio.run(ha.from_push({"stale_after": 180}))
    monkeypatch.setattr(ha, "_STARTED", time.time() - 600)
    with pytest.raises(ha.ConnectorError, match="since Labsight started 10 min"):
        asyncio.run(ha.from_push({"stale_after": 180}))


def test_ha_waiting_is_info(monkeypatch):
    from app import main
    from app.connectors import homeassistant as ha
    monkeypatch.setattr(main.demo, "reminders", list)
    monkeypatch.setattr(main, "_cache", {"homeassistant": {"ok": False, "error": ha.WAITING, "data": None}})
    assert [a["level"] for a in main._alerts()] == ["info"]
    monkeypatch.setattr(main, "_cache", {"homeassistant": {"ok": False, "error": "no push for 5 min", "data": None}})
    assert [a["level"] for a in main._alerts()] == ["critical"]


def test_mcp_connector_and_alerts(monkeypatch):
    from app import main
    from app.connectors import mcp as mcp_conn
    monkeypatch.setattr(main.demo, "reminders", list)

    stats = {"version": "0.2.0", "uptime_seconds": 60, "calls_total": 3, "errors_total": 0,
             "per_tool": {"lab_overview": 3}, "per_day": {"2026-12-10": 3},
             "recent": [{"t": 1.0, "tool": "lab_overview", "ok": True, "ms": 12, "args": "never shown"}],
             "auth_failures": {"total": 7, "last_hour": 6, "last_24h": 7, "last_at": 2.0}}
    seen = []

    def handler(req):
        seen.append((str(req.url), req.headers.get("authorization")))
        return httpx.Response(200, json=stats)

    real = httpx.AsyncClient

    def fake(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", fake)
    data = asyncio.run(mcp_conn.fetch({"url": "http://mcp:8765", "token": "t" * 40}))
    assert seen == [("http://mcp:8765/stats", "Bearer " + "t" * 40)]
    assert "args" not in data["recent"][0] and data["auth_failures"]["last_hour"] == 6
    monkeypatch.setattr(main, "lab", {**main.lab, "mcp": {"url": "x", "token": "y"}})
    monkeypatch.setattr(main, "_cache", {"mcp": {"ok": True, "data": data}})
    assert [(a["level"], a["source"]) for a in main._alerts()] == [("warning", "mcp")]
    monkeypatch.setattr(main, "_cache", {"mcp": {"ok": False, "error": "connection refused", "data": None}})
    assert [a["level"] for a in main._alerts()] == ["warning"]


def test_dropped_console_window_is_not_a_failed_task(monkeypatch):
    now = int(time.time())
    row = {"upid": "UPID:a:1", "node": "a", "id": "", "user": "root@pam", "starttime": now - 60, "endtime": now - 50}
    tasks = [{**row, "type": "vncshell", "status": "command '/usr/bin/termproxy 5900' failed: exit code 1"},
             {**row, "type": "vncproxy", "status": "connection timed out"},
             {**row, "type": "qmigrate", "id": "100", "status": "migration aborted"}]
    api = {"cluster/status": [{"type": "node", "name": "a", "online": 1}], "cluster/resources": [],
           "cluster/ha/status/current": [], "cluster/tasks": tasks}

    def answer(req):
        path = req.url.path.removeprefix("/api2/json/")
        return httpx.Response(200 if path in api else 403, json={"data": api.get(path)})

    monkeypatch.setattr(proxmox, "client", lambda url, headers=None, verify=True: httpx.AsyncClient(
        base_url=url, transport=httpx.MockTransport(answer)))
    d = asyncio.run(proxmox.fetch({"url": "https://pve.example", "token": "x"}))
    assert [t["type"] for t in d["failed_tasks"]] == ["qmigrate"]
    assert "vncshell" in {t["type"] for t in d["recent_tasks"]}               # still in the task list
