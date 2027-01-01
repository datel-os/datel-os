#!/usr/bin/env python3
"""Host-side tests for k1os-mcu-recovery (fake Moonraker, no printer)."""
from __future__ import annotations
import importlib.machinery, importlib.util, os, sys
SCRIPT = os.path.abspath(sys.argv[1])
loader = importlib.machinery.SourceFileLoader("k1os_mcu_recovery", SCRIPT)
spec = importlib.util.spec_from_loader("k1os_mcu_recovery", loader)
mod = importlib.util.module_from_spec(spec); loader.exec_module(mod)
FAILS=[]; CHECKS=0
def check(what, cond, detail=""):
    global CHECKS; CHECKS += 1
    if cond: print("ok   %s" % what)
    else: FAILS.append(what); print("FAIL %s%s" % (what, (": "+str(detail)) if detail else ""))
# Warm-reboot MCU shutdown -> one FIRMWARE_RESTART then ready.
state={"info":{"state":"error","state_message":"Can not update MCU 'mcu' config as it is shutdown"}}
restarted=[]; console=[]
def info(_b): return state["info"]
def restart(_b):
    restarted.append(True); state["info"]={"state":"ready","state_message":"Printer is ready"}; return {"result":"ok"}
info_out = mod.recover_mcu("http://x", timeout=2, poll=0.01, delay=0, attempts=2,
                           post_restart=restart, info_fn=info, sleep=lambda _s: None)
check("recovery: restarted once", len(restarted)==1, restarted)
check("recovery: ready afterwards", info_out.get("state")=="ready", info_out)
# Unrelated Klipper error untouched.
state["info"]={"state":"shutdown","state_message":"MCU 'mcu' shutdown: Timer too close"}
restarted.clear()
info_out=mod.recover_mcu("http://x", timeout=2, poll=0.01, delay=0, attempts=2,
                         post_restart=restart, info_fn=info, sleep=lambda _s: None)
check("unrelated error: no restart", restarted==[], restarted)
check("unrelated error: state returned", info_out.get("state")=="shutdown", info_out)
class Fake:
    """A clock that only sleep() moves, and Klipper's state as a function of it."""
    def __init__(self, state_at): self.t=0.0; self.state_at=state_at; self.restarts=[]
    def info(self, _b): return self.state_at(self)
    def restart(self, _b): self.restarts.append(self.t)
    def sleep(self, s): self.t+=s
    def run(self, timeout=90): return mod.recover_mcu("http://x", timeout, 1.0, 2.0, 2, post_restart=self.restart,
                                                      info_fn=self.info, sleep=self.sleep, clock=lambda: self.t)
ERR={"state":"error","state_message":"Can not update MCU 'mcu' config as it is shutdown"}
READY={"state":"ready","state_message":"Printer is ready"}
# The old error is still reported for 5 s after the restart: no second one.
f=Fake(lambda s: ERR if not s.restarts or s.t<s.restarts[0]+5 else ({} if s.t<s.restarts[0]+8 else READY))
out=f.run()
check("old error: one restart only", len(f.restarts)==1, f.restarts)
check("old error: ready afterwards", out.get("state")=="ready", out)
# Klipper went down and came back with the same error: a second restart, at once.
f=Fake(lambda s: ERR if not s.restarts or s.t>=s.restarts[0]+4 and len(s.restarts)==1 else ({"state":"startup"} if s.t<s.restarts[-1]+4 else READY))
out=f.run()
check("new error: second restart", len(f.restarts)==2 and f.restarts[1]-f.restarts[0]<mod.SETTLE, f.restarts)
check("new error: ready afterwards", out.get("state")=="ready", out)
# The restart had no effect at all: tried again once the settle time is over.
f=Fake(lambda s: ERR); f.run()
check("no effect: two restarts, settle time apart", len(f.restarts)==2 and f.restarts[1]-f.restarts[0]>=mod.SETTLE, f.restarts)
# Two attempts then gives up while still reporting the specific error.
state["info"]={"state":"error","state_message":"Can not update MCU 'mcu' config as it is shutdown"}
count=[]
def restart_fail(_b): count.append(True); return {"result":"ok"}
ticks=iter(range(10**6))
mod.recover_mcu("http://x", timeout=90, poll=0.01, delay=0, attempts=2,
                post_restart=restart_fail, info_fn=info, sleep=lambda _s: None, clock=lambda: float(next(ticks)))
check("retry limit: exactly two attempts", len(count)==2, len(count))
check("message: MCU named", mod.shutdown_mcu("Can not update MCU 'nozzle_mcu' config as it is shutdown\nOnce the...")=="nozzle_mcu")
check("message: runtime shutdown ignored", mod.shutdown_mcu("MCU 'mcu' shutdown: Timer too close") is None)
check("message: log line ignored", mod.shutdown_mcu("MCU 'mcu' is in a shutdown state - attempting reset") is None)
print("k1os_mcu_recovery: %d checks, %d failed" % (CHECKS, len(FAILS)))
sys.exit(1 if FAILS else 0)
