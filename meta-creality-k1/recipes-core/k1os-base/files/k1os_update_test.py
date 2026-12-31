# Test of the Moonraker component k1os_update against a GitHub release served
# from files, a fake Klipper and boot slot, and the real k1os-update writing
# files in place of the eMMC:
#   python3 k1os_update_test.py <k1os_update.py> <k1os-update> <k1os-slot>
# The recipe runs it on the build host (do_compile).
import asyncio, hashlib, importlib.util, json, os, shutil, subprocess, sys, tempfile

COMPONENT, UPDATE, SLOT = (os.path.abspath(p) for p in sys.argv[1:4])
spec = importlib.util.spec_from_file_location("k1os_update", COMPONENT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
T = tempfile.mkdtemp()
fails = 0


def check(what, got, want):
    global fails
    if got == want:
        print("ok   %s" % what)
    else:
        fails += 1
        print("FAIL %s: got %r, want %r" % (what, got, want))


class ServerError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


class Resp:
    def __init__(self, body, err=None): self.body, self.error = body, err
    def has_error(self): return self.error is not None
    def json(self): return json.loads(self.body)


class Http:
    """GitHub: the release JSON and its assets as files"""
    def __init__(self): self.release, self.files, self.fetched, self.corrupt = None, {}, [], None
    async def github_api_request(self, resource, attempts=1, retry_pause_time=.1):
        self.fetched.append(resource)
        return Resp(json.dumps(self.release)) if self.release else Resp("", "HTTP 404")
    async def download_file(self, url, content_type, destination_path=None, download_size=-1,
                            progress_callback=None, connect_timeout=5., request_timeout=180.,
                            attempts=1, retry_pause_time=1.):
        data = self.files[url]
        if url == self.corrupt:
            data = data[:-1] + b"!"
        open(destination_path, "wb").write(data)
        if progress_callback:
            progress_callback(50, len(data), len(data) // 2)
            progress_callback(100, len(data), len(data))
        return destination_path


class Klippy:
    def __init__(self): self.state, self.idle = "standby", "Idle"
    async def query_objects(self, objects, default=None):
        if self.state is None:
            raise ServerError("Klippy Disconnected", 503)
        return {"print_stats": {"state": self.state}, "idle_timeout": {"state": self.idle}}


class Slot:
    async def status(self):
        out = subprocess.run(["sh", SLOT, "status"], env=env, stdout=subprocess.PIPE,
                             universal_newlines=True).stdout
        return {"kept": "keep:    yes" in out}


class Loop:
    async def run_in_thread(self, cb, *args): return cb(*args)


class Server:
    def __init__(self):
        self.http, self.klippy, self.slot = Http(), Klippy(), Slot()
        self.endpoints, self.events, self.notifications = {}, [], {}
    def lookup_component(self, name):
        return {"http_client": self.http, "klippy_apis": self.klippy, "k1os_slot": self.slot}[name]
    def register_endpoint(self, path, methods, cb): self.endpoints[path] = (methods, cb)
    def register_notification(self, event, notify_name=None): self.notifications[event] = notify_name
    def send_event(self, event, *args): self.events.append((event, args))
    def error(self, msg, code=400): return ServerError(msg, code)
    def get_event_loop(self): return Loop()


class Config:
    def __init__(self, server, opts): self.server, self.opts = server, opts
    def get_server(self): return self.server
    def get(self, key, default=None): return self.opts.get(key, default)
    def getint(self, key, default=None): return int(self.opts.get(key, default))


# the eMMC as files, slot 1 running and kept
env = dict(os.environ, K1OS_SLOT_MARKER=T + "/p1", K1OS_SLOT_KEEP=T + "/boot-keep",
           K1OS_SLOT_CMDLINE=T + "/cmdline", K1OS_SLOT_PART=T + "/p", K1OS_SLOT_RUN=T,
           K1OS_SLOT_FW_PRINTENV=T + "/none", K1OS_SLOT_FW_SETENV=T + "/none",
           K1OS_UPDATE_PART=T + "/p", K1OS_UPDATE_DROP_CACHES=T + "/drop")
tool = T + "/update"
open(T + "/slot", "w").write("#!/bin/sh\nexec sh %s \"$@\"\n" % SLOT)
open(tool, "w").write("#!/bin/sh\nexec %s %s \"$@\"\n" % (sys.executable, UPDATE))
os.chmod(T + "/slot", 0o755); os.chmod(tool, 0o755)
env["K1OS_UPDATE_SLOT"] = T + "/slot"
os.environ.update(env)
old = b"hsqs" + bytes(8188)
for p in (5, 6, 7, 8):
    open(T + "/p%d" % p, "wb").write(old + b"\xee" * (64 * 1024 - len(old)))
open(T + "/cmdline", "w").write("console=ttyS2 root=/dev/mmcblk0p7 rootwait ro\n")
open(T + "/p1", "wb").write(b"ota:kernel\n\n".ljust(512, b"\0"))
subprocess.run(["sh", SLOT, "keep"], env=env, stdout=subprocess.DEVNULL)
open(T + "/os-release", "w").write('ID=k1os\nVERSION="1.1.0 (helix)"\nVERSION_ID=1.1.0\n')


def release(server, tag):
    kernel = bytes((i * 3 + 1) % 251 for i in range(13 * 1024 + 5))
    rootfs = b"hsqs" + bytes((i * 7 + 2) % 251 for i in range(40 * 1024 - 4))
    names = {"kernel": f"datel-os-{tag}-xImage", "rootfs": f"datel-os-{tag}-rootfs.squashfs"}
    sums = "".join(f"{hashlib.sha256(d).hexdigest()}  {names[r]}\n"
                   for r, d in (("kernel", kernel), ("rootfs", rootfs)))
    assets = []
    for name, data in ((names["kernel"], kernel), (names["rootfs"], rootfs),
                       (f"datel-os-{tag}.ota.img", b"stock updater"), ("SHA256SUMS", sums.encode())):
        url = "https://example.invalid/" + name
        server.http.files[url] = data
        assets.append({"name": name, "size": len(data), "browser_download_url": url})
    server.http.release = {"tag_name": tag, "body": "What is new", "published_at": "2026-11-29T10:00:00Z",
                           "assets": assets}
    return kernel, rootfs


async def install(comp):
    st = await comp.start_install()
    await comp.task
    return st


async def main():
    server = Server()
    comp = mod.load_component(Config(server, {"path": T + "/dl", "tool": tool,
                                              "os_release": T + "/os-release", "watchdog": 30}))
    ep = server.endpoints
    check("endpoints", {p: m for p, (m, _) in ep.items()},
          {"/server/k1os/update": ["GET"], "/server/k1os/update/check": ["POST"],
           "/server/k1os/update/install": ["POST"]})
    check("notification", server.notifications, {"k1os_update:changed": "k1os_update_changed"})
    st = await ep["/server/k1os/update"][1](None)
    check("current version from os-release", (st["current"], st["state"]), ("1.1.0", "idle"))

    # no release at all
    st = await ep["/server/k1os/update/check"][1](None)
    check("GitHub error: reported", (st["state"], st["available"], "404" in st["message"]), ("error", False, True))

    # the same version: nothing to do
    release(server, "v1.1.0")
    st = await comp.check()
    check("same version: up to date", (st["state"], st["latest"], st["available"]), ("idle", "1.1.0", False))
    try:
        await comp.start_install()
        check("no update: install refused", "ran", "refused")
    except ServerError as e:
        check("no update: install refused", e.code, 409)

    # a newer one
    kernel, rootfs = release(server, "v1.2.0")
    st = await comp.check()
    check("newer release: available", (st["latest"], st["available"], st["notes"]), ("1.2.0", True, "What is new"))
    check("size counts the three files", st["size"], len(kernel) + len(rootfs) + len(server.http.files["https://example.invalid/SHA256SUMS"]))

    # never while a print runs, nor when Klipper does not say
    for state, word in (("printing", "printing"), ("paused", "paused"), (None, "does not say")):
        server.klippy.state = state
        try:
            await comp.start_install()
            check(f"print state {state}: refused", "ran", "refused")
        except ServerError as e:
            check(f"print state {state}: refused", (e.code, word in str(e)), (409, True))
    # nor during a calibration or a macro, which print_stats does not show
    server.klippy.state, server.klippy.idle = "standby", "Printing"
    try:
        await comp.start_install()
        check("G-code running: refused", "ran", "refused")
    except ServerError as e:
        check("G-code running: refused", (e.code, "calibration" in str(e)), (409, True))
    server.klippy.idle = "Idle"
    check("refusals wrote nothing", open(T + "/p6", "rb").read(16), old[:16])
    server.klippy.state = "standby"

    # a download that does not match SHA256SUMS is never written
    server.http.corrupt = "https://example.invalid/datel-os-v1.2.0-rootfs.squashfs"
    await install(comp)
    check("bad checksum: error", (comp.state["state"], "checksum" in comp.state["message"]), ("error", True))
    check("bad checksum: slot 2 untouched", open(T + "/p8", "rb").read(16), old[:16])
    check("bad checksum: downloads removed", os.listdir(T + "/dl"), [])
    server.http.corrupt = None

    # a print that starts during the download stops the update before the write
    real = server.http.download_file
    async def start_print(*a, **k):
        r = await real(*a, **k)
        if a[0].endswith("xImage"):
            server.klippy.state = "printing"
        return r
    server.http.download_file = start_print
    await install(comp)
    check("print started mid-download: stopped", (comp.state["state"], "printing" in comp.state["message"]), ("error", True))
    check("... before anything was written", open(T + "/p6", "rb").read(16), old[:16])
    server.http.download_file = real
    server.klippy.state = "complete"

    # the update
    server.events.clear()
    st = await comp.start_install()
    check("install starts at once", st["state"], "downloading")
    await comp.task
    check("install: ready", (comp.state["state"], comp.state["progress"], comp.state["available"]), ("ready", 100, False))
    check("kernel in p6", open(T + "/p6", "rb").read(len(kernel)), kernel)
    check("rootfs in p8", open(T + "/p8", "rb").read(len(rootfs)), rootfs)
    marker = open(T + "/p1", "rb").read(512).split(b"\n")[0]
    check("next boot is slot 2", marker, b"ota:kernel2")
    check("boot-keep still names slot 1", open(T + "/boot-keep").read().strip(), "ota:kernel")
    states = [a[0]["state"] for e, a in server.events]
    check("notifications go through every step",
          [s for i, s in enumerate(states) if i == 0 or states[i - 1] != s],
          ["downloading", "verifying", "writing", "ready"])
    check("writing reports progress", any(a[0]["state"] == "writing" and 0 < a[0]["progress"] < 100
                                          for e, a in server.events), True)
    check("downloads removed", os.listdir(T + "/dl"), [])

    # on the new system's trial nothing is installed until it is kept
    open(T + "/cmdline", "w").write("console=ttyS2 root=/dev/mmcblk0p8 rootwait ro\n")
    subprocess.run(["sh", SLOT, "trial"], env=env, stdout=subprocess.DEVNULL)
    release(server, "v1.3.0")
    await comp.check()
    try:
        await comp.start_install()
        check("on trial: install refused", "ran", "refused")
    except ServerError as e:
        check("on trial: install refused", (e.code, "keep it first" in str(e)), (409, True))


asyncio.run(main())
shutil.rmtree(T, ignore_errors=True)
print("k1os_update: all tests passed" if not fails else "k1os_update: %d FAILED" % fails)
sys.exit(1 if fails else 0)
