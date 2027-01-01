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
# Two attempts then gives up while still reporting the specific error.
state["info"]={"state":"error","state_message":"Can not update MCU 'mcu' config as it is shutdown"}
count=[]
def restart_fail(_b): count.append(True); return {"result":"ok"}
mod.recover_mcu("http://x", timeout=2, poll=0.01, delay=0, attempts=2,
                post_restart=restart_fail, info_fn=info, sleep=lambda _s: None)
check("retry limit: exactly two attempts", len(count)==2, len(count))
check("regex: boot error matches", mod.is_mcu_shutdown_boot_error("Can not update MCU 'mcu' config as it is shutdown"))
check("regex: runtime shutdown ignored", not mod.is_mcu_shutdown_boot_error("MCU 'mcu' shutdown: Timer too close"))
print("k1os_mcu_recovery: %d checks, %d failed" % (CHECKS, len(FAILS)))
sys.exit(1 if FAILS else 0)
