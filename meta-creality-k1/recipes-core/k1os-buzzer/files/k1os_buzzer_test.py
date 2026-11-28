#!/usr/bin/env python3
"""Host-side unit tests for k1os-beep and k1os_buzzer."""
from __future__ import annotations

import asyncio
import importlib.machinery
import importlib.util
import os
import sys
import tempfile


def load_module(name: str, path: str):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class FakeServer:
    def __init__(self):
        self.methods = {}
        self.endpoints = {}
        self.events = {}

    def register_remote_method(self, name, fn):
        self.methods[name] = fn

    def register_endpoint(self, route, methods, fn):
        self.endpoints[route] = fn

    def register_event_handler(self, event, fn):
        self.events[event] = fn

    def error(self, msg, code=400):
        return RuntimeError(f"{code}: {msg}")


class FakeConfig:
    def __init__(self, server, enabled=True):
        self._server = server
        self._enabled = enabled

    def get_server(self):
        return self._server

    def get(self, key, default=None):
        return default

    def getboolean(self, key, default=False):
        return self._enabled if key == "enabled" else default


def main() -> int:
    beep_path, comp_path = sys.argv[1], sys.argv[2]
    beep = load_module("k1os_beep", beep_path)
    comp = load_module("k1os_buzzer", comp_path)

    # 1. Pattern parsing & clamping
    assert beep.parse_pattern("50, 100, 99999") == [50, 100, 5000]
    assert beep.parse_pattern("1") == [20]

    # 2. Sequence writes ON, OFF, ON, and guaranteed final OFF
    writes = []
    orig_set = beep.set_buzzer
    try:
        beep.set_buzzer = lambda _path, on: writes.append(on)
        beep.play_sequence("/dev/null", [1, 1, 1])
    finally:
        beep.set_buzzer = orig_set
    assert writes == [True, False, True, False], f"unexpected writes: {writes}"

    # 3. Real file write ends with "0\n"
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "brightness")
        beep.play_sequence(p, [1])
        assert open(p, "r", encoding="utf-8").read() == "0\n"

    # 4. Moonraker state transitions
    async def check_transitions():
        srv = FakeServer()
        bz = comp.K1osBuzzer(FakeConfig(srv, enabled=True))
        played = []

        async def fake_play(name):
            played.append(name)

        bz.play = fake_play
        bz._on_status_update({"print_stats": {"state": "standby"}})
        bz._on_status_update({"print_stats": {"state": "printing"}})
        bz._on_status_update({"print_stats": {"state": "complete"}})
        await asyncio.sleep(0)
        assert played == ["done"], played

        bz._on_status_update({"print_stats": {"state": "printing"}})
        bz._on_status_update({"print_stats": {"state": "error"}})
        await asyncio.sleep(0)
        assert played == ["done", "error"], played

        # Disabled config plays nothing
        srv2 = FakeServer()
        bz2 = comp.K1osBuzzer(FakeConfig(srv2, enabled=False))
        played2 = []
        bz2.play = lambda name: played2.append(name)
        bz2._on_status_update({"print_stats": {"state": "printing"}})
        bz2._on_status_update({"print_stats": {"state": "complete"}})
        assert played2 == []

    asyncio.run(check_transitions())
    print("k1os_buzzer: all tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
