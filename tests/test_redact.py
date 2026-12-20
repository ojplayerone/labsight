"""Addresses never leave the machine API in free text (task logs, network events)."""
from app.connectors.proxmox import UPID_RE
from app.redact import redact


def test_removes_addresses():
    s = redact("mount 192.0.2.63:/volume/x from aa:bb:cc:dd:ee:ff via https://nas.example/api fe80::1 and 2001:db8::5")
    for leaked in ("192.0.2.63", "aa:bb:cc", "https://", "fe80::1", "2001:db8"):
        assert leaked not in s, leaked
    assert "<ip>" in s and "<mac>" in s and "<url>" in s and "<ipv6>" in s


def test_keeps_times_names_and_sizes():
    s = redact("2026-12-19 18:13:01 INFO: Finished Backup of VM 100 (00:01:38) on pve3, 32.0 GiB")
    assert "18:13:01" in s and "00:01:38" in s and "pve3" in s and "32.0 GiB" in s


def test_caps_length():
    assert len(redact("x" * 1000, 50)) <= 51


def test_upid_validation():
    good = "UPID:pve2:0004B1A2:01C3D4E5:6765A1B2:vzdump:108:root@pam:"
    assert UPID_RE.match(good).group(1) == "pve2"
    assert UPID_RE.match("UPID:pve1:0004B1A2:01C3D4E5:6765A1B2:aptupdate::root@pam!token:")
    for bad in ("UPID:../x:0:0:0:a:b:c:", "UPID:pve1:zz:01C3D4E5:6765A1B2:vzdump:1:root@pam:",
                "UPID:pve1:0004B1A2:01C3D4E5:6765A1B2:vzdump:1/2:root@pam:", "nope"):
        assert not UPID_RE.match(bad), bad
