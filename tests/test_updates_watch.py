"""Update notifications: seeded silently, new ones once, remembered across restarts."""
from __future__ import annotations

from app.updates_watch import FORGET_SECONDS, UpdateWatch, build_message, update_key

PVE = {"source": "proxmox", "name": "Node oj", "detail": "2 packages",
       "items": [{"name": "pve-manager", "latest": "9.3.2"}, {"name": "libc6", "latest": "2.41-1"}]}
HA = {"source": "homeassistant", "name": "Home Assistant Core", "current": "2026.12.1", "latest": "2026.12.2"}
IMG = {"source": "docker", "name": "jellyfin", "detail": "jellyfin/jellyfin on vm-docker"}


def test_first_run_is_silent_then_only_new(tmp_path):
    w = UpdateWatch(tmp_path / "seen.json")
    assert w.check([PVE, HA], now=1000) == []
    assert w.check([PVE, HA], now=1030) == []
    assert w.check([PVE, HA, IMG], now=1060) == [IMG]
    # a restart remembers what was seen
    w2 = UpdateWatch(tmp_path / "seen.json")
    assert w2.check([PVE, HA, IMG], now=1090) == []


def test_new_version_or_package_set_is_new(tmp_path):
    w = UpdateWatch(tmp_path / "seen.json")
    w.check([PVE, HA], now=0)
    ha2 = {**HA, "latest": "2026.12.3"}
    pve2 = {**PVE, "items": PVE["items"] + [{"name": "proxmox-kernel-6.17", "latest": "6.17.4-2"}]}
    assert update_key(pve2) != update_key(PVE)
    assert w.check([pve2, ha2], now=10) == [pve2, ha2]


def test_short_dropouts_dont_repeat_but_old_ones_are_forgotten(tmp_path):
    w = UpdateWatch(tmp_path / "seen.json")
    w.check([HA], now=0)
    assert w.check([], now=60) == []            # source briefly down
    assert w.check([HA], now=120) == []         # back: not announced again
    w.check([], now=120 + FORGET_SECONDS + 1)    # gone for over a week
    assert w.check([HA], now=120 + FORGET_SECONDS + 2) == [HA]


def test_message():
    assert build_message([], "Lab", 3) is None
    m = build_message([HA, IMG], "Home Lab", 5)
    assert m["title"] == "Home Lab: 2 new updates"
    assert "Home Assistant: Home Assistant Core (2026.12.1 → 2026.12.2)" in m["message"]
    assert "5 updates pending" in m["message"]
    many = build_message([{**IMG, "name": f"c{i}"} for i in range(20)], "L", 20)
    assert "… and 8 more" in many["message"]
