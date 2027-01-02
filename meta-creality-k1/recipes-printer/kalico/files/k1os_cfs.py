# k1os_cfs: finds Creality's CFS (the four-filament box) on USB and turns its
# support on and off from the touch screen.
#
# Nobody without a CFS should read about one, Mainsail's users included. So this component has no section
# in moonraker.conf (k1os_slot loads it), there is no macro for it, and
# printer.cfg names the CFS only while it is turned on.
#
# The box's RS-485 adapter is a CH340, which other things are too. So the
# adapter only brings up the switch on the screen; the CFS starts to work when
# somebody turns it on. An adapter that the printer's configuration uses for
# something else is not taken for a CFS.
#
#   /server/k1os/cfs          GET   {"present": ..., "enabled": ...}
#   /server/k1os/cfs/enable   POST  includes cfs_k1.cfg or cfs_max.cfg at the
#   /server/k1os/cfs/disable  POST  end of printer.cfg, and restarts Klipper
#   notify_k1os_cfs_changed         the adapter was plugged in or out, or
#                                   the switch was used
#
# When Klipper does not start with the CFS, the include goes out again.
#
# MIT License, part of Datel OS.
from __future__ import annotations
import asyncio
import glob
import logging
import os
import re
import shutil
from typing import TYPE_CHECKING, Any, Dict

if TYPE_CHECKING:
    from ..confighelper import ConfigHelper
    from ..common import WebRequest

CONFIG = "/usr/data/k1os/printer_data/config/printer.cfg"
# as in cfs.cfg
ADAPTER = "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"
SAVE_CONFIG_MARK = "#*# <---------------------- SAVE_CONFIG ---------------------->"
COMMENT = "# Datel OS: the CFS, turned on from the touch screen.\n"
INCLUDE = re.compile(r"^\[include /usr/share/k1os/cfs_(?:k1|max)[^\]\n]*\][^\n]*\n?", re.M)
# a comment or an include is no use of the adapter
OTHER_USE = re.compile(r"^[^#;\n]*(?:1a86_USB_Serial|/dev/ttyUSB)", re.M)
WATCH_INTERVAL = 5.0
# of the bed; a K1, K1C and K1 SE have 220 mm, a K1 Max has 300
MAX_FROM_Y = 260.0


def enabled_in(text: str) -> bool:
    return INCLUDE.search(text.partition(SAVE_CONFIG_MARK)[0]) is not None


def with_cfs(text: str, model: str) -> str:
    """printer.cfg with the include, after everything it overrides. With a
    wildcard: the other slot may hold a release without the file."""
    if enabled_in(text):
        return text
    add = f"{COMMENT}[include /usr/share/k1os/cfs_{model}*.cfg]\n"
    at = text.find(SAVE_CONFIG_MARK)
    if at < 0:
        return text.rstrip("\n") + "\n\n" + add
    return text[:at].rstrip("\n") + "\n\n" + add + "\n" + text[at:]


def without_cfs(text: str) -> str:
    head, mark, tail = text.partition(SAVE_CONFIG_MARK)
    return INCLUDE.sub("", head.replace(COMMENT, "")) + mark + tail


def write_synced(path: str, text: str) -> None:
    path = os.path.realpath(path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    shutil.copymode(path, tmp)
    os.replace(tmp, path)


class K1osCfs:
    def __init__(self, config: ConfigHelper) -> None:
        self.server = config.get_server()
        self.path = CONFIG
        self.adapter = ADAPTER
        self.poll = 0.25
        self.lock = asyncio.Lock()
        self.was_there = self.plugged()
        self.server.register_notification("k1os_cfs:changed", "k1os_cfs_changed")
        self.server.register_endpoint("/server/k1os/cfs", ["GET"], self._handle_status)
        self.server.register_endpoint("/server/k1os/cfs/enable", ["POST"], self._handle_enable)
        self.server.register_endpoint("/server/k1os/cfs/disable", ["POST"], self._handle_disable)
        self.timer = self.server.get_event_loop().register_timer(self._watch)

    async def component_init(self) -> None:
        self.timer.start(delay=WATCH_INTERVAL)

    def close(self) -> None:
        self.timer.stop()

    # ---- state ----------------------------------------------------------------

    def plugged(self) -> bool:
        return os.path.exists(self.adapter)

    def read(self) -> str:
        with open(self.path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()

    def used_by_others(self) -> bool:
        for path in glob.glob(os.path.join(os.path.dirname(self.path), "*.cfg")):
            if re.fullmatch(r"printer-\d+_\d+\.cfg", os.path.basename(path)):
                continue  # SAVE_CONFIG's backups
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    if OTHER_USE.search(f.read()):
                        return True
            except OSError:
                pass
        return False

    def status(self) -> Dict[str, Any]:
        try:
            enabled = enabled_in(self.read())
        except OSError:
            return {"present": False, "enabled": False}
        # with the CFS on, the adapter's other uses are Klipper's to refuse
        present = self.plugged() and (enabled or not self.used_by_others())
        return {"present": present, "enabled": enabled}

    def changed(self) -> Dict[str, Any]:
        st = self.status()
        self.server.send_event("k1os_cfs:changed", st)
        return st

    async def _watch(self, eventtime: float) -> float:
        there = self.plugged()
        if there != self.was_there:
            self.was_there = there
            self.changed()
        return eventtime + WATCH_INTERVAL

    # ---- the switch -----------------------------------------------------------

    def klippy(self) -> str:
        return self.server.lookup_component("klippy_connection").state.name

    async def printer(self) -> Dict[str, Any]:
        apis = self.server.lookup_component("klippy_apis")
        return await apis.query_objects({
            "configfile": ["settings"], "print_stats": ["state"], "idle_timeout": ["state"]})

    async def restart(self) -> str:
        """Restarts Klipper. "" once it is ready, else why it is not"""
        conn = self.server.lookup_component("klippy_connection")
        await self.server.lookup_component("klippy_apis").do_restart("RESTART")
        loop = asyncio.get_running_loop()
        end = loop.time() + 10.0
        while self.klippy() == "READY" and loop.time() < end:
            await asyncio.sleep(self.poll)
        end = loop.time() + 90.0
        while loop.time() < end:
            state = self.klippy()
            if state == "READY":
                return ""
            if state in ("ERROR", "SHUTDOWN"):
                lines = str(conn.state.message).strip().splitlines()
                return lines[0] if lines else state
            await asyncio.sleep(self.poll)
        return "it did not get ready in 90 s"

    async def write(self, text: str) -> None:
        # the eMMC can hold a write up for a second
        await asyncio.get_running_loop().run_in_executor(None, write_synced, self.path, text)

    async def switch(self, on: bool) -> Dict[str, Any]:
        async with self.lock:
            if self.status()["enabled"] == on:
                return self.status()
            model = "k1"
            # off is also the way out when Klipper does not start
            if on or self.klippy() == "READY":
                try:
                    st = await self.printer()
                except Exception as e:
                    raise self.server.error(f"Klipper does not answer: {e}", 503)
                if st.get("print_stats", {}).get("state") in ("printing", "paused"):
                    raise self.server.error("Not while a print runs", 409)
                if st.get("idle_timeout", {}).get("state") == "Printing":
                    raise self.server.error("A calibration or a macro is running", 409)
                y = st.get("configfile", {}).get("settings", {}).get("stepper_y", {})
                if float(y.get("position_max", 0)) > MAX_FROM_Y:
                    model = "max"
            if on and not self.status()["present"]:
                raise self.server.error("The CFS is not connected", 409)
            await self.write(with_cfs(self.read(), model) if on else without_cfs(self.read()))
            logging.info(f"k1os_cfs: turned {'on (' + model + ')' if on else 'off'}")
            why = await self.restart()
            if on and why:
                await self.write(without_cfs(self.read()))
                await self.restart()
                self.changed()
                raise self.server.error(f"Klipper did not start with the CFS, it is off again: {why}", 500)
            return self.changed()

    async def _handle_status(self, web_request: WebRequest) -> Dict[str, Any]:
        return self.status()

    async def _handle_enable(self, web_request: WebRequest) -> Dict[str, Any]:
        return await self.switch(True)

    async def _handle_disable(self, web_request: WebRequest) -> Dict[str, Any]:
        return await self.switch(False)


def load_component(config: ConfigHelper) -> K1osCfs:
    return K1osCfs(config)
