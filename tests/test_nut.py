"""UPS over Network UPS Tools: the protocol against a local stand-in server, parsing, alerts, history, Power layer."""
import asyncio

import pytest

from app import history, main, summary, topology_power
from app.connectors import nut
from app.connectors.base import ConnectorError

# What an APC Smart-UPS 750 answers over USB (NUT 2.8.1). It doesn't report load or voltages in and out.
APC = {
    "battery.charge": "100", "battery.runtime": "8057", "battery.runtime.low": "150", "battery.voltage": "26.2",
    "device.model": "Smart-UPS 750", "device.serial": "SECRET-SERIAL", "driver.name": "usbhid-ups",
    "ups.firmware": "UPS 06.0 / ID=1027", "ups.model": "Smart-UPS 750", "ups.serial": "SECRET-SERIAL",
    "ups.status": "OL",
}


def answer(ups, values):
    rows = "".join(f'VAR {ups} {k} "{v}"\n' for k, v in values.items())
    return f"BEGIN LIST VAR {ups}\n{rows}END LIST VAR {ups}\n"


def ask(reply, cfg=None, seen=None):
    """Run nut.fetch against a server that sends `reply` (text, or None to hang)."""
    async def go():
        async def serve(reader, writer):
            line = await reader.readline()
            if seen is not None:
                seen.append(line.decode())
            if reply is None:
                await asyncio.sleep(5)
            else:
                writer.write(reply.encode())
                await writer.drain()
            writer.close()
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            base = {"name": "Server UPS", "host": "127.0.0.1", "port": port, "ups": "apc"}
            return await nut.fetch(cfg(base) if cfg else base)
        finally:
            server.close()
    return asyncio.run(go())


def test_reads_a_ups_and_only_ever_asks_for_variables():
    seen = []
    [u] = ask(answer("apc", APC), seen=seen)["ups"]
    assert seen == ["LIST VAR apc\n"]
    assert (u["name"], u["model"], u["firmware"], u["ip"]) == ("Server UPS", "Smart-UPS 750", "06.0", "127.0.0.1")
    assert u["online"] and not u["on_battery"] and u["battery_pct"] == 100 and u["runtime_s"] == 8057
    assert u["load_w"] is None and u["load_pct"] is None and u["input_v"] is None       # not reported is not zero
    assert "SECRET-SERIAL" not in repr(u)


def test_load_comes_from_whichever_values_exist():
    p = lambda **kw: nut.parse("x", "h", {k.replace("_", "."): v for k, v in kw.items()})  # noqa: E731
    u = p(ups_status="OB DISCHRG", ups_load="20", ups_realpower_nominal="500", input_voltage="0.0")
    assert u["on_battery"] and (u["load_w"], u["budget_w"], u["load_pct"], u["input_v"]) == (100, 500, 20, 0)
    assert p(ups_status="OL CHRG", ups_realpower="50", ups_realpower_nominal="200")["load_pct"] == 25
    assert p(ups_status="OL CHRG")["charging"] and p(ups_status="OL", battery_runtime="nan")["runtime_s"] is None


@pytest.mark.parametrize(("reply", "text"), [
    ("ERR DATA-STALE\n", "lost contact"), ("ERR DRIVER-NOT-CONNECTED\n", "driver"),
    ("ERR UNKNOWN-UPS\n", "doesn't know"),
    ("ERR SOMETHING <b>\n", "answered with an error"), ("", "closed the connection"),
    ("hello\n" * 600, "is this a NUT server"), (answer("apc", {"ups.model": "x"}), "without a UPS status"),
    ("x" * 20000, "unreachable"),
])
def test_errors_are_plain_words(reply, text):
    with pytest.raises(ConnectorError, match=text):
        ask(reply)


def test_a_server_that_hangs_times_out(monkeypatch):
    monkeypatch.setattr(nut, "TIMEOUT", 0.2)
    with pytest.raises(ConnectorError, match="timeout"):
        ask(None)


def test_a_bad_name_never_reaches_the_server():
    seen = []
    for bad in ("apc\nFSD apc", "a b", ""):
        cfg = (lambda b: lambda c: {**c, "ups": b})(bad)
        if bad == "":
            assert ask(answer("ups", APC), cfg, seen)["ups"]          # empty: NUT's own default name
        else:
            with pytest.raises(ConnectorError, match="plain name"):
                ask("", cfg, seen)
    assert seen == ["LIST VAR ups\n"]


def test_one_of_two_can_fail():
    got = ask(answer("apc", APC), lambda c: [c, {"name": "Desk", "host": "127.0.0.1", "port": 1}])["ups"]
    assert [(u["name"], u["online"]) for u in got] == [("Server UPS", True), ("Desk", False)]
    out = []
    main._ups_alerts(lambda *a: out.append(a[:3]), got[1], 0)
    assert out == [("warning", "ups", "Desk can't be read: connection refused or host unreachable")]


def alerts(**values):
    out = []
    main._ups_alerts(lambda lvl, src, text, key=None: out.append((lvl, text)), nut.parse("Server UPS", "h", {**APC, **{
        k.replace("_", "."): v for k, v in values.items()}}), 0)
    return out


def test_alerts():
    assert alerts() == []
    cut = "Server UPS is on battery (power cut?): 100%, about 134 min left"
    assert alerts(ups_status="OB DISCHRG") == [("warning", cut)]
    assert alerts(ups_status="OB DISCHRG", battery_runtime="600")[0][0] == "critical"
    assert alerts(ups_status="OB LB")[0][0] == "critical"                     # the UPS itself says low
    assert alerts(ups_status="OL RB") == [("warning", "Server UPS says its battery needs replacing")]
    assert alerts(ups_status="OL OFF")[0][0] == "critical"
    assert alerts(ups_load="91") == [("warning", "Server UPS load at 91% of its capacity")]


def test_history_summary_and_power_layer():
    u = nut.parse("Server UPS", "192.0.2.5", APC)
    cache = {"nut": {"ok": True, "fetched": 5.0, "data": {"ups": [u]}}}
    got = {r[0]: r[4] for r in history.samples(cache, {})}
    assert got["ups/Server UPS/battery"] == 100 and round(got["ups/Server UPS/runtime"]) == 134
    assert "ups/Server UPS/load" not in got and "ups/Server UPS/input_v" not in got

    net = {"nodes": [{"id": "n1", "name": "pve1", "type": "proxmox", "health": "ok", "state": "online"}], "edges": []}
    t = topology_power.build(net, [u], topology_power.power_config({"Server UPS": ["pve1"]}))
    node = next(n for n in t["nodes"] if n["name"] == "Server UPS")
    assert (node["state"], node["model"]) == ("on mains", "100% · 134 min")
    assert next(n for n in t["nodes"] if n["name"] == "pve1")["parent"] == node["id"]
    on = {**u, "on_battery": True}
    assert topology_power.build(net, [on], {})["nodes"][0]["state"] == "power cut?"

    out = summary.build(cache, [], [], site="Lab", version="x", include_security=False)      # without UniFi too
    assert out["power"]["ups"][0]["runtime_s"] == 8057 and "192.0.2.5" not in repr(out)


def test_an_unreachable_nut_server_is_a_warning(monkeypatch):
    monkeypatch.setattr(main, "_cache", {"nut": {"ok": False, "error": "timeout", "data": None}})
    [a] = [a for a in main._alerts() if a["source"] == "nut"]
    assert (a["level"], a["text"]) == ("warning", "Cannot reach the UPS (NUT): timeout")
