"""The installed app gets its own idle limit, which can only be shorter than the browser's."""
from __future__ import annotations

import time

import pytest
from conftest import PASSWORD

from app import auth, main
from app.config import settings
from app.second_factor import SecondFactor

H = {"X-Requested-With": "homelab-dashboard"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(auth, "factor", SecondFactor(tmp_path / "auth.json"))
    monkeypatch.setattr(settings, "idle_minutes", 60.0)
    monkeypatch.setattr(settings, "app_idle_minutes", 15.0)
    auth._failures.clear()
    auth._locked_until.clear()
    with TestClient(main.app) as c:
        yield c


def login(c, app):
    r = c.post("/api/login", json={"username": "tester", "password": PASSWORD, "app": app}, headers=H)
    assert r.status_code == 200
    return c.get("/api/session").json()


def test_app_and_browser_limits(client):
    assert login(client, app=True)["idle_seconds"] == 15 * 60
    client.post("/api/logout", headers=H)
    assert login(client, app=False)["idle_seconds"] == 60 * 60
    client.post("/api/logout", headers=H)
    # old clients that don't send the flag are treated as a browser
    r = client.post("/api/login", json={"username": "tester", "password": PASSWORD}, headers=H)
    assert r.status_code == 200 and client.get("/api/session").json()["idle_seconds"] == 3600


def test_app_session_ends_after_its_own_limit(client):
    login(client, app=True)
    token = client.cookies.get(auth.COOKIE_NAME)
    auth._sessions[token].last_active = time.time() - 16 * 60
    assert client.get("/api/data").status_code == 401


def test_app_limit_never_longer(monkeypatch):
    s = auth.Session(user="u", expires=time.time() + 99, last_active=time.time(), app=True)
    monkeypatch.setattr(settings, "idle_minutes", 60.0)
    monkeypatch.setattr(settings, "app_idle_minutes", 120.0)
    assert auth.idle_seconds(s) == 3600
    monkeypatch.setattr(settings, "app_idle_minutes", 0.0)       # app limit off -> browser limit
    assert auth.idle_seconds(s) == 3600
    monkeypatch.setattr(settings, "idle_minutes", 0.0)           # browser limit off -> app limit still applies
    monkeypatch.setattr(settings, "app_idle_minutes", 15.0)
    assert auth.idle_seconds(s) == 900
