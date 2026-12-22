"""Any UPS that Network UPS Tools (NUT) can read, over NUT's own network protocol (TCP 3493).

Read-only by design: the only command ever sent is LIST VAR, which needs no login. Labsight has no NUT user and
can't switch anything off. The records have the same shape as the UniFi UPS ones (unifi.ups_from_stat), so the
card, alerts, history, Power layer and machine API treat both alike. Serial numbers are dropped here.
"""
from __future__ import annotations

import asyncio
import re

from .base import ConnectorError

PORT, TIMEOUT, MAX_LINES = 3493, 6.0, 500
_UPS_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_VAR_RE = re.compile(r'^VAR (\S+) (\S+) "((?:[^"\\]|\\.)*)"$')
ERRORS = {
    "DATA-STALE": "NUT lost contact with the UPS (USB cable or driver)",
    "DRIVER-NOT-CONNECTED": "the NUT driver isn't running or can't find the UPS",
    "UNKNOWN-UPS": "NUT doesn't know a UPS with this name (ups: in config.yaml, [name] in ups.conf)",
    "ACCESS-DENIED": "NUT refused the request",
}


def units(raw: object) -> list[dict]:
    """The nut: block: one UPS as a mapping, or a list of them."""
    return [u for u in (raw if isinstance(raw, list) else [raw]) if isinstance(u, dict)]


def _num(v: str | None) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if n != n or n in (float("inf"), float("-inf")):
        return None
    return int(n) if n == int(n) else n


def parse(name: str, host: str, v: dict[str, str]) -> dict:
    """One UPS from NUT variables. A value the UPS doesn't report is None, never 0."""
    flags = v.get("ups.status", "").split()
    runtime = _num(v.get("battery.runtime"))
    pct, nominal = _num(v.get("ups.load")), _num(v.get("ups.realpower.nominal"))
    watts = _num(v.get("ups.realpower"))
    if watts is None and pct is not None and nominal:
        watts = round(pct / 100 * nominal)
    if pct is None and watts is not None and nominal:
        pct = round(watts / nominal * 100, 1)
    firmware = (v.get("ups.firmware") or "").split(" / ")[0].removeprefix("UPS ").strip()
    return {
        "name": name, "via": "nut", "model": (v.get("ups.model") or v.get("device.model") or "UPS").strip(),
        "ip": host if re.fullmatch(r"[0-9.]+|[0-9a-fA-F:]*:[0-9a-fA-F:]+", host) else None,
        "online": True, "firmware": firmware or None, "flags": flags,
        "on_battery": "OB" in flags, "charging": "CHRG" in flags,
        "battery_pct": _num(v.get("battery.charge")),
        "runtime_s": runtime if runtime is not None and runtime >= 0 else None,
        "load_w": watts, "budget_w": nominal, "load_pct": pct,
        "input_v": _num(v.get("input.voltage")), "output_v": _num(v.get("output.voltage")),
        "battery_v": _num(v.get("battery.voltage")),
        "current_a": None, "power_factor": None, "batteries_ready": None, "batteries": None, "anomaly": 0,
        "last_self_test": None, "self_test_interval_s": None, "shutdown_minutes": None,
        "power_cycle_on_restore": None, "outlets": [],
    }


async def _variables(host: str, port: int, ups: str) -> dict[str, str]:
    reader, writer = await asyncio.open_connection(host, port, limit=8192)
    try:
        writer.write(f"LIST VAR {ups}\n".encode())
        await writer.drain()
        out: dict[str, str] = {}
        for _ in range(MAX_LINES):
            raw = await reader.readline()
            if not raw:
                raise ConnectorError("NUT closed the connection")
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("ERR"):
                code = (line.split() + ["", ""])[1]
                raise ConnectorError(ERRORS.get(code, "NUT answered with an error"))
            if line.startswith("END LIST VAR"):
                return out
            if m := _VAR_RE.match(line):
                out[m.group(2)] = re.sub(r"\\(.)", r"\1", m.group(3))
        raise ConnectorError("unexpected answer: is this a NUT server?")
    finally:
        writer.close()


async def _one(cfg: dict) -> dict:
    host, ups = str(cfg.get("host") or "").strip(), str(cfg.get("ups") or "ups")
    if not host:
        raise ConnectorError("missing setting(s): host")
    if not _UPS_RE.match(ups):
        raise ConnectorError("ups: must be the plain name from ups.conf")
    try:
        port = int(cfg.get("port") or PORT)
        async with asyncio.timeout(TIMEOUT):
            found = await _variables(host, port, ups)
    except TimeoutError:
        raise ConnectorError("timeout: host down, or a firewall in between") from None
    except ConnectorError:
        raise
    except (OSError, ValueError):       # refused, unreachable, unknown host, a line that is far too long
        raise ConnectorError("connection refused or host unreachable") from None
    if not found.get("ups.status"):
        raise ConnectorError("NUT answered without a UPS status")
    return parse(str(cfg.get("name") or ups), host, found)


async def fetch(raw: object) -> dict:
    """Every UPS in the nut: block. One that can't be read is listed as offline, so the others still show."""
    cfgs = units(raw)
    if not cfgs:
        raise ConnectorError("missing setting(s): host")
    got = await asyncio.gather(*(_one(c) for c in cfgs), return_exceptions=True)
    failed = [r for r in got if isinstance(r, BaseException)]
    for r in failed:
        if not isinstance(r, ConnectorError):
            raise r
    if len(failed) == len(got):
        raise ConnectorError(str(failed[0]))
    return {"ups": [
        {**parse(str(c.get("name") or c.get("ups") or "ups"), "", {}), "online": False, "error": str(r)}
        if isinstance(r, BaseException) else r for c, r in zip(cfgs, got, strict=True)]}


def all_ups(cache: dict) -> list[dict]:
    """Every UPS Labsight knows, from UniFi and from NUT, out of the source cache."""
    out: list[dict] = []
    for source in ("unifi", "nut"):
        out += ((cache.get(source) or {}).get("data") or {}).get("ups") or []
    return out
