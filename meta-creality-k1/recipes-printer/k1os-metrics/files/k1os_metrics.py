# k1os_metrics: the switch of k1os-metrics (Prometheus metrics on port 9101)
# from the touch screen and Mainsail.
#
# Runs k1os-metrics-switch for the endpoints /server/k1os/metrics (GET, the
# state), /server/k1os/metrics/enable and /server/k1os/metrics/disable (POST;
# over the websocket server.k1os.metrics, .enable, .disable) and for the
# macros METRICS_STATUS, METRICS_ON and METRICS_OFF
# (Klipper: action_call_remote_method).
#
# MIT License, part of Datel OS.
from __future__ import annotations
import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any, Dict, Tuple

if TYPE_CHECKING:
    from ..confighelper import ConfigHelper
    from ..common import WebRequest
    from .klippy_apis import KlippyAPI


def _gcode_str(text: str) -> str:
    """A string safe inside RESPOND MSG="..."."""
    return re.sub(r"[\r\n\"]", " ", text).strip()


def parse_status(text: str) -> Dict[str, Any]:
    """The lines of "k1os-metrics-switch status" as a dictionary."""
    fields: Dict[str, str] = {}
    for line in text.splitlines():
        key, sep, val = line.partition(":")
        if sep:
            fields[key.strip()] = val.strip()
    try:
        port = int(fields.get("port", "9101"))
    except ValueError:
        port = 9101
    return {
        "enabled": fields.get("enabled") == "yes",
        "active": fields.get("active") == "active",
        "port": port,
        "path": "/metrics",
    }


class K1osMetrics:
    def __init__(self, config: ConfigHelper) -> None:
        self.server = config.get_server()
        self.tool: str = config.get("tool", "/usr/libexec/k1os/metrics-switch")
        self.klippy_apis: KlippyAPI = self.server.lookup_component("klippy_apis")
        self.lock = asyncio.Lock()
        self.server.register_remote_method("k1os_metrics_status", self.remote_status)
        self.server.register_remote_method("k1os_metrics_on", self.remote_on)
        self.server.register_remote_method("k1os_metrics_off", self.remote_off)
        self.server.register_endpoint("/server/k1os/metrics", ["GET"], self._handle_status)
        self.server.register_endpoint("/server/k1os/metrics/enable", ["POST"], self._handle_enable)
        self.server.register_endpoint("/server/k1os/metrics/disable", ["POST"], self._handle_disable)

    async def _run(self, action: str) -> Tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            self.tool, action, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), 20.0)
        return proc.returncode or 0, out.decode(errors="replace").strip()

    async def switch(self, action: str) -> Dict[str, Any]:
        async with self.lock:
            rc, out = await self._run(action)
        if rc != 0:
            raise self.server.error(f"k1os-metrics-switch {action} failed: {out}", 500)
        st = parse_status(out)
        if action == "on" and not st["active"]:
            raise self.server.error(f"k1os-metrics did not start: {out}", 500)
        return st

    def describe(self, st: Dict[str, Any]) -> str:
        if st["enabled"] and st["active"]:
            return (f"Datel OS: metrics export is on, Prometheus can scrape "
                    f"port {st['port']} ({st['path']}). METRICS_OFF turns it off")
        if st["enabled"]:
            return "Datel OS: metrics export is on but k1os-metrics does not run (see its journal)"
        return f"Datel OS: metrics export is off (port {st['port']} closed). METRICS_ON turns it on"

    async def console(self, msg: str) -> None:
        try:
            await self.klippy_apis.run_gcode(f'RESPOND TYPE=echo MSG="{_gcode_str(msg)}"', None)
        except Exception:
            logging.info(f"k1os_metrics: {msg}")

    async def _remote(self, action: str) -> None:
        try:
            await self.console(self.describe(await self.switch(action)))
        except Exception as e:
            await self.console(f"Datel OS: {e}")

    async def remote_status(self, **kwargs: Any) -> None:
        await self._remote("status")

    async def remote_on(self, **kwargs: Any) -> None:
        await self._remote("on")

    async def remote_off(self, **kwargs: Any) -> None:
        await self._remote("off")

    async def _handle_status(self, web_request: WebRequest) -> Dict[str, Any]:
        return await self.switch("status")

    async def _handle_enable(self, web_request: WebRequest) -> Dict[str, Any]:
        return await self.switch("on")

    async def _handle_disable(self, web_request: WebRequest) -> Dict[str, Any]:
        return await self.switch("off")


def load_component(config: ConfigHelper) -> K1osMetrics:
    return K1osMetrics(config)
