# Test of the Moonraker component k1os_metrics against the real
# k1os-metrics-switch, with a fake systemctl and a flag file in a temporary
# directory:
#   python3 k1os_metrics_test.py <k1os_metrics.py> <k1os-metrics-switch>
# The recipe runs it on the build host (do_compile).
import asyncio, importlib.util, os, stat, sys, tempfile

COMPONENT, SWITCH = sys.argv[1], os.path.abspath(sys.argv[2])
spec = importlib.util.spec_from_file_location("k1os_metrics", COMPONENT)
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


class Klippy:
    def __init__(self): self.sent = []
    async def run_gcode(self, script, default=None): self.sent.append(script)


class Server:
    def __init__(self): self.klippy, self.methods, self.endpoints = Klippy(), {}, {}
    def lookup_component(self, name): return self.klippy
    def register_remote_method(self, name, cb): self.methods[name] = cb
    def register_endpoint(self, path, methods, cb): self.endpoints[path] = (methods, cb)
    def error(self, msg, code=400): return RuntimeError(msg)


class Config:
    def __init__(self, server, tool): self.server, self.tool = server, tool
    def get_server(self): return self.server
    def get(self, key, default=None): return self.tool if key == "tool" else default


T = tempfile.mkdtemp()
# systemctl stand-in: start/stop write the state, is-active reads it; start
# fails when told to (K1OS_TEST_START_FAILS), as a unit that does not start
fake = os.path.join(T, "systemctl")
with open(fake, "w") as f:
    f.write("""#!/bin/sh
S=%s/state
case "$1" in
start) [ -n "$K1OS_TEST_START_FAILS" ] && { echo failed > $S; exit 1; }; echo active > $S ;;
stop) echo inactive > $S ;;
is-active) s=$(cat $S 2>/dev/null || echo inactive); echo $s; [ "$s" = active ] ;;
esac
""" % T)
os.chmod(fake, stat.S_IRWXU)
FLAG = os.path.join(T, "data", "k1os", "metrics.enabled")
os.environ.update(K1OS_METRICS_FLAG=FLAG, K1OS_SYSTEMCTL=fake)

server = Server()
comp = mod.load_component(Config(server, SWITCH))
check("endpoints", sorted(server.endpoints), ["/server/k1os/metrics", "/server/k1os/metrics/disable", "/server/k1os/metrics/enable"])
check("remote methods", sorted(server.methods), ["k1os_metrics_off", "k1os_metrics_on", "k1os_metrics_status"])


async def call(path):
    return await server.endpoints[path][1](None)


async def main():
    st = await call("/server/k1os/metrics")
    check("off by default", (st["enabled"], st["active"], st["port"]), (False, False, 9101))
    st = await call("/server/k1os/metrics/enable")
    check("enable", (st["enabled"], st["active"]), (True, True))
    check("flag written", os.path.exists(FLAG), True)
    await server.methods["k1os_metrics_status"]()
    check("console says on", "metrics export is on" in server.klippy.sent[-1], True)
    st = await call("/server/k1os/metrics/disable")
    check("disable", (st["enabled"], st["active"]), (False, False))
    check("flag removed", os.path.exists(FLAG), False)
    await server.methods["k1os_metrics_off"]()
    check("console says off", "export is off" in server.klippy.sent[-1], True)
    os.environ["K1OS_TEST_START_FAILS"] = "1"
    try:
        await call("/server/k1os/metrics/enable")
        check("a unit that does not start is an error", "no error", "error")
    except RuntimeError as e:
        check("a unit that does not start is an error", "failed" in str(e), True)
    del os.environ["K1OS_TEST_START_FAILS"]
    await server.methods["k1os_metrics_on"]()
    check("macro turns it on", "metrics export is on" in server.klippy.sent[-1], True)
    check("gcode string is safe", mod._gcode_str('a"b\nc'), "a b c")
    check("parse", mod.parse_status("enabled: yes\nactive: failed\nport: x\n"),
          {"enabled": True, "active": False, "port": 9101, "path": "/metrics"})


asyncio.run(main())
sys.exit(1 if fails else 0)
