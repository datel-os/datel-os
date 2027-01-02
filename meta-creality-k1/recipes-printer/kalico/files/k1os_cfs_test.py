# Test of the Moonraker component k1os_cfs with a printer.cfg and an adapter
# in a temporary directory and a Klipper that restarts as told:
#   python3 k1os_cfs_test.py <k1os_cfs.py>
# The recipe runs it on the build host (do_compile).
import asyncio, importlib.util, os, sys, tempfile

spec = importlib.util.spec_from_file_location("k1os_cfs", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
fails = 0


def check(what, got, want):
    global fails
    if got == want:
        print("ok   %s" % what)
    else:
        fails += 1
        print("FAIL %s: got %r, want %r" % (what, got, want))


class State:
    def __init__(self, name, message=""): self.name, self.message = name, message


class Klipper:
    """klippy_connection and klippy_apis; `breaks` is the error it starts with
    while printer.cfg includes the CFS"""
    def __init__(self, path):
        self.path, self.state, self.breaks, self.restarts = path, State("READY"), None, 0
        self.print, self.idle, self.y = "standby", "Ready", 226.0

    async def query_objects(self, objects):
        return {"print_stats": {"state": self.print}, "idle_timeout": {"state": self.idle},
                "configfile": {"settings": {"stepper_y": {"position_max": self.y}}}}

    async def do_restart(self, gc):
        self.restarts += 1
        self.state = State("DISCONNECTED")
        bad = self.breaks and "cfs_" in open(self.path).read()
        new = State("ERROR", self.breaks) if bad else State("READY")
        asyncio.get_running_loop().call_later(0.03, lambda: setattr(self, "state", new))


class Timer:
    def __init__(self, cb): self.cb = cb
    def start(self, delay=0): pass
    def stop(self): pass


class Server:
    def __init__(self, path): self.klipper, self.endpoints, self.events = Klipper(path), {}, []
    def lookup_component(self, name): return self.klipper
    def register_notification(self, event, name): pass
    def register_endpoint(self, path, methods, cb): self.endpoints[path] = cb
    def get_event_loop(self): return self
    def register_timer(self, cb): self.timer = Timer(cb); return self.timer
    def send_event(self, name, data): self.events.append(data)
    def error(self, msg, code=400): return RuntimeError(msg)


class Config:
    def __init__(self, server): self.server = server
    def get_server(self): return self.server


T = tempfile.mkdtemp()
CFG, TTY = os.path.join(T, "printer.cfg"), os.path.join(T, "tty")
SAVED = mod.SAVE_CONFIG_MARK + "\n#*# [bed_mesh default]\n"
STOCK = "[include gcode_macro.cfg]\n[mcu]\nserial: /dev/ttyS7\n\n" + SAVED
mod.CONFIG, mod.ADAPTER = CFG, TTY


def put(text):
    with open(CFG, "w") as f:
        f.write(text)


put(STOCK)
server = Server(CFG)
comp = mod.load_component(Config(server))
comp.poll = 0.01
k = server.klipper


async def call(name=""):
    return await server.endpoints["/server/k1os/cfs" + name](None)


async def refused(name):
    try:
        await call(name)
    except RuntimeError as e:
        return str(e)
    return "not refused"


async def main():
    check("nothing plugged in", await call(), {"present": False, "enabled": False})
    check("not without the box", await refused("/enable"), "The CFS is not connected")
    check("printer.cfg untouched", open(CFG).read(), STOCK)
    open(TTY, "w").close()
    await server.timer.cb(0.0)
    check("plugged in: the screen hears of it", server.events, [{"present": True, "enabled": False}])
    await server.timer.cb(5.0)
    check("once", len(server.events), 1)

    other = os.path.join(T, "adxl.cfg")
    with open(other, "w") as f:
        f.write("[mcu adxl]\nserial: /dev/serial/by-id/usb-1a86_USB_Serial-if00-port0\n")
    check("an adapter of something else", await call(), {"present": False, "enabled": False})
    with open(other, "w") as f:
        f.write("#serial: /dev/ttyUSB0\n")
    check("a comment is no use", (await call())["present"], True)

    k.print = "printing"
    check("not in a print", await refused("/enable"), "Not while a print runs")
    k.print, k.idle = "standby", "Printing"
    check("not in a macro", await refused("/enable"), "A calibration or a macro is running")
    k.idle = "Ready"
    check("no restart so far", k.restarts, 0)

    check("on", await call("/enable"), {"present": True, "enabled": True})
    text = open(CFG).read()
    check("the include is before SAVE_CONFIG",
          text.index("[include /usr/share/k1os/cfs_k1*.cfg]") < text.index(mod.SAVE_CONFIG_MARK), True)
    check("the saved values stay", text.endswith("\n" + SAVED), True)
    check("one restart", k.restarts, 1)
    await call("/enable")
    check("on again does nothing", (k.restarts, open(CFG).read()), (1, text))
    os.remove(TTY)
    check("unplugged it stays on", await call(), {"present": False, "enabled": True})
    k.state = State("ERROR", "x")
    check("off, also when Klipper is down", (await call("/disable"))["enabled"], False)
    check("no trace is left", "cfs" in open(CFG).read().lower(), False)
    check("the rest is as before", open(CFG).read().split(), STOCK.split())

    open(TTY, "w").close()
    k.breaks, k.y = "Option 'serial' is not valid\nmore", 306.0
    n = k.restarts
    check("a Klipper that does not start with it", await refused("/enable"),
          "Klipper did not start with the CFS, it is off again: Option 'serial' is not valid")
    check("goes back", (k.restarts - n, k.state.name, "cfs" in open(CFG).read().lower()), (2, "READY", False))
    k.breaks = None
    await call("/enable")
    check("K1 Max", "cfs_max*.cfg" in open(CFG).read(), True)
    put("[mcu]\n")
    await call("/enable")
    check("without SAVE_CONFIG", open(CFG).read().startswith("[mcu]\n\n" + mod.COMMENT), True)
    os.remove(CFG)
    check("without a printer.cfg", await call(), {"present": False, "enabled": False})


asyncio.run(main())
sys.exit(1 if fails else 0)
