"""Passkeys: register from the security window, sign in with one, remove it.

A tiny software authenticator (P-256 key, "none" attestation) plays the phone's part, so the real
py_webauthn verification runs end to end."""
from __future__ import annotations

import hashlib
import json
import secrets
import struct

import cbor2
import pytest
from conftest import PASSWORD
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from app import auth, main
from app.passkeys import Passkeys, b64u, unb64u
from app.second_factor import SecondFactor

H = {"X-Requested-With": "homelab-dashboard"}
RP = "labsight.home.arpa"
ORIGIN = f"https://{RP}:8443"


class SoftKey:
    """Acts like Face ID / Touch ID: user present + verified."""

    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cid = secrets.token_bytes(16)
        self.count = 0

    def _cose(self) -> bytes:
        n = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})

    @staticmethod
    def _client(kind: str, challenge: str, origin: str) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin, "crossOrigin": False}).encode()

    def create(self, options: dict, origin: str = ORIGIN, rp: str = RP) -> dict:
        auth_data = (hashlib.sha256(rp.encode()).digest() + bytes([0x45]) + struct.pack(">I", 0) + bytes(16)
                     + struct.pack(">H", len(self.cid)) + self.cid + self._cose())
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        return {"id": b64u(self.cid), "rawId": b64u(self.cid), "type": "public-key",
                "response": {"clientDataJSON": b64u(self._client("webauthn.create", options["challenge"], origin)),
                             "attestationObject": b64u(att), "transports": ["internal", "hybrid"]},
                "clientExtensionResults": {}}

    def get(self, options: dict, user_handle: str, origin: str = ORIGIN, flags: int = 0x05) -> dict:
        self.count += 1
        auth_data = hashlib.sha256(RP.encode()).digest() + bytes([flags]) + struct.pack(">I", self.count)
        client = self._client("webauthn.get", options["challenge"], origin)
        sig = self.key.sign(auth_data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.cid), "rawId": b64u(self.cid), "type": "public-key",
                "response": {"clientDataJSON": b64u(client), "authenticatorData": b64u(auth_data),
                             "signature": b64u(sig), "userHandle": user_handle},
                "clientExtensionResults": {}}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(auth, "factor", SecondFactor(tmp_path / "auth.json"))
    monkeypatch.setattr(main, "passkeys", Passkeys(tmp_path / "passkeys.json", RP, "tester"))
    auth._failures.clear()
    auth._locked_until.clear()
    with TestClient(main.app) as c:
        yield c


def sign_in(c):
    r = c.post("/api/login", json={"username": "tester", "password": PASSWORD, "otp": ""}, headers=H)
    assert r.status_code == 200


def register(c, dev: SoftKey, name="iPhone") -> dict:
    s = c.post("/api/passkeys/register/start", json={"password": PASSWORD}, headers=H)
    assert s.status_code == 200, s.text
    opts = s.json()["options"]
    assert opts["rp"]["id"] == RP
    assert opts["authenticatorSelection"]["userVerification"] == "required"
    r = c.post("/api/passkeys/register/finish", json={"credential": dev.create(opts), "name": name}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def test_register_sign_in_and_remove(client, tmp_path):
    dev = SoftKey()
    assert client.get("/api/login-info").json()["passkey"] is None
    sign_in(client)
    st = register(client, dev)
    assert [k["name"] for k in st["keys"]] == ["iPhone"]
    assert client.get("/api/login-info").json()["passkey"] == RP
    saved = json.loads((tmp_path / "passkeys.json").read_text())
    assert saved["keys"][0]["id"] == b64u(dev.cid) and "public_key" in saved["keys"][0]

    client.post("/api/logout", headers=H)
    assert client.get("/api/data").status_code == 401
    s = client.post("/api/passkey/login/start", headers=H).json()
    handle = b64u(main.passkeys.user_id)
    r = client.post("/api/passkey/login/finish", json={"id": s["id"], "credential": dev.get(s["options"], handle)},
                    headers=H)
    assert r.status_code == 200, r.text
    assert client.get("/api/data").status_code == 200
    assert main.passkeys.keys[0]["last_used"] and main.passkeys.keys[0]["sign_count"] == 1

    # removing needs the password
    cid = b64u(dev.cid)
    assert client.post(f"/api/passkeys/{cid}/remove", json={"password": "nope"}, headers=H).status_code == 401
    assert client.post(f"/api/passkeys/{cid}/remove", json={"password": PASSWORD}, headers=H).status_code == 200
    assert main.passkeys.keys == []


def test_challenge_works_once_and_bad_signatures_fail(client):
    dev, other = SoftKey(), SoftKey()
    sign_in(client)
    register(client, dev)
    client.post("/api/logout", headers=H)
    handle = b64u(main.passkeys.user_id)

    s = client.post("/api/passkey/login/start", headers=H).json()
    cred = dev.get(s["options"], handle)
    body = {"id": s["id"], "credential": cred}
    assert client.post("/api/passkey/login/finish", json=body, headers=H).status_code == 200
    client.post("/api/logout", headers=H)
    # replay of the same answer: the challenge is gone
    assert client.post("/api/passkey/login/finish", json=body, headers=H).status_code == 401

    # wrong origin (a phishing site), unknown key, no user verification
    for build in (lambda o: dev.get(o, handle, origin="https://evil.example"),
                  lambda o: other.get(o, handle),
                  lambda o: dev.get(o, handle, flags=0x01)):
        s = client.post("/api/passkey/login/start", headers=H).json()
        r = client.post("/api/passkey/login/finish", json={"id": s["id"], "credential": build(s["options"])}, headers=H)
        assert r.status_code == 401
    assert client.get("/api/data").status_code == 401


def test_registration_needs_password_and_code_when_2fa_on(client, monkeypatch):
    import pyotp
    sign_in(client)
    secret = pyotp.random_base32()
    auth.factor.enable(secret, 0)
    r = client.post("/api/passkeys/register/start", json={"password": PASSWORD}, headers=H)
    assert r.status_code == 401
    r = client.post("/api/passkeys/register/start", json={"password": PASSWORD, "code": pyotp.TOTP(secret).now()},
                    headers=H)
    assert r.status_code == 200


def test_registration_refuses_wrong_origin_and_duplicates(client):
    dev = SoftKey()
    sign_in(client)
    opts = client.post("/api/passkeys/register/start", json={"password": PASSWORD}, headers=H).json()["options"]
    r = client.post("/api/passkeys/register/finish",
                    json={"credential": dev.create(opts, origin="https://10.0.0.5:8443"), "name": "x"}, headers=H)
    assert r.status_code == 400
    register(client, dev)
    opts = client.post("/api/passkeys/register/start", json={"password": PASSWORD}, headers=H).json()["options"]
    assert [c["id"] for c in opts["excludeCredentials"]] == [b64u(dev.cid)]
    r = client.post("/api/passkeys/register/finish", json={"credential": dev.create(opts), "name": "again"}, headers=H)
    assert r.status_code == 400


def test_off_without_a_host_name(tmp_path):
    pk = Passkeys(tmp_path / "p.json", "", "tester")
    assert not pk.available and not pk.enabled
    assert not Passkeys(tmp_path / "p.json", "192.168.1.50", "tester").available
    with pytest.raises(ValueError):
        pk.registration_options("s")
    assert unb64u(b64u(b"\x00\xff\x10")) == b"\x00\xff\x10"


def test_login_start_without_passkeys(client):
    r = client.post("/api/passkey/login/start", headers=H)
    assert r.status_code == 400 and r.json() == {"detail": "No passkeys are set up."}


def test_manifest_is_public(client):
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m["display"] == "standalone" and any(i["purpose"] == "maskable" for i in m["icons"])
    assert all("/icons/aurora-" in i["src"] for i in m["icons"]) and m["background_color"] == "#f3f5f9"
    for i in m["icons"]:
        assert client.get(i["src"]).status_code == 200


def test_manifest_follows_theme_and_logo(client):
    from app.main import APP_ICONS
    m = client.get("/manifest.webmanifest?icon=midnight&theme=dark").json()
    assert all("/icons/midnight-" in i["src"] for i in m["icons"]) and m["theme_color"] == "#0a0e16"
    for v in APP_ICONS:                                  # every variant has all its files
        for size in ("180", "192", "512", "maskable"):
            assert client.get(f"/static/img/icons/{v}-{size}.png").status_code == 200, (v, size)
    # anything unexpected falls back to the default, never into a path
    m = client.get("/manifest.webmanifest?icon=../../etc/passwd&theme=x").json()
    assert all("/icons/aurora-" in i["src"] for i in m["icons"])
