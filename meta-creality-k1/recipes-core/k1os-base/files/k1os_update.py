# k1os_update: a Datel OS update from the touch screen or any Moonraker client.
#
# Looks up the latest release of datel-os/datel-os on GitHub, downloads its
# kernel and rootfs, checks them against the release's SHA256SUMS and has
# k1os-update write them into the slot that is not running and point the next
# boot at it. The new system then starts as a trial, like every new Datel OS:
# a power cycle brings this one back until the new one is kept.
#
#   GET  /server/k1os/update           the state below
#   POST /server/k1os/update/check     ask GitHub for the latest release
#   POST /server/k1os/update/install   download and write it (returns at once)
#
# Every change of the state goes out as notify_k1os_update_changed.
# Nothing is downloaded or written while a print runs or is paused, or when
# Klipper does not say: every step asks right before it starts.
#
# MIT License, part of Datel OS.
from __future__ import annotations
import asyncio
import hashlib
import logging
import os
import re
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from ..confighelper import ConfigHelper
    from ..common import WebRequest

BUSY = ("checking", "downloading", "verifying", "writing")


def parse_version(text: str) -> Optional[Tuple[int, ...]]:
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", text.strip())
    return tuple(int(x) for x in m.groups()) if m else None


def os_version(path: str) -> str:
    try:
        with open(path) as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k == "VERSION_ID":
                    return v.strip('"')
    except OSError:
        pass
    return ""


def parse_sums(text: str) -> Dict[str, str]:
    sums: Dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            sums[parts[1].lstrip("*")] = parts[0]
    return sums


def pick_assets(tag: str, assets: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The release's kernel, rootfs and checksums, by role"""
    names = {
        "kernel": f"datel-os-{tag}-xImage",
        "rootfs": f"datel-os-{tag}-rootfs.squashfs",
        "sums": "SHA256SUMS",
    }
    by_name = {a.get("name"): a for a in assets}
    return {role: by_name[n] for role, n in names.items() if n in by_name}


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for buf in iter(lambda: f.read(1 << 20), b""):
            h.update(buf)
    return h.hexdigest()


class K1osUpdate:
    def __init__(self, config: ConfigHelper) -> None:
        self.server = config.get_server()
        self.repo: str = config.get("repo", "datel-os/datel-os")
        self.path: str = config.get("path", "/usr/data/k1os/update")
        self.tool: str = config.get("tool", "/usr/libexec/k1os/update")
        self.watchdog: int = config.getint("watchdog", 30)
        self.os_release: str = config.get("os_release", "/etc/os-release")
        self.state: Dict[str, Any] = {
            "current": os_version(self.os_release),
            "latest": "",
            "available": False,
            "notes": "",
            "published": "",
            "size": 0,
            "state": "idle",
            "progress": 0,
            "message": "",
            "checked_at": 0.0,
        }
        self.release: Optional[Dict[str, Any]] = None
        self.task: Optional[asyncio.Task] = None
        self.server.register_notification("k1os_update:changed", "k1os_update_changed")
        self.server.register_endpoint("/server/k1os/update", ["GET"], self._handle_state)
        self.server.register_endpoint("/server/k1os/update/check", ["POST"], self._handle_check)
        self.server.register_endpoint("/server/k1os/update/install", ["POST"], self._handle_install)

    # ---- state ----------------------------------------------------------------

    def set(self, **fields: Any) -> None:
        self.state.update(fields)
        self.server.send_event("k1os_update:changed", dict(self.state))

    def busy(self) -> bool:
        return self.state["state"] in BUSY

    async def print_state(self) -> Tuple[str, Optional[str]]:
        """print_stats' state, or why it cannot be had, and idle_timeout's"""
        apis = self.server.lookup_component("klippy_apis")
        try:
            res = await apis.query_objects({"print_stats": ["state"], "idle_timeout": ["state"]})
            return (str(res.get("print_stats", {}).get("state", "unknown")),
                    res.get("idle_timeout", {}).get("state"))
        except Exception as e:
            return f"unknown ({e})", None

    async def require_idle(self) -> None:
        st, idle = await self.print_state()
        if st in ("printing", "paused"):
            raise self.server.error(f"A print is {st}: update after it finishes", 409)
        if st not in ("standby", "complete", "cancelled", "error"):
            raise self.server.error(f"Klipper does not say whether a print runs ({st})", 409)
        # A calibration or a long macro is no print: print_stats stays in
        # standby, only idle_timeout tells that G-code runs.
        if idle == "Printing":
            raise self.server.error("A calibration or a macro is running: update after it finishes", 409)

    async def require_kept(self) -> None:
        try:
            st = await self.server.lookup_component("k1os_slot").status()
        except Exception as e:
            raise self.server.error(f"Boot slot unknown: {e}", 500)
        if not st["kept"]:
            raise self.server.error(
                "This system is on trial: keep it first, the other slot holds "
                "the system a trial falls back to", 409)

    # ---- check ------------------------------------------------------------------

    async def check(self) -> Dict[str, Any]:
        if self.busy():
            return self.state
        self.set(state="checking", message="Asking GitHub for the latest release", progress=0)
        try:
            http = self.server.lookup_component("http_client")
            resp = await http.github_api_request(f"repos/{self.repo}/releases/latest", attempts=2)
            if resp.has_error():
                raise self.server.error(f"GitHub: {resp.error}", 502)
            rel = resp.json()
            tag = str(rel.get("tag_name", ""))
            latest, current = parse_version(tag), parse_version(self.state["current"])
            assets = pick_assets(tag, rel.get("assets", []))
            if latest is None or len(assets) != 3:
                raise self.server.error(f"Release {tag or '?'} has no Datel OS images", 502)
            self.release = {"tag": tag, "assets": assets}
            available = current is None or latest > current
            self.set(state="idle", latest=tag.lstrip("v"), available=available,
                     notes=str(rel.get("body") or ""), published=str(rel.get("published_at") or ""),
                     size=sum(int(a.get("size", 0)) for a in assets.values()),
                     checked_at=time.time(),
                     message="An update is available" if available else "Datel OS is up to date")
        except Exception as e:
            self.release = None
            self.set(state="error", available=False, message=str(e))
        return self.state

    # ---- install ----------------------------------------------------------------

    async def start_install(self) -> Dict[str, Any]:
        if self.busy():
            raise self.server.error("An update is already running", 409)
        if self.release is None or not self.state["available"]:
            await self.check()
        if self.release is None or not self.state["available"]:
            raise self.server.error(self.state["message"] or "No update available", 409)
        await self.require_kept()
        await self.require_idle()
        self.set(state="downloading", progress=0, message="Downloading")
        self.task = asyncio.ensure_future(self._install(dict(self.release)))
        return self.state

    async def _install(self, rel: Dict[str, Any]) -> None:
        try:
            await self._run_install(rel)
        except Exception as e:
            logging.warning(f"k1os_update: install failed: {e}")
            self.set(state="error", message=str(e))
        finally:
            await self.server.get_event_loop().run_in_thread(self._clean)

    def _clean(self) -> None:
        try:
            for name in os.listdir(self.path):
                os.remove(os.path.join(self.path, name))
        except OSError:
            pass

    async def _run_install(self, rel: Dict[str, Any]) -> None:
        loop = self.server.get_event_loop()
        http = self.server.lookup_component("http_client")
        tag, assets = rel["tag"], rel["assets"]
        await loop.run_in_thread(os.makedirs, self.path, 0o755, True)
        await loop.run_in_thread(self._clean)

        # the checksums first: a release without them is not installed
        sums_file = os.path.join(self.path, "SHA256SUMS")
        await http.download_file(assets["sums"]["browser_download_url"], "application/octet-stream",
                                 sums_file, int(assets["sums"].get("size", -1)),
                                 request_timeout=60., attempts=3)
        sums = parse_sums(await loop.run_in_thread(lambda: open(sums_file).read()))

        files: Dict[str, str] = {}
        total = sum(int(assets[r].get("size", 0)) for r in ("kernel", "rootfs")) or 1
        done = 0
        for role in ("kernel", "rootfs"):
            await self.require_idle()
            a = assets[role]
            if a["name"] not in sums:
                raise self.server.error(f"SHA256SUMS of {tag} does not list {a['name']}", 502)
            dest = os.path.join(self.path, a["name"])
            size = int(a.get("size", -1))
            base = done

            def progress(pct: int, dl_size: int, recd: int, base: int = base) -> None:
                p = int((base + recd) * 100 / total)
                if p != self.state["progress"]:
                    self.set(progress=min(p, 100))

            self.set(state="downloading", message=f"Downloading {a['name']}")
            await http.download_file(a["browser_download_url"], "application/octet-stream",
                                     dest, size, progress, connect_timeout=15.,
                                     request_timeout=1800., attempts=3)
            done += max(size, 0)
            files[role] = dest

        self.set(state="verifying", progress=0, message="Checking the downloaded files")
        for role, dest in files.items():
            name = assets[role]["name"]
            got = await loop.run_in_thread(sha256_of, dest)
            if got != sums[name]:
                raise self.server.error(f"{name}: checksum {got[:12]}… does not match the release", 502)

        await self.require_kept()
        await self.require_idle()
        self.set(state="writing", progress=0, message="Writing the other slot")
        proc = await asyncio.create_subprocess_exec(
            self.tool, "install", files["kernel"], files["rootfs"], "--watchdog", str(self.watchdog),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        last = ""
        assert proc.stdout is not None
        while True:
            line = (await proc.stdout.readline()).decode(errors="replace").strip()
            if not line:
                break
            logging.info(f"k1os_update: {line}")
            word, _, rest = line.partition(" ")
            if word == "progress" and rest.isdigit():
                self.set(progress=int(rest))
            elif word in ("step", "error"):
                last = rest
        rc = await proc.wait()
        if rc != 0:
            raise self.server.error(f"Writing failed: {last}", 500)
        self.set(state="ready", progress=100, available=False,
                 message=f"Datel OS {tag.lstrip('v')} is written. Restart the printer to start it")

    # ---- endpoints ----------------------------------------------------------------

    async def _handle_state(self, web_request: WebRequest) -> Dict[str, Any]:
        return self.state

    async def _handle_check(self, web_request: WebRequest) -> Dict[str, Any]:
        return await self.check()

    async def _handle_install(self, web_request: WebRequest) -> Dict[str, Any]:
        return await self.start_install()


def load_component(config: ConfigHelper) -> K1osUpdate:
    return K1osUpdate(config)
