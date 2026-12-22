"""Smoke tests: run the app in demo mode and check auth, security headers, data and notes."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from argon2 import PasswordHasher

PASSWORD = "test-password-123"
NOTES = Path(__file__).parent / "fixtures" / "notes"

os.environ.update({
    "DASH_USERNAME": "tester",
    "DASH_PASSWORD_HASH": PasswordHasher().hash(PASSWORD),
    "DASH_DEMO": "true",
    "DASH_COOKIE_SECURE": "false",
    "DASH_CONFIG": str(Path(__file__).parent / "fixtures" / "missing.yaml"),
    "DASH_NOTES_DIR": str(NOTES),
})
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402
from app.main import app  # noqa: E402

HDR = {"X-Requested-With": "homelab-dashboard"}


@pytest.fixture()
def client():
    auth._failures.clear()
    auth._locked_until.clear()
    with TestClient(app) as c:
        yield c


def login(c, password=PASSWORD):
    return c.post("/api/login", json={"username": "tester", "password": password}, headers=HDR)


def test_redirects_to_login_when_signed_out(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/api/data").status_code == 401


def test_security_headers(client):
    r = client.get("/login")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"


def test_post_without_custom_header_is_rejected(client):
    r = client.post("/api/login", json={"username": "tester", "password": PASSWORD})
    assert r.status_code == 403


def test_wrong_password_then_lockout(client):
    for _ in range(auth.MAX_FAILURES):
        assert login(client, "wrong").status_code == 401
    assert login(client).status_code == 429


def test_login_sets_strict_httponly_cookie(client):
    r = login(client)
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_demo_data_after_login(client):
    login(client)
    d = client.get("/api/data").json()
    assert d["demo"] is True
    for src in ("proxmox", "pbs", "portainer", "homeassistant", "unifi", "protect", "github", "services"):
        assert d["sources"][src]["ok"], src
    assert isinstance(d["alerts"], list)


def test_notes_render_without_raw_html_and_block_traversal(client):
    login(client)
    notes = client.get("/api/notes").json()["notes"]
    assert [n["path"] for n in notes] == ["example.md"]
    html = client.get("/api/notes/example.md").json()["html"]
    assert "<script" not in html and "&lt;script&gt;" in html
    assert client.get("/api/notes/../../app/main.py").status_code == 404
    assert client.get("/api/notes/%2e%2e/%2e%2e/LICENSE").status_code == 404


def test_logout(client):
    login(client)
    assert client.post("/api/logout", headers=HDR).status_code == 200
    assert client.get("/api/data").status_code == 401


def test_snapshot_only_for_known_cameras(client):
    assert client.get("/api/protect/snapshot/cam1").status_code == 401  # needs login
    login(client)
    client.get("/api/data")
    r = client.get("/api/protect/snapshot/cam1")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/")
    assert client.get("/api/protect/snapshot/..%2F..%2Fnvrs").status_code == 404
    assert client.get("/api/protect/snapshot/not-a-camera").status_code == 404


def test_public_ip_not_masked_server_side_but_unifi_details_present(client):
    login(client)
    uf = client.get("/api/data").json()["sources"]["unifi"]["data"]
    assert uf["networks"] and uf["wifi"] and uf["client_list"]
    assert any(d["ports"] for d in uf["devices"]) and any(d["radios"] for d in uf["devices"])


def test_layout_roundtrip_and_validation(client, tmp_path, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "LAYOUT_FILE", tmp_path / "layout.json")
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    login(client)
    r = client.post("/api/layout", json={"id": "protect:cameras", "order": ["cam2", "cam1"]}, headers=HDR)
    assert r.status_code == 200 and r.json()["saved"] is True
    assert client.get("/api/layout").json()["layout"]["protect:cameras"] == ["cam2", "cam1"]
    assert (tmp_path / "layout.json").exists()
    assert client.post("/api/layout", json={"id": "../../etc", "order": []}, headers=HDR).status_code == 400
    assert client.post("/api/layout", json={"id": "x", "order": ["a"]}).status_code == 403  # no custom header
    client.post("/api/layout", json={"id": "protect:cameras", "order": []}, headers=HDR)
    assert "protect:cameras" not in client.get("/api/layout").json()["layout"]


def test_updates_are_collected(client):
    login(client)
    ups = client.get("/api/data").json()["updates"]
    sources = {u["source"] for u in ups}
    assert {"proxmox", "unifi", "portainer", "docker", "homeassistant", "github"} <= sources
    assert all(u["help"] for u in ups)


def test_notes_create_edit_delete(client, tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "notes_dir", tmp_path)
    (tmp_path / "runbooks").mkdir()
    login(client)
    new = {"title": "UPS install", "folder": "runbooks", "content": "Plug it in."}
    r = client.post("/api/notes", json=new, headers=HDR)
    assert r.status_code == 200 and r.json()["path"] == "runbooks/UPS-install.md"
    assert (tmp_path / "runbooks" / "UPS-install.md").read_text().startswith("# UPS install")
    assert client.post("/api/notes", json={"title": "UPS install", "folder": "runbooks", "content": ""},
                       headers=HDR).status_code == 409
    bad = {"title": "x", "folder": "../../etc", "content": ""}
    assert client.post("/api/notes", json=bad, headers=HDR).status_code == 400
    assert client.post("/api/notes", json={"title": "!!!", "content": ""}, headers=HDR).status_code == 400
    r = client.put("/api/notes/runbooks/UPS-install.md", json={"content": "# UPS\n\nDone."}, headers=HDR)
    assert r.status_code == 200 and "Done." in (tmp_path / "runbooks" / "UPS-install.md").read_text()
    assert client.put("/api/notes/runbooks/UPS-install.md", json={"content": "x"}).status_code == 403
    assert client.put("/api/notes/../outside.md", json={"content": "x"}, headers=HDR).status_code == 404
    listing = client.get("/api/notes").json()
    assert listing["writable"] and "runbooks" in listing["folders"]
    assert client.delete("/api/notes/runbooks/UPS-install.md", headers=HDR).status_code == 200
    assert not (tmp_path / "runbooks" / "UPS-install.md").exists()


def test_notes_read_only_folder_is_refused(client, tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "notes_dir", tmp_path / "missing")
    login(client)
    assert client.post("/api/notes", json={"title": "x", "content": ""}, headers=HDR).status_code == 409


def test_github_repo_without_workflows():
    """A repo with no Actions runs (e.g. a profile README repo) must not error."""
    import asyncio

    from app.connectors import github

    async def fake_get_json(_c, path, **_params):
        if path.endswith("/actions/runs"):
            return {"total_count": 0, "workflow_runs": []}
        if path.endswith("/pulls") or path.endswith("/dependabot/alerts"):
            return []
        if path.endswith("/releases/latest"):
            raise github.ConnectorError("404")
        return {"name": "profile", "html_url": "https://github.com/u/profile", "default_branch": "main"}

    orig = github.get_json
    github.get_json = fake_get_json
    try:
        out = asyncio.run(github._repo(None, "u/profile"))
    finally:
        github.get_json = orig
    assert out["ci"] is None and out["release"] is None and out["open_prs"] == 0


def test_idle_timeout(client, monkeypatch):
    """Polling does not keep a session alive; only /api/activity does."""
    login(client)
    s = client.get("/api/session").json()
    assert s["idle_seconds"] == int(auth.settings.idle_minutes * 60) > 0
    assert 0 < s["idle_remaining"] <= s["idle_seconds"]

    hdr = {"X-Requested-With": "homelab-dashboard"}
    start = auth.time.time()
    monkeypatch.setattr(auth.time, "time", lambda: start + s["idle_seconds"] - 5)
    assert client.get("/api/data").status_code == 200          # polling: still in, but not extended
    assert client.post("/api/activity", headers=hdr).status_code == 200  # user activity: extended
    monkeypatch.setattr(auth.time, "time", lambda: start + s["idle_seconds"] + 30)
    assert client.get("/api/data").status_code == 200          # alive thanks to the activity
    monkeypatch.setattr(auth.time, "time", lambda: start + 2 * s["idle_seconds"])
    assert client.get("/api/data").status_code == 401          # idle too long: signed out
    assert client.get("/api/session").status_code == 401


def test_profile(client, tmp_path, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "PROFILE_FILE", tmp_path / "profile.json")
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    login(client)
    p = client.get("/api/profile").json()
    assert p["logo"] in p["logos"] and "unifi-proxmox" in p["logos"]
    r = client.post("/api/profile", json={"name": "Oj", "logo": "sunset"}, headers=HDR)
    assert r.status_code == 200 and r.json()["saved"] is True
    d = client.get("/api/data").json()
    assert d["user"] == "Oj" and d["logo"] == "sunset"
    assert (tmp_path / "profile.json").exists()
    assert client.get("/api/login-info").json()["logo"] == "sunset"   # logo only; the name is not public
    assert "Oj" not in client.get("/api/login-info").text
    assert client.post("/api/profile", json={"name": "<script>", "logo": "sunset"}, headers=HDR).status_code == 400
    assert client.post("/api/profile", json={"name": "x", "logo": "nope"}, headers=HDR).status_code == 400
    main._profile.clear()


def test_redirect_is_an_error():
    """A moved resource (e.g. renamed GitHub repo) must show an error, not empty data."""
    import asyncio

    import httpx

    from app.connectors import base

    def handler(request):
        return httpx.Response(301, json={"message": "Moved Permanently"}, headers={"Location": "https://x/new"})

    async def run():
        async with httpx.AsyncClient(base_url="https://x", transport=httpx.MockTransport(handler)) as c:
            await base.get_json(c, "/repos/a/old")

    with pytest.raises(base.ConnectorError, match="moved"):
        asyncio.run(run())


def test_homeassistant_push(client, monkeypatch):
    """HA pushes a summary with a shared secret; no session, no CSRF header, no HA token in Labsight."""
    import asyncio

    from app import main
    from app.connectors import homeassistant

    secret = "s" * 40
    monkeypatch.setattr(main.settings, "demo", False)
    monkeypatch.setattr(main, "lab", {"homeassistant": {"push_token": secret}})
    body = {"version": "2026.12.0", "entity_count": 400, "lights_on": 2, "unavailable": ["sensor.old", "button.x"],
            "entities": [
                {"entity_id": "alarm_control_panel.home_alarm", "state": "disarmed", "name": "Home Alarm"},
                {"entity_id": "person.oj", "state": "home", "name": "Oj"},
                {"entity_id": "binary_sensor.front_door", "state": "off", "name": "Front door", "device_class": "door"},
                {"entity_id": "update.core", "state": "on", "title": "Core",
                 "installed_version": "1", "latest_version": "2"},
            ]}
    url = "/api/push/homeassistant"
    assert client.post(url, json=body).status_code == 401                                   # no secret
    assert client.post(url, json=body, headers={"Authorization": "Bearer wrong"}).status_code == 401
    r = client.post(url, json=body, headers={"Authorization": f"Bearer {secret}"})          # no session needed
    assert r.status_code == 200 and r.json()["entities"] == 4
    assert client.post(url, content=b"x" * (main.MAX_PUSH_BYTES + 1),
                       headers={"Authorization": f"Bearer {secret}"}).status_code == 413
    d = asyncio.run(homeassistant.from_push({}))
    assert d["version"] == "2026.12.0" and d["entity_count"] == 400 and d["unavailable_count"] == 1
    shown = {e["entity_id"] for e in d["entities"]}
    assert shown == {"alarm_control_panel.home_alarm", "person.oj", "binary_sensor.front_door"}
    assert d["updates"][0]["latest"] == "2"
    monkeypatch.setattr(homeassistant, "_push", {"at": 1.0, "data": homeassistant._push["data"]})
    with pytest.raises(homeassistant.ConnectorError, match="no push"):
        asyncio.run(homeassistant.from_push({"stale_after": 60}))
    assert main._push_allowed("10.0.10.136", ["10.0.10.136/32"]) is True
    assert main._push_allowed("10.0.10.99", ["10.0.10.136/32"]) is False


def test_sidebar(client, tmp_path, monkeypatch):
    """Sidebar order/groups/hidden are validated and stored; 'off' stops a source and its alerts."""
    from app import main

    monkeypatch.setattr(main, "SIDEBAR_FILE", tmp_path / "sidebar.json")
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    login(client)
    body = {
        "groups": [
            {"id": "infra", "label": "Infrastructure", "items": ["compute", "vms", "services", "nope", "vms"]},
            {"id": "bad id!", "label": "x", "items": ["github"]},
            {"id": "dash", "label": "<b>", "items": ["overview"]},
        ],
        "children": {"unifi": ["protect", "network", "drive"]},
        "hidden": {"github": "off", "backups": "hide", "overview": "off", "x": "off"},
        "shown": ["home", "github"],
    }
    r = client.post("/api/sidebar", json=body, headers=HDR).json()
    sb = r["sidebar"]
    assert r["saved"] and (tmp_path / "sidebar.json").exists()
    assert sb["groups"] == [{"id": "infra", "label": "Infrastructure", "items": ["compute", "vms", "services"]}]
    assert "children" not in sb
    assert sb["hidden"] == {"github": "off", "backups": "hide"}       # overview can't be hidden
    assert sb["shown"] == ["home"]                                    # hidden wins over shown
    assert main._off_sources() == {"github"}
    d = client.get("/api/data?force=true").json()
    assert "github" not in d["sources"] and "github" in d["configured"]
    assert not [a for a in d["alerts"] if a["source"] == "github"]
    assert "pbs" in d["sources"]                                      # only hidden: still polled
    assert client.post("/api/sidebar", json={}, headers=HDR).json()["sidebar"] == {}   # reset
    assert "github" in client.get("/api/data?force=true").json()["sources"]


def test_sidebar_migrates_unifi_parent(client, tmp_path, monkeypatch):
    """1.9.0: the old "unifi" parent becomes its three pages, in its saved order, in place."""
    from app import main

    monkeypatch.setattr(main, "SIDEBAR_FILE", tmp_path / "sidebar.json")
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    login(client)
    old = {
        "groups": [{"id": "infra", "label": "Infra", "items": ["unifi", "compute", "network"]}],
        "children": {"unifi": ["protect", "network", "drive"]},
        "hidden": {"unifi": "off", "protect": "hide"},
    }
    sb = client.post("/api/sidebar", json=old, headers=HDR).json()["sidebar"]
    assert sb["groups"][0]["items"] == ["protect", "network", "drive", "compute"]
    assert sb["hidden"] == {"protect": "hide", "network": "off", "drive": "off"}   # own setting wins
    assert "unifi" in main._off_sources() and "protect" not in main._off_sources()
    assert main._clean_sidebar({"groups": [{"id": "a", "label": "A", "items": ["unifi"]}]})["groups"][0]["items"] \
        == ["network", "protect", "drive"]


def test_websites_connector(monkeypatch):
    import asyncio

    from app.connectors import base, websites

    async def fake_http(url, want):
        return {"state": "up", "code": 200, "ms": 42, "headers": {h: h != "x-frame-options" for h in want}}

    async def fake_redirect(url):
        return {"url": url, "code": 301, "location": "https://example.com/"}

    monkeypatch.setattr(websites, "_http", fake_http)
    monkeypatch.setattr(websites, "_redirect", fake_redirect)
    monkeypatch.setattr(websites, "_cert_days", lambda host: {"days": 60, "expires": 0, "issuer": "Test CA"})
    cfg = {"sites": [{"name": "ex", "url": "https://example.com", "redirects": ["https://www.example.com"]},
                     {"name": "plain", "url": "http://insecure.example"}]}
    out = asyncio.run(websites.fetch(cfg))
    ok, bad = out["sites"]
    assert ok["http"]["state"] == "up" and ok["cert"]["days"] == 60
    assert ok["http"]["headers"]["x-frame-options"] is False
    assert ok["redirects"][0]["code"] == 301
    assert ok["github"] is None and ok["cloudflare"] is None   # optional parts off without tokens
    assert "https" in bad["error"]
    with pytest.raises(base.ConnectorError):
        asyncio.run(websites.fetch({"sites": []}))


def test_websites_in_demo(client):
    login(client)
    d = client.get("/api/data").json()
    assert d["sources"]["websites"]["ok"]
    assert d["sources"]["websites"]["data"]["sites"][0]["cloudflare"]["domain"]["auto_renew"] is True


def test_smart_parse_and_alerts(monkeypatch):
    """Disk health: NVMe text + ATA attributes parsed; failing/worn/hot disks alert, healthy ones don't."""
    from app import main
    from app.connectors.proxmox import parse_smart

    nvme = parse_smart({"type": "text", "text": "Critical Warning:   0x04\nTemperature:  74 Celsius\n"
                        "Available Spare:  9%\nAvailable Spare Threshold:  10%\nPercentage Used:  85%\n"
                        "Power On Hours:  10,526\nUnsafe Shutdowns:  39\nMedia and Data Integrity Errors:  2\n"
                        "Temperature Sensor 1:  99 Celsius"})
    assert nvme == {"critical_warning": 4, "temp_c": 74, "spare_pct": 9, "spare_threshold_pct": 10, "used_pct": 85,
                    "power_on_hours": 10526, "unsafe_shutdowns": 39, "media_errors": 2}
    ata = parse_smart({"type": "ata", "attributes": [{"id": 5, "raw": "8"}, {"id": "194", "raw": "41 (Min/Max 20/45)"},
                                                     {"id": 197, "raw": "0"}, {"id": "x", "raw": "1"}]})
    assert ata == {"reallocated": 8, "temp_c": 41, "pending": 0}

    healthy = {"node": "oj", "dev": "/dev/nvme1n1", "model": "990 PRO", "used_for": "ZFS", "serial": "S1",
               "type": "nvme",
               "health": "PASSED", "life_left_pct": 99, "used_pct": 1, "temp_c": 38, "spare_pct": 100,
               "spare_threshold_pct": 10, "media_errors": 0, "critical_warning": 0, "unsafe_shutdowns": 5}
    sick = {**healthy, "serial": "S2", "dev": "/dev/nvme0n1", "used_for": "BIOS boot", "health": "FAILED", **nvme}
    monkeypatch.setattr(main, "_unsafe_seen", {})
    monkeypatch.setitem(main._cache, "disks", {"ok": True, "checked": 1, "data": {"disks": [healthy, sick]}})
    texts = {a["text"]: a["level"] for a in main._alerts() if a["source"] == "disks"}
    assert len({t.split(":")[0] for t in texts}) == 1                     # healthy disk: silent
    got = {t.split(": ", 1)[1]: lvl for t, lvl in texts.items()}
    assert got["S.M.A.R.T. health FAILED"] == "critical"
    assert got["NVMe critical warning 0x04"] == "critical"
    assert got["2 media/data integrity error(s)"] == "critical"
    assert got["85% of rated life used"] == "warning"
    assert got["spare blocks at 9% (threshold 10%)"] == "critical"
    assert got["74 °C"] == "warning"
    # a new check with more unsafe shutdowns -> info alert; the next unchanged check clears it
    healthy2 = {**healthy, "unsafe_shutdowns": 7}
    monkeypatch.setitem(main._cache, "disks", {"ok": True, "checked": 2, "data": {"disks": [healthy2]}})
    assert any("unsafe shutdowns 5 → 7" in a["text"] and a["level"] == "info" for a in main._alerts())
    monkeypatch.setitem(main._cache, "disks", {"ok": True, "checked": 3, "data": {"disks": [healthy2]}})
    assert not any("unsafe" in a["text"] for a in main._alerts())
    # unreadable disk list: a warning, not an outage
    monkeypatch.setitem(main._cache, "disks", {"ok": False, "error": "timed out", "data": None})
    assert [a["level"] for a in main._alerts() if a["source"] == "disks"] == ["warning"]


def test_unas_parse_and_alerts(monkeypatch):
    """UniFi Drive: storage answer -> pools/disks without serials; degraded RAID, at-risk and hot drives alert."""
    from app import main
    from app.connectors import unas

    raw = {
        "pools": [{"number": 1, "status": "fullyOperational", "dataStatus": "fullyOperational", "capacity": 100,
                   "usage": 20, "raidGroups": [{"isSSDCache": False, "currentLevel": "raid5", "currentProtection": 1,
                                                "expectedProtection": 1},
                                               {"isSSDCache": True, "currentLevel": "raid0", "currentProtection": 0}],
                   "cache": {"status": "fullyOperational", "mode": "readOnly"},
                   "dataScrubbing": {"status": "idle", "lastTaskRun": {"status": "optimal"}}}],
        "disks": [{"slotId": "1", "type": "HDD", "model": "ST12000", "state": "optimal", "temperature": 29,
                   "powerOnHours": 4552, "badSectorCount": 0, "uncorrectableSectorCount": 0, "riskReasons": "",
                   "serial": "SECRET1", "healthScore": 5}],
        "cacheSlots": [{"slotId": "1", "type": "SSD", "model": "KIOXIA", "state": "optimal", "temperature": 37,
                        "lifeSpan": 99, "serial": "SECRET2"}, {"slotId": "2"}],
    }
    got = unas.parse(raw)
    assert "SECRET" not in str(got)
    assert [d["slot"] for d in got["disks"]] == ["1", "1"] and got["disks"][1]["cache"] is True
    assert got["pools"][0]["raid"] == [{"level": "raid5", "can_lose": 1, "expected_can_lose": 1, "progress": None}]
    assert got["disks"][0]["life_left_pct"] is None and got["disks"][1]["life_left_pct"] == 99
    try:
        unas.parse({"error": "nope"})
        raise AssertionError("should fail")
    except Exception as exc:  # noqa: BLE001
        assert "changed" in str(exc)

    monkeypatch.setitem(main._cache, "unas", {"ok": True, "data": got})
    assert not [a for a in main._alerts() if a["source"] == "unas"]          # healthy: silent

    sick = unas.parse({**raw,
                       "pools": [{**raw["pools"][0], "status": "degraded",
                                  "raidGroups": [{"currentLevel": "raid5", "currentProtection": 0,
                                                  "expectedProtection": 1}]}],
                       "disks": [{**raw["disks"][0], "state": "failed", "riskReasons": ["smartFailure"],
                                  "badSectorCount": 3, "temperature": 52}]})
    monkeypatch.setitem(main._cache, "unas", {"ok": True, "data": sick})
    al = {a["text"].split(": ", 1)[1]: a["level"] for a in main._alerts() if a["source"] == "unas"}
    assert al["degraded (data fullyOperational)"] == "critical"
    assert al["raid5 can lose 0 drive(s), expected 1 (degraded or rebuilding)"] == "critical"
    assert al["failed"] == "critical" and al["at risk (smartFailure)"] == "critical"
    assert al["3 bad sector(s)"] == "warning" and al["52 °C"] == "warning"


def test_thresholds_sustained_overrides_and_vm_memory(monkeypatch):
    """CPU/memory alerts only after for_minutes; per-name overrides; VM memory off by default (page cache)."""
    from app import main

    px = {"cluster": {"quorate": True}, "storage": [], "ha": [], "replication": [], "failed_tasks": [],
          "nodes": [{"name": "oj", "status": "online", "cpu": 0.97, "maxcpu": 20, "mem": 95, "maxmem": 100}],
          "guests": [{"vmid": 100, "name": "vm-docker", "type": "VM", "status": "running", "cpu": 0.2, "mem": 99,
                      "maxmem": 100},
                     {"vmid": 107, "name": "logger", "type": "CT", "status": "running", "cpu": 0.1, "mem": 97,
                      "maxmem": 100}]}
    monkeypatch.setitem(main._cache, "proxmox", {"ok": True, "data": px})
    monkeypatch.setattr(main, "_breach_since", {})
    monkeypatch.setitem(main.lab, "thresholds", {"overrides": {"logger": {"memory": 98}}})
    t0 = 1_000_000.0
    monkeypatch.setattr(main.time, "time", lambda: t0)
    assert not [a for a in main._alerts() if "above" in a["text"]]          # just started: nothing yet
    monkeypatch.setattr(main.time, "time", lambda: t0 + 11 * 60)
    txt = [a["text"] for a in main._alerts() if "above" in a["text"]]
    assert any(t.startswith("Node oj CPU above 90% for 11 min") for t in txt)
    assert any(t.startswith("Node oj memory above 90% for 11 min") for t in txt)
    assert not [t for t in txt if "vm-docker" in t]                          # VM memory off by default
    assert not [t for t in txt if "logger" in t]                             # 97% < override 98%
    px["nodes"][0]["cpu"] = 0.2                                              # recovers -> clock resets
    monkeypatch.setattr(main.time, "time", lambda: t0 + 12 * 60)
    assert not [a for a in main._alerts() if "CPU above" in a["text"]]
    assert "node:oj:cpu" not in main._breach_since


def test_failure_cause_and_snapshot_alerts(monkeypatch):
    from app import main
    from app.connectors import proxmox

    log = ["INFO: starting", "ERROR: unable to get shared lock - ESTALE: Stale file handle"]
    assert "stale NFS" in proxmox.explain(log)
    assert proxmox.explain(["all fine"]) is None
    px = {"cluster": {"quorate": True}, "nodes": [], "guests": [], "storage": [], "ha": [], "replication": [],
          "failed_tasks": [{"type": "vzdump", "id": "", "node": "oj2", "status": "job errors", "time": 1,
                            "cause": proxmox.explain(["ESTALE"])}]}
    now = 2_000_000_000.0
    monkeypatch.setattr(main.time, "time", lambda: now)
    monkeypatch.setitem(main._cache, "proxmox", {"ok": True, "data": px})
    monkeypatch.setitem(main._cache, "pbs", {"ok": True, "data": {"datastores": [], "backups": [
        {"type": "vm", "id": "100", "last": now - 40 * 3600}]}})
    monkeypatch.setitem(main._cache, "snapshots", {"ok": True, "data": {"snapshots": [
        {"vmid": 200, "guest": "ha", "name": "old-one", "time": now - 30 * 86400},
        {"vmid": 200, "guest": "ha", "name": "fresh", "time": now - 86400}]}})
    texts = [a["text"] for a in main._alerts()]
    assert any("failed: job errors — stale NFS file handle" in t for t in texts)
    assert any(t.startswith("Last backup of vm/100 is 40 h old — last backup job failed: stale NFS") for t in texts)
    assert any("Snapshot 'old-one' of ha (200) is 30 days old" in t for t in texts)
    assert not any("'fresh'" in t for t in texts)
    monkeypatch.setitem(main.lab, "proxmox", {**main.lab.get("proxmox", {}), "snapshot_max_age_days": 0})
    assert not any("Snapshot" in a["text"] for a in main._alerts())


def test_guest_io_rates():
    from app.connectors import proxmox

    proxmox._prev.clear()
    r = {"diskread": 1000, "diskwrite": 0, "netin": 5000, "netout": 0}
    assert proxmox._rates("qemu/1", r, 100.0)["netin_bps"] is None              # first sample
    got = proxmox._rates("qemu/1", {**r, "diskread": 3000, "netin": 15000}, 110.0)
    assert got["diskread_bps"] == 200 and got["netin_bps"] == 1000 and got["netout_bps"] == 0
    assert proxmox._rates("qemu/1", {**r, "netin": 10}, 120.0)["netin_bps"] is None   # counter reset (reboot)


def test_index_has_global_search_and_notes_search_api(client):
    login(client)
    page = client.get("/")
    assert page.status_code == 200 and 'id="gsearch"' in page.text
    js = client.get("/static/js/app.js").text
    assert "initGlobalSearch" in js and "unasSection()," in js
    r = client.get("/api/notes?q=example", headers=HDR)
    assert r.status_code == 200 and any(n["path"] == "example.md" for n in r.json()["notes"])


UPS_ROW = {
    "name": "UPS 2U", "model": "USWDA26", "ip": "10.0.0.246", "state": 1, "version": "1.6.9.468",
    "outlet_table": [{"index": i, "relay_group": 1 if i <= 4 else 2, "relay_state": True, "cycle_enabled": False,
                      "name": f"Outlet {i}", "outlet_caps": 65549 if i <= 4 else 65541} for i in range(1, 9)],
    "vbms_table": {"battpool": {"batt_available_cnt": 1, "batteryLevel": 100, "battery_avr_time": -1,
                                "device_total_power_budget": 1000, "device_total_power_output": 140,
                                "device_total_power_factor": 0.6547, "device_output_voltage": 237.6,
                                "device_bypass_voltage": 237.6, "device_output_current": 0.9, "ischarging": True,
                                "readycnt": 1, "timeToRemain": 3440},
                   "bms_run_anomaly": 0, "is_battery_mode": False, "last_self_test_timestamp": 1797003519,
                   "battery_table": []},
    "outlet_power_cycle_on_ac_recovery_enabled": True, "ups_shutdown_remaining_minutes": 10,
    "vbms_override": {"self_test_interval": 2592000},
}


def test_ups_parsed_from_classic_stat_device():
    from app.connectors.unifi import ups_from_stat

    [u] = ups_from_stat([{"name": "switch", "state": 1}, UPS_ROW])
    assert u["battery_pct"] == 100 and u["runtime_s"] == 3440 and u["load_w"] == 140 and u["load_pct"] == 14.0
    assert u["online"] and not u["on_battery"] and u["charging"] and u["shutdown_minutes"] == 10
    assert [o["battery"] for o in u["outlets"]] == [True] * 4 + [False] * 4


def test_ups_alerts():
    from app import main
    from app.connectors.unifi import ups_from_stat

    def run(row, now=1797003519 + 86400):
        out = []
        main._ups_alerts(lambda lvl, src, text, key=None: out.append((lvl, src, text)), ups_from_stat([row])[0], now)
        return out

    assert run(UPS_ROW) == []
    on_batt = {**UPS_ROW, "vbms_table": {**UPS_ROW["vbms_table"], "is_battery_mode": True}}
    [(lvl, src, text)] = run(on_batt)
    assert (lvl, src) == ("warning", "ups") and "on battery" in text and "57 min" in text
    pool = {**UPS_ROW["vbms_table"]["battpool"], "timeToRemain": 600, "batteryLevel": 30}
    low = {**on_batt, "vbms_table": {**on_batt["vbms_table"], "battpool": pool}}
    assert run(low)[0][0] == "critical"
    fault = {**UPS_ROW, "vbms_table": {**UPS_ROW["vbms_table"], "bms_run_anomaly": 3}}
    assert "battery fault" in run(fault)[0][2]
    assert run(UPS_ROW, now=1797003519 + 40 * 86400)[0][0] == "info"  # self-test overdue


def test_unifi_device_without_id_does_not_break_the_source(monkeypatch):
    """Seen 2026-12-14: after IP/DNS changes UniFi listed 4 of 8 devices without an id (KeyError: 'id')."""
    import asyncio
    import contextlib

    from app.connectors import unifi

    calls = []

    async def fake_get_json(_c, path, **_params):
        calls.append(path)
        if path.endswith("/info"):
            return {"applicationVersion": "x"}
        if path.endswith("/sites"):
            return {"data": [{"id": "s1", "name": "Default", "internalReference": "default"}]}
        if path.endswith("/devices"):
            return {"data": [
                {"id": "d1", "name": "Flex", "model": "USW", "state": "ONLINE", "ipAddress": "10.0.0.8",
                 "interfaces": ["ports"]},
                {"name": "Pro XG", "model": "USW Pro XG", "state": "ONLINE", "ipAddress": "10.0.0.7",
                 "macAddress": "aa:bb", "firmwareVersion": "1.0",
                 "interfaces": ["ports"]},  # the list endpoint sends names here, not objects
            ]}
        if path.endswith("/devices/d1"):
            return {"interfaces": {"ports": [{"idx": 1, "state": "UP", "speedMbps": 2500}]}}
        if path.endswith("/clients"):
            return {"data": [], "totalCount": 0}
        return {"data": []}

    @contextlib.asynccontextmanager
    async def fake_client(*_a, **_k):
        yield None

    monkeypatch.setattr(unifi, "get_json", fake_get_json)
    monkeypatch.setattr(unifi, "client", fake_client)
    out = asyncio.run(unifi.fetch({"url": "https://x", "api_key": "k"}))
    by_name = {d["name"]: d for d in out["devices"]}
    assert set(by_name) == {"Flex", "Pro XG"}
    assert by_name["Pro XG"]["id"] == "mac:aa:bb" and by_name["Pro XG"]["ip"] == "10.0.0.7"
    assert by_name["Pro XG"]["ports"] == [] and by_name["Pro XG"]["state"] == "ONLINE"
    assert by_name["Flex"]["ports"][0]["speed"] == 2500
    assert not any("/devices/None" in p for p in calls)
