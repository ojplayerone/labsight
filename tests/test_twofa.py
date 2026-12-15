"""Two-factor sign-in: setup from the profile, login with a code or a one-time recovery code."""
from __future__ import annotations

import time

import pyotp
import pytest
from conftest import PASSWORD

from app import auth, main
from app.second_factor import SecondFactor, looks_like_recovery, new_recovery_codes

H = {"X-Requested-With": "homelab-dashboard"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(auth, "factor", SecondFactor(tmp_path / "auth.json"))
    auth._failures.clear()
    auth._locked_until.clear()
    with TestClient(main.app) as c:
        yield c


def login(c, otp=""):
    return c.post("/api/login", json={"username": "tester", "password": PASSWORD, "otp": otp}, headers=H)


def code_for(secret, offset=0):
    return pyotp.TOTP(secret).at(time.time() + offset * 30)


def enable(c):
    assert login(c).status_code == 200
    assert c.post("/api/2fa/start", json={"password": "wrong"}, headers=H).status_code == 401
    s = c.post("/api/2fa/start", json={"password": PASSWORD}, headers=H).json()
    assert s["qr"].startswith("<?xml") or "<svg" in s["qr"]
    assert c.post("/api/2fa/enable", json={"code": "000000"}, headers=H).status_code == 400
    r = c.post("/api/2fa/enable", json={"code": code_for(s["secret"])}, headers=H)
    assert r.status_code == 200
    return s["secret"], r.json()["recovery_codes"]


def test_codes_format():
    codes = new_recovery_codes()
    assert len(codes) == 10 and len(set(codes)) == 10
    assert all(looks_like_recovery(c) for c in codes)
    assert not looks_like_recovery("123456")


def test_off_by_default(client):
    assert client.get("/api/login-info").json()["otp"] is False
    assert login(client).status_code == 200


def test_setup_then_login_needs_code(client):
    secret, codes = enable(client)
    assert client.get("/api/login-info").json()["otp"] is True
    st = client.get("/api/2fa").json()
    assert st == {"enabled": True, "source": "app", "recovery_left": 10, "recovery_total": 10, "saved": True}
    client.post("/api/logout", headers=H)
    assert login(client).status_code == 401                       # password only
    assert login(client, "123456").status_code == 401             # wrong code
    assert login(client, code_for(secret, 1)).status_code == 200  # next step is accepted
    client.post("/api/logout", headers=H)
    assert login(client, code_for(secret, 1)).status_code == 401  # replay refused


def test_recovery_code_works_once(client):
    _secret, codes = enable(client)
    client.post("/api/logout", headers=H)
    assert login(client, codes[0].lower().replace("-", " ")).status_code == 200
    assert client.get("/api/2fa").json()["recovery_left"] == 9
    client.post("/api/logout", headers=H)
    assert login(client, codes[0]).status_code == 401


def test_wrong_password_does_not_burn_a_recovery_code(client):
    _secret, codes = enable(client)
    client.post("/api/logout", headers=H)
    r = client.post("/api/login", json={"username": "tester", "password": "nope", "otp": codes[1]}, headers=H)
    assert r.status_code == 401
    assert len(auth.factor.recovery) == 10


def test_new_codes_and_disable_need_password_and_code(client):
    secret, old = enable(client)
    assert client.post("/api/2fa/recovery", json={"password": PASSWORD, "code": "111111"}, headers=H).status_code == 401
    r = client.post("/api/2fa/recovery", json={"password": PASSWORD, "code": old[2]}, headers=H)
    assert r.status_code == 200 and set(r.json()["recovery_codes"]).isdisjoint(old)
    assert client.post("/api/2fa/disable", json={"password": "x", "code": old[3]}, headers=H).status_code == 401
    new = r.json()["recovery_codes"]
    assert client.post("/api/2fa/disable", json={"password": PASSWORD, "code": new[0]}, headers=H).status_code == 200
    assert client.get("/api/2fa").json()["enabled"] is False
    assert (auth.factor.path).read_text().count("totp") == 1      # stored, but empty


def test_env_secret_wins(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    secret = pyotp.random_base32()
    monkeypatch.setattr(auth, "factor", SecondFactor(tmp_path / "auth.json", secret))
    with TestClient(main.app) as c:
        assert login(c).status_code == 401
        assert login(c, code_for(secret)).status_code == 200
        assert c.get("/api/2fa").json()["source"] == "env"
        assert c.post("/api/2fa/start", json={"password": PASSWORD}, headers=H).status_code == 400
        assert c.post("/api/2fa/disable", json={"password": PASSWORD, "code": code_for(secret, 1)},
                      headers=H).status_code == 400


def test_file_is_private_and_holds_no_plain_codes(client):
    _secret, codes = enable(client)
    path = auth.factor.path
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    text = path.read_text()
    assert not any(c.replace("-", "") in text for c in codes)
