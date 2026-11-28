# k1os_buzzer: notifications and M300 beeps on the K1's on-board buzzer
# (gpio-leds, /sys/class/leds/buzzer) for Datel OS.
#
# Drives /usr/bin/k1os-beep for named notification patterns and M300 durations,
# and watches print_stats transitions so finished and failed prints beep
# automatically without modifying user macros.
#
# MIT License, part of Datel OS.
from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any, Dict, Optional

if TYPE_CHECKING:
    from ..common import WebRequest
    from ..confighelper import ConfigHelper

NAME_RE = re.compile(r"^[a-z0-9_-]+$")
VALID_PATTERNS = ("beep", "done", "error", "attention")


class K1osBuzzer:
    def __init__(self, config: ConfigHelper) -> None:
        self.server = config.get_server()
        self.beep_cmd: str = config.get("beep_cmd", "/usr/bin/k1os-beep")
        self.enabled: bool = config.getboolean("enabled", True)
        self._lock = asyncio.Lock()
        self._last_state: Optional[str] = None

        self.server.register_remote_method("k1os_buzzer_play", self.remote_play)
        self.server.register_remote_method("k1os_buzzer_beep", self.remote_beep)
        self.server.register_endpoint(
            "/server/k1os/buzzer/play", ["POST"], self._handle_play)
        self.server.register_endpoint(
            "/server/k1os/buzzer/beep", ["POST"], self._handle_beep)

        self.server.register_event_handler(
            "server:klippy_ready", self._on_klippy_ready)
        self.server.register_event_handler(
            "server:status_update", self._on_status_update)

    async def _on_klippy_ready(self) -> None:
        try:
            klippy_apis = self.server.lookup_component("klippy_apis")
            res = await klippy_apis.subscribe_objects({"print_stats": ["state"]})
            state = res.get("print_stats", {}).get("state")
            if state is not None:
                self._last_state = state
        except Exception as exc:
            logging.warning(f"k1os_buzzer: failed to subscribe print_stats: {exc}")

    def _on_status_update(self, status: Dict[str, Any]) -> None:
        ps = status.get("print_stats")
        if not ps or "state" not in ps:
            return
        new_state = ps["state"]
        prev = self._last_state
        self._last_state = new_state
        if not self.enabled or prev != "printing":
            return
        if new_state == "complete":
            self._spawn(self.play("done"))
        elif new_state == "error":
            self._spawn(self.play("error"))

    def _spawn(self, coro: Any) -> None:
        loop = asyncio.get_event_loop()
        loop.create_task(coro)

    async def _run(self, *args: str) -> None:
        async with self._lock:
            proc = await asyncio.create_subprocess_exec(
                self.beep_cmd, *args,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE)
            _, err = await asyncio.wait_for(proc.communicate(), 15.0)
            if proc.returncode:
                logging.warning(
                    f"k1os_buzzer: {self.beep_cmd} {' '.join(args)} failed: "
                    f"{err.decode(errors='replace').strip()}")

    async def play(self, name: str) -> None:
        if not self.enabled:
            return
        if not NAME_RE.match(name) or name not in VALID_PATTERNS:
            raise self.server.error(f"invalid buzzer pattern: {name}", 400)
        await self._run(name)

    async def beep(self, duration: float = 200.0) -> None:
        if not self.enabled:
            return
        dur = max(20, min(5000, int(float(duration))))
        await self._run("--ms", str(dur))

    async def remote_play(self, name: str = "beep") -> None:
        try:
            await self.play(str(name))
        except Exception as exc:
            logging.warning(f"k1os_buzzer: remote_play({name}) failed: {exc}")

    async def remote_beep(self, duration: float = 200.0) -> None:
        try:
            await self.beep(duration)
        except Exception as exc:
            logging.warning(f"k1os_buzzer: remote_beep({duration}) failed: {exc}")

    async def _handle_play(self, web_request: WebRequest) -> Dict[str, Any]:
        name = web_request.get_str("name", "beep")
        await self.play(name)
        return {"played": name}

    async def _handle_beep(self, web_request: WebRequest) -> Dict[str, Any]:
        duration = web_request.get_float("duration", 200.0)
        await self.beep(duration)
        return {"duration": max(20, min(5000, int(duration)))}


def load_component(config: ConfigHelper) -> K1osBuzzer:
    return K1osBuzzer(config)
