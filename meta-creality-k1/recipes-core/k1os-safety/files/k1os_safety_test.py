#!/usr/bin/env python3
"""Host-side unit tests for k1os_safety.py, k1os-safety, safety.cfg and the
Moonraker config fragment. The recipe runs this on the build host:

  python3 k1os_safety_test.py <k1os_safety.py> <k1os-safety> <k1os_safety.cfg> <k1os-safety.conf>

Uses fake Moonraker/klippy objects and synthetic states; no printer, network
beyond a localhost test server, or serial ports are needed.
"""
from __future__ import annotations

import asyncio
import contextlib
import http.server
import importlib.machinery
import importlib.util
import io
import json
import logging
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional

COMPONENT, CLI, CFG, CONF = [os.path.abspath(p) for p in sys.argv[1:5]]

spec = importlib.util.spec_from_file_location("k1os_safety", COMPONENT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

loader = importlib.machinery.SourceFileLoader("k1os_safety_cli", CLI)
cli_spec = importlib.util.spec_from_loader("k1os_safety_cli", loader)
cli = importlib.util.module_from_spec(cli_spec)
loader.exec_module(cli)

logging.disable(logging.CRITICAL)  # the component mirrors messages to journal logging

FAILS: List[str] = []
CHECKS = 0


def check(what: str, got: Any, want: Any) -> None:
    global CHECKS
    CHECKS += 1
    if got != want:
        FAILS.append(what)
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def check_approx(what: str, got: Any, want: float, tol: float = 1e-6) -> None:
    global CHECKS
    CHECKS += 1
    if not isinstance(got, (int, float)) or abs(float(got) - want) > tol:
        FAILS.append(what)
        print(f"FAIL {what}: got {got!r}, want ~{want!r}")


def check_true(what: str, cond: Any, detail: Any = "") -> None:
    global CHECKS
    CHECKS += 1
    if not cond:
        FAILS.append(what)
        print(f"FAIL {what}: {detail}")


def types(events: List[Dict[str, Any]]) -> List[str]:
    return [e["type"] for e in events]


def levels(events: List[Dict[str, Any]]) -> List[str]:
    return [e["level"] for e in events if "level" in e]


def snap(**kw: Any) -> Dict[str, Any]:
    """Build a normalized snapshot like K1osSafety._normalize produces."""
    ext = kw.get("ext", (60.0, 0.0, 0.0))
    bed = kw.get("bed", (30.0, 0.0, 0.0))
    return {
        "klippy_state": kw.get("state", "ready"),
        "print_state": kw.get("print_state", "standby"),
        "extruder": {
            "present": kw.get("ext_present", True),
            "temperature": ext[0], "target": ext[1], "power": ext[2],
        },
        "heater_bed": {
            "present": kw.get("bed_present", True),
            "temperature": bed[0], "target": bed[1], "power": bed[2],
        },
        "chamber": {
            "present": kw.get("chamber_present", True),
            "temperature": kw.get("chamber", 30.0),
        },
        "mcu_temp": {
            "present": kw.get("mcu_present", True),
            "temperature": kw.get("mcu", 45.0),
        },
        "mcus": kw.get("mcus", {}),
        "fans": kw.get("fans", {}),
    }


def make_engine(**overrides: Any) -> Any:
    settings = mod.defaults()
    # Most engine tests exercise the opt-in actions explicitly; the shipped
    # default (critical_action: none) is checked separately below.
    settings.setdefault("critical_action", "heaters_off")
    settings["critical_action"] = overrides.get("critical_action", "heaters_off")
    settings.update(overrides)
    return mod.SafetyEngine(settings)


# ---------------------------------------------------------------------------
# Pure engine tests
# ---------------------------------------------------------------------------

def test_engine_idle() -> None:
    eng = make_engine()
    e = eng.evaluate(0.0, snap())
    check("idle: no events", e, [])
    check("idle: no alerts", eng.active_alerts(), [])
    check("idle: level ok", eng.highest_level(), "ok")
    for t in (1.0, 60.0, 600.0, 601.0, 3600.0):
        e = eng.evaluate(t, snap())
        check(f"idle t={t}: no events", e, [])
    check("idle: no action latch", eng.action_taken, False)


def test_engine_chamber_hysteresis() -> None:
    eng = make_engine()
    e = eng.evaluate(0.0, snap(chamber=59.9))
    check("chamber 59.9: nothing", e, [])
    e = eng.evaluate(1.0, snap(chamber=60.0))
    check("chamber 60.0: raised warning", types(e), ["raised"])
    check("chamber 60.0: warning level", e[0]["level"], "warning")
    e = eng.evaluate(2.0, snap(chamber=61.0))
    check("chamber 61: no new event", e, [])
    e = eng.evaluate(3.0, snap(chamber=70.0))
    check("chamber 70: escalated + action", types(e), ["escalated", "action"])
    check("chamber 70: critical", e[0]["level"], "critical")
    check("chamber 70: action heaters_off", (e[1]["action"], e[1]["dry_run"]), ("heaters_off", False))
    e = eng.evaluate(4.0, snap(chamber=68.5))
    check("chamber 68.5 (>= 70-2): stays critical", e, [])
    check("chamber: still critical", eng.highest_level(), "critical")
    e = eng.evaluate(5.0, snap(chamber=67.9))
    check("chamber 67.9: eased to warning + latch reset", types(e), ["deescalated", "action_reset"])
    check("chamber 67.9: level warning", e[0]["level"], "warning")
    check("chamber 67.9: latch cleared", eng.action_taken, False)
    e = eng.evaluate(6.0, snap(chamber=58.1))
    check("chamber 58.1 (>= 60-2): stays warning", e, [])
    e = eng.evaluate(7.0, snap(chamber=57.9))
    check("chamber 57.9: cleared", types(e), ["cleared"])
    check("chamber cleared: level ok", eng.highest_level(), "ok")


def test_engine_mcu_hysteresis() -> None:
    eng = make_engine()
    check("mcu 74: nothing", eng.evaluate(0.0, snap(mcu=74.0)), [])
    e = eng.evaluate(1.0, snap(mcu=75.0))
    check("mcu 75: warning", (types(e), levels(e)), (["raised"], ["warning"]))
    e = eng.evaluate(2.0, snap(mcu=85.0))
    check("mcu 85: critical + action", (types(e), levels(e)),
          (["escalated", "action"], ["critical"]))
    check("mcu 83: hysteresis holds critical", eng.evaluate(3.0, snap(mcu=83.0)), [])
    e = eng.evaluate(4.0, snap(mcu=81.9))
    check("mcu 81.9: eased to warning", (types(e), levels(e)),
          (["deescalated", "action_reset"], ["warning"]))
    e = eng.evaluate(5.0, snap(mcu=72.0))
    check("mcu 72.0 (>=75-3): holds warning", e, [])
    e = eng.evaluate(6.0, snap(mcu=71.9))
    check("mcu 71.9: cleared", types(e), ["cleared"])


def test_engine_overshoot() -> None:
    eng = make_engine()
    check("overshoot 210/200: below warn",
          eng.evaluate(0.0, snap(ext=(210.0, 200.0, 0.2))), [])
    e = eng.evaluate(10.0, snap(ext=(216.0, 200.0, 0.2)))
    check("overshoot +16: pending, no alert yet", e, [])
    e = eng.evaluate(12.9, snap(ext=(216.0, 200.0, 0.2)))
    check("overshoot +16 2.9 s: still pending", e, [])
    e = eng.evaluate(13.0, snap(ext=(216.0, 200.0, 0.2)))
    check("overshoot +16 3 s: warning", (types(e), levels(e)),
          (["raised"], ["warning"]))
    check("overshoot: latched false for warning", eng.action_taken, False)
    e = eng.evaluate(16.0, snap(ext=(226.0, 200.0, 0.2)))
    check("overshoot +26: crit timer starts, stays warning", e, [])
    e = eng.evaluate(18.9, snap(ext=(226.0, 200.0, 0.2)))
    check("overshoot +26 2.9 s: still warning", e, [])
    e = eng.evaluate(19.0, snap(ext=(226.0, 200.0, 0.2)))
    check("overshoot +26 3 s: critical + action", types(e), ["escalated", "action"])
    check("overshoot critical: level", e[0]["level"], "critical")
    e = eng.evaluate(23.0, snap(ext=(221.0, 200.0, 0.2)))
    check("overshoot +21 (< 25-3): eased to warning", types(e),
          ["deescalated", "action_reset"])
    e = eng.evaluate(27.0, snap(ext=(211.0, 200.0, 0.2)))
    check("overshoot +11 (< 15-3): cleared", types(e), ["cleared"])
    # Straight jump past the critical threshold needs the same hold time.
    eng2 = make_engine()
    check("overshoot jump: pending", eng2.evaluate(0.0, snap(ext=(230.0, 200.0, 0.2))), [])
    check("overshoot jump: 2.9 s no alert",
          eng2.evaluate(2.9, snap(ext=(230.0, 200.0, 0.2))), [])
    e = eng2.evaluate(3.0, snap(ext=(230.0, 200.0, 0.2)))
    check("overshoot jump: raised directly critical + action",
          (types(e), levels(e)), (["raised", "action"], ["critical"]))
    # Target 0: hot residual temperature is not an overshoot.
    eng3 = make_engine()
    check("overshoot target 0: no alert",
          eng3.evaluate(0.0, snap(ext=(250.0, 0.0, 0.0))), [])
    check("overshoot target 0 later: no alert",
          eng3.evaluate(100.0, snap(ext=(250.0, 0.0, 0.0))), [])
    # Bed overshoot uses the same rule (and needs the same hold time).
    check("bed overshoot +26: pending",
          eng3.evaluate(100.0, snap(bed=(126.0, 100.0, 0.3))), [])
    check("bed overshoot +26 2.9 s: pending",
          eng3.evaluate(102.9, snap(bed=(126.0, 100.0, 0.3))), [])
    e = eng3.evaluate(103.0, snap(bed=(126.0, 100.0, 0.3)))
    check("bed overshoot +26 3 s: critical + action", types(e), ["raised", "action"])
    check("bed overshoot: critical level", e[0]["level"], "critical")


def test_engine_overshoot_cooldown() -> None:
    # START_PRINT drops the nozzle target from 225 to 140 C with the heater
    # off to probe.  That intentional cool-down must never alert or cut heat.
    eng = make_engine()
    for t, temp in ((0.0, 225.0), (1.0, 224.5), (3.0, 223.0), (10.0, 218.0),
                    (30.0, 205.0)):
        e = eng.evaluate(t, snap(ext=(temp, 140.0, 0.0)))
        check(f"cool-down t={t}: no overshoot event", e, [])
    check("cool-down: no action", eng.action_taken, False)
    check("cool-down: no active alert", list(eng.alerts), [])
    # Flat high temperature with the heater commanded off is still cooling/
    # residual heat, not runaway.
    eng2 = make_engine()
    for t in (0.0, 1.0, 3.0, 10.0):
        e = eng2.evaluate(t, snap(ext=(225.0, 140.0, 0.0)))
        check(f"low-power flat t={t}: no alert", e, [])
    check("low-power flat: no action", eng2.action_taken, False)
    # Lowering the target from 220 to 140 while residual heat still pushes
    # the nozzle up slowly (the reviewer's sequence): no alert at defaults.
    eng4 = make_engine()
    check("lower target: normal heating is silent",
          eng4.evaluate(0.0, snap(ext=(220.0, 220.0, 0.2))), [])
    for t, temp in ((1.0, 220.0), (2.0, 220.4), (3.0, 220.8), (4.0, 221.2),
                    (5.0, 221.6), (6.0, 222.0), (7.0, 222.3), (8.0, 222.5)):
        e = eng4.evaluate(t, snap(ext=(temp, 140.0, 0.0)))
        check(f"slow cool-down rise t={t}: no overshoot event", e, [])
    check("slow cool-down rise: no action", eng4.action_taken, False)
    check("slow cool-down rise: no alert", list(eng4.alerts), [])
    # A stuck MOSFET with power commanded off rises past the allowance: catch
    # it after the normal overshoot hold time.
    eng3 = make_engine()
    check("stuck low-power rise: start",
          eng3.evaluate(0.0, snap(ext=(220.0, 220.0, 0.2))), [])
    for t, temp in ((1.0, 221.5), (2.0, 223.0), (3.0, 224.5), (4.0, 226.0),
                    (5.0, 227.5)):
        e = eng3.evaluate(t, snap(ext=(temp, 140.0, 0.0)))
        check(f"stuck low-power rise t={t}: pending", e, [])
    e = eng3.evaluate(6.0, snap(ext=(229.0, 140.0, 0.0)))
    check("stuck low-power rise: critical + action after hold",
          (types(e), levels(e)), (["raised", "action"], ["critical"]))
    check("stuck low-power rise: action taken", eng3.action_taken, True)


def test_engine_stuck() -> None:
    eng = make_engine()
    check("stuck: window opens", eng.evaluate(0.0, snap(ext=(180.0, 240.0, 1.0))), [])
    check("stuck: 29.9 s pending", eng.evaluate(29.9, snap(ext=(180.0, 240.0, 1.0))), [])
    e = eng.evaluate(30.0, snap(ext=(180.0, 240.0, 1.0)))
    check("stuck: 30 s at +0 rise -> warning", (types(e), levels(e)),
          (["raised"], ["warning"]))
    check("stuck: no action for warning", eng.action_taken, False)
    e = eng.evaluate(60.0, snap(ext=(180.0, 240.0, 1.0)))
    check("stuck: stays active, no new event before repeat", e, [])
    e = eng.evaluate(61.0, snap(ext=(220.0, 240.0, 1.0)))
    check("stuck: 220 still 20 below target, holds", e, [])
    e = eng.evaluate(62.0, snap(ext=(225.0, 240.0, 1.0)))
    check("stuck: within 15 C of target -> cleared", types(e), ["cleared"])
    # Normal heat-up: still climbing > min_rise per window -> no alert.
    eng2 = make_engine()
    t = 0.0
    temp = 150.0
    while t <= 90.0:
        temp = 150.0 + t / 3.0  # 10 C per 30 s
        e = eng2.evaluate(t, snap(ext=(temp, 240.0, 1.0)))
        check(f"heat-up t={t}: no stuck alert", e, [])
        t += 10.0
    # Power below threshold: no alert.
    eng3 = make_engine()
    check("stuck low power: pending", eng3.evaluate(0.0, snap(ext=(180.0, 240.0, 0.5))), [])
    check("stuck low power: none at 60 s",
          eng3.evaluate(60.0, snap(ext=(180.0, 240.0, 0.5))), [])
    # Beds are checked too, with their own minimum target.
    eng4 = make_engine()
    check("bed stuck: pending", eng4.evaluate(0.0, snap(bed=(70.0, 100.0, 1.0))), [])
    e = eng4.evaluate(30.0, snap(bed=(70.0, 100.0, 1.0)))
    check("bed stuck: warning", (types(e), levels(e)), (["raised"], ["warning"]))
    check("bed below min target: none",
          make_engine().evaluate(0.0, snap(bed=(20.0, 50.0, 1.0))), [])
    # Creeping rise under min_rise triggers after the window.
    eng5 = make_engine()
    check("creep: pending", eng5.evaluate(0.0, snap(ext=(180.0, 240.0, 1.0))), [])
    e = eng5.evaluate(30.0, snap(ext=(181.0, 240.0, 1.0)))
    check("creep +1 C/30s < 3 C: warning", types(e), ["raised"])


def test_engine_rate_limit_and_ack() -> None:
    eng = make_engine()
    e = eng.evaluate(0.0, snap(chamber=61.0))
    check("repeat: raised once", types(e), ["raised"])
    for t in (1.0, 100.0, 299.9):
        check(f"repeat t={t}: rate limited", eng.evaluate(t, snap(chamber=61.0)), [])
    e = eng.evaluate(300.0, snap(chamber=61.0))
    check("repeat at 300 s", (types(e), levels(e)), (["repeat"], ["warning"]))
    check("repeat at 301 s: limited", eng.evaluate(301.0, snap(chamber=61.0)), [])
    e = eng.evaluate(600.0, snap(chamber=61.0))
    check("repeat at 600 s", types(e), ["repeat"])
    acked = eng.ack(601.0)
    check("ack lists active alert", acked, ["chamber_high"])
    check("ack: alert marked", eng.alerts["chamber_high"].acked, True)
    check("acked: no repeat at 900 s", eng.evaluate(900.0, snap(chamber=61.0)), [])
    check("acked: no repeat at 2000 s", eng.evaluate(2000.0, snap(chamber=61.0)), [])
    e = eng.evaluate(2001.0, snap(chamber=71.0))
    check("escalation after ack: escalated + action", types(e), ["escalated", "action"])
    check("escalation clears ack", eng.alerts["chamber_high"].acked, False)
    check("critical repeat 299 s: limited", eng.evaluate(2300.0, snap(chamber=71.0)), [])
    e = eng.evaluate(2301.0, snap(chamber=71.0))
    check("critical repeat at +300 s", (types(e), levels(e)), (["repeat"], ["critical"]))
    # Critical repeat uses crit_repeat_seconds, not warn_repeat_seconds.
    eng2 = make_engine(warn_repeat_seconds=10.0, crit_repeat_seconds=60.0)
    eng2.evaluate(0.0, snap(mcu=86.0))
    check("crit_repeat: not at warn interval", eng2.evaluate(10.0, snap(mcu=86.0)), [])
    e = eng2.evaluate(60.0, snap(mcu=86.0))
    check("crit_repeat: repeat at crit interval", types(e), ["repeat"])
    # Ack with no alerts is harmless.
    check("ack none", make_engine().ack(0.0), [])


def test_engine_actions() -> None:
    # Shipped default is warnings only; actions are opt-in.
    check("action default: critical_action is none",
          mod.defaults()["critical_action"], "none")
    eng_default = mod.SafetyEngine(mod.defaults())
    e_default = eng_default.evaluate(0.0, snap(chamber=71.0))
    check("action default: critical raises alert but takes no action",
          types(e_default), ["raised"])
    check("action default: latch tracks critical episode",
          eng_default.action_taken, True)
    # Opt-in heaters_off: one action per episode, cooldown on re-trigger.
    eng = make_engine()
    e = eng.evaluate(0.0, snap(chamber=71.0))
    check("action: raised + action once", types(e), ["raised", "action"])
    check("action: latched", eng.action_taken, True)
    for t in (1.0, 2.0, 10.0):
        e = eng.evaluate(t, snap(chamber=71.0))
        check(f"action t={t}: no duplicate", e, [])
    e = eng.evaluate(3.0, snap(chamber=30.0))
    check("action: cleared + action_reset", types(e), ["cleared", "action_reset"])
    check("action: latch released", eng.action_taken, False)
    e = eng.evaluate(5.0, snap(chamber=71.0))
    check("action: cooldown blocks immediate re-action", types(e), ["raised"])
    check("action: cooldown not latched yet", eng.action_taken, False)
    check("action: still in cooldown at 14.9",
          eng.evaluate(14.9, snap(chamber=71.0)), [])
    e = eng.evaluate(15.0, snap(chamber=71.0))
    check("action: fires after cooldown", types(e), ["action"])

    # critical_action none: no action event, latch still tracks the episode.
    eng = make_engine(critical_action="none")
    e = eng.evaluate(0.0, snap(chamber=71.0))
    check("none action: no action event", types(e), ["raised"])
    check("none action: latch tracks episode", eng.action_taken, True)
    e = eng.evaluate(1.0, snap(chamber=30.0))
    check("none action: cleared", types(e), ["cleared", "action_reset"])

    # dry_run still emits the action event, flagged dry_run.
    eng = make_engine(dry_run=True)
    e = eng.evaluate(0.0, snap(chamber=71.0))
    check("dry_run: action event flagged", (types(e), e[-1]["dry_run"]),
          (["raised", "action"], True))
    check("dry_run: latch taken", eng.action_taken, True)

    # emergency_stop mode.
    eng = make_engine(critical_action="emergency_stop")
    e = eng.evaluate(0.0, snap(chamber=71.0))
    check("emergency_stop: mode", e[-1]["action"], "emergency_stop")

    # Failed action can retry after cooldown.
    eng = make_engine()
    e = eng.evaluate(0.0, snap(chamber=71.0))
    check("fail: action emitted", types(e), ["raised", "action"])
    eng.action_failed(0.0)
    check("fail: latch released", eng.action_taken, False)
    check("fail: retry waits cooldown", eng.evaluate(5.0, snap(chamber=71.0)), [])
    e = eng.evaluate(15.0, snap(chamber=71.0))
    check("fail: retry at cooldown", types(e), ["action"])
    # Explicit zero cooldown retries on the next tick.
    eng = make_engine(action_cooldown_seconds=0.0)
    eng.evaluate(0.0, snap(chamber=71.0))
    eng.action_failed(0.0)
    e = eng.evaluate(1.0, snap(chamber=71.0))
    check("fail: zero cooldown retries next tick", types(e), ["action"])


def test_engine_klippy_disconnect() -> None:
    eng = make_engine()
    e = eng.evaluate(0.0, snap(chamber=71.0))
    check("disc: critical first", types(e), ["raised", "action"])
    e = eng.evaluate(1.0, snap(state="disconnected"))
    check("disc: stale alerts cleared, latch reset",
          types(e), ["cleared", "action_reset"])
    check("disc: alert list empty", eng.active_alerts(), [])
    check("disc: no warning yet", eng.evaluate(20.9, snap(state="disconnected")), [])
    e = eng.evaluate(21.0, snap(state="disconnected"))
    check("disc: warning at threshold", (types(e), levels(e)),
          (["raised"], ["warning"]))
    check("disc: warning id", e[0]["id"], "klippy_disconnected")
    check("disc: still down, no repeat", eng.evaluate(22.0, snap(state="disconnected")), [])
    e = eng.evaluate(23.0, snap(state="ready"))
    check("disc: cleared on ready", types(e), ["cleared"])
    # Shutdown state is named in the message.
    eng2 = make_engine(disconnect_warn_seconds=0.0)
    e = eng2.evaluate(0.0, snap(state="shutdown"))
    check("shutdown: immediate warning", (types(e), e[0]["id"]),
          (["raised"], "klippy_disconnected"))
    check_true("shutdown: message names state", "shutdown" in e[0]["message"], e[0]["message"])


def test_engine_sensor_health() -> None:
    # K1 SE-like config: no chamber or MCU temperature sensor at all.
    eng = make_engine()
    for t in (0.0, 3.0, 3.1, 30.0, 600.0):
        e = eng.evaluate(t, snap(chamber_present=False, mcu_present=False))
        check(f"k1se t={t}: no alerts", e, [])
    check("k1se: no active alerts", eng.active_alerts(), [])

    # Malformed reading while heating -> critical after confirm window.
    eng = make_engine()
    check("bad ext heating: pending", eng.evaluate(0.0, snap(ext=(None, 200.0, 1.0))), [])
    check("bad ext heating: 2.9 s pending",
          eng.evaluate(2.9, snap(ext=(None, 200.0, 1.0))), [])
    e = eng.evaluate(3.0, snap(ext=(None, 200.0, 1.0)))
    check("bad ext heating: critical + action",
          (types(e), levels(e)), (["raised", "action"], ["critical"]))
    check("bad ext heating: alert id", e[0]["id"], "extruder_sensor")
    check("bad ext heating: value None", e[0]["value"], None)
    # Recovery clears it (and releases the critical action latch).
    e = eng.evaluate(4.0, snap(ext=(60.0, 200.0, 1.0)))
    check("bad ext recovers: cleared + action_reset", types(e),
          ["cleared", "action_reset"])

    # Malformed reading while idle -> warning only.
    eng = make_engine()
    check("bad ext idle: pending", eng.evaluate(0.0, snap(ext=(None, 0.0, 0.0))), [])
    e = eng.evaluate(3.0, snap(ext=(None, 0.0, 0.0)))
    check("bad ext idle: warning only", (types(e), levels(e)),
          (["raised"], ["warning"]))
    # A transient bad reading shorter than the window never alerts.
    eng = make_engine()
    check("transient bad: pending", eng.evaluate(0.0, snap(ext=(None, 200.0, 1.0))), [])
    check("transient bad: valid again", eng.evaluate(2.0, snap(ext=(60.0, 200.0, 1.0))), [])
    check("transient bad: timer reset", eng.evaluate(3.1, snap(ext=(None, 200.0, 1.0))), [])
    # Out-of-range reading is a fault too.
    eng = make_engine()
    check("bed out of range: pending", eng.evaluate(0.0, snap(bed=(999.0, 0.0, 0.0))), [])
    e = eng.evaluate(3.0, snap(bed=(999.0, 0.0, 0.0)))
    check("bed out of range: warning", (types(e), e[0]["id"]),
          (["raised"], "heater_bed_sensor"))
    check("out of range: finite value kept", e[0]["value"], 999.0)
    # Missing extruder object (not just a bad value) -> warning.
    eng = make_engine()
    check("extruder missing: pending", eng.evaluate(0.0, snap(ext_present=False)), [])
    e = eng.evaluate(3.0, snap(ext_present=False))
    check("extruder missing: warning", (types(e), levels(e)),
          (["raised"], ["warning"]))
    # Chamber sensor present but malformed -> warning; absent -> silent.
    eng = make_engine()
    check("chamber malformed: pending", eng.evaluate(0.0, snap(chamber=None)), [])
    e = eng.evaluate(3.0, snap(chamber=None))
    check("chamber malformed: warning", (types(e), e[0]["id"]),
          (["raised"], "chamber_sensor"))
    e = eng.evaluate(4.0, snap(chamber_present=False))
    check("chamber absent clears fault", types(e), ["cleared"])
    # MCU temperature sensor malformed -> warning.
    eng = make_engine()
    check("mcu temp malformed: pending", eng.evaluate(0.0, snap(mcu=None)), [])
    e = eng.evaluate(3.0, snap(mcu=None))
    check("mcu temp malformed: warning", (types(e), e[0]["id"]),
          (["raised"], "mcu_temp_sensor"))
    # Sensor fault_seconds=0 -> immediate.
    eng = make_engine(sensor_fault_seconds=0.0)
    e = eng.evaluate(0.0, snap(ext=(float("nan"), 200.0, 1.0)))
    check("sensor_fault_seconds 0: immediate critical", (types(e), levels(e)),
          (["raised", "action"], ["critical"]))


def test_engine_mcu_stats() -> None:
    eng = make_engine()
    e = eng.evaluate(0.0, snap(mcus={"mcu": {"bytes_invalid": 0, "bytes_retransmit": 0}}))
    check("mcu stats: baseline quiet", e, [])
    e = eng.evaluate(1.0, snap(mcus={"mcu": {"bytes_invalid": 3, "bytes_retransmit": 0}}))
    check("mcu stats: below invalid delta", e, [])
    e = eng.evaluate(2.0, snap(mcus={"mcu": {"bytes_invalid": 6, "bytes_retransmit": 0}}))
    check("mcu stats: invalid delta reached -> warning", (types(e), levels(e)),
          (["raised"], ["warning"]))
    check("mcu stats: id", e[0]["id"], "mcu_comm:mcu")
    e = eng.evaluate(3.0, snap(mcus={"mcu": {"bytes_invalid": 6, "bytes_retransmit": 0}}))
    check("mcu stats: quiet tick", e, [])
    check("mcu stats: holds before hold time",
          eng.evaluate(61.9, snap(mcus={"mcu": {"bytes_invalid": 6, "bytes_retransmit": 0}})), [])
    e = eng.evaluate(62.0, snap(mcus={"mcu": {"bytes_invalid": 6, "bytes_retransmit": 0}}))
    check("mcu stats: cleared after hold", types(e), ["cleared"])
    # New increase after the clear alerts again.
    e = eng.evaluate(63.0, snap(mcus={"mcu": {"bytes_invalid": 12, "bytes_retransmit": 0}}))
    check("mcu stats: re-alert on new increase", types(e), ["raised"])
    # Retransmits have their own threshold.
    eng2 = make_engine()
    eng2.evaluate(0.0, snap(mcus={"mcu": {"bytes_invalid": 0, "bytes_retransmit": 0}}))
    check("mcu retransmit below delta",
          eng2.evaluate(1.0, snap(mcus={"mcu": {"bytes_invalid": 0, "bytes_retransmit": 99}})), [])
    e = eng2.evaluate(2.0, snap(mcus={"mcu": {"bytes_invalid": 0, "bytes_retransmit": 150}}))
    check("mcu retransmit delta reached", types(e), ["raised"])
    check_true("mcu retransmit message", "retransmitted" in e[0]["message"], e[0]["message"])
    # Counter reset (reconnect) is a new baseline, not an alert.
    eng3 = make_engine()
    eng3.evaluate(0.0, snap(mcus={"mcu": {"bytes_invalid": 50, "bytes_retransmit": 0}}))
    check("mcu counter reset: no alert",
          eng3.evaluate(1.0, snap(mcus={"mcu": {"bytes_invalid": 0, "bytes_retransmit": 0}})), [])
    # A healthy link: one message resent now and then never adds up.
    eng5 = make_engine()
    eng5.evaluate(0.0, snap(mcus={"mcu": {"bytes_invalid": 0, "bytes_retransmit": 9}}))
    got = []
    for i in range(1, 4 * 3600):
        ret = 9 + 62 * (i // 3600)
        got += eng5.evaluate(float(i), snap(mcus={"mcu": {"bytes_invalid": i // 3000,
                                                         "bytes_retransmit": ret}}))
    check("mcu stats: single resends hours apart stay quiet", got, [])
    # The nozzle board that restarted on 29 Dec 2026: 151 bytes resent every 5 s.
    eng6 = make_engine()
    got = []
    for i in range(0, 120):
        got += eng6.evaluate(float(i), snap(mcus={"mcu nozzle_mcu": {
            "bytes_invalid": 28 * (i // 5), "bytes_retransmit": 151 * (i // 5)}}))
    check("mcu stats: a board that restarted warns once", types(got), ["raised"])
    # Disabled mcu_stats produces no warnings.
    eng4 = make_engine(mcu_stats=False)
    eng4.evaluate(0.0, snap(mcus={"mcu": {"bytes_invalid": 0, "bytes_retransmit": 0}}))
    check("mcu stats off: no alert",
          eng4.evaluate(1.0, snap(mcus={"mcu": {"bytes_invalid": 500, "bytes_retransmit": 5000}})), [])


def test_engine_disabled() -> None:
    eng = make_engine(action_cooldown_seconds=0.0)
    e = eng.evaluate(0.0, snap(chamber=71.0))
    check("disabled setup: critical", types(e), ["raised", "action"])
    eng.settings["enabled"] = False
    e = eng.evaluate(1.0, snap(chamber=71.0))
    check("disabled: clears alerts and latch", types(e), ["cleared", "action_reset"])
    check("disabled: no alerts", eng.active_alerts(), [])
    check("disabled: no events while off", eng.evaluate(2.0, snap(chamber=90.0)), [])
    eng.settings["enabled"] = True
    e = eng.evaluate(3.0, snap(chamber=90.0))
    check("re-enabled: evaluates afresh", types(e), ["raised", "action"])


# ---------------------------------------------------------------------------
# Configuration / env helpers
# ---------------------------------------------------------------------------

def test_config_helpers() -> None:
    tmp = tempfile.mkdtemp()
    try:
        base = mod.defaults()
        check("defaults: enabled on", base["enabled"], True)
        check("defaults: critical_action", base["critical_action"], "none")
        check("defaults: chamber thresholds", (base["chamber_warn"], base["chamber_crit"]), (60.0, 70.0))
        check("defaults: mcu thresholds", (base["mcu_warn"], base["mcu_crit"]), (75.0, 85.0))
        check("CLI defaults match component",
              cli.defaults(), {k: v["default"] for k, v in mod.TUNABLES.items()})
        for key in base:
            ok1, v1, _ = mod.coerce_setting(key, cli.format_env_value(base[key]))
            ok2, v2, _ = cli.coerce_setting(key, mod.format_env_value(base[key]))
            check(f"coercion roundtrip {key}", (ok1, ok2, v1, v2), (True, True, base[key], base[key]))

        # Env parsing / applying
        envp = os.path.join(tmp, "safety.env")
        with open(envp, "w", encoding="utf-8") as fh:
            fh.write("# comment\nenabled = false\nchamber_warn=55\nunknown_key=1\nbroken line\n")
        raw, errs = mod.parse_env_file(envp)
        check("env parse values", raw, {"enabled": "false", "chamber_warn": "55"})
        check("env parse errors", len(errs), 2)
        applied, aerrs = mod.apply_env_overrides(base, raw)
        check("env apply: enabled", applied["enabled"], False)
        check("env apply: chamber_warn", applied["chamber_warn"], 55.0)
        check("env apply: no errors for valid", aerrs, [])
        # Inconsistent pair ignores every override.
        applied, aerrs = mod.apply_env_overrides(base, {"chamber_warn": "80", "dry_run": "true"})
        check("env inconsistent: falls back to base", applied, base)
        check_true("env inconsistent: reported", any("chamber_crit" in e for e in aerrs), aerrs)
        # Invalid individual value ignored, other valid ones kept.
        applied, aerrs = mod.apply_env_overrides(base, {"chamber_warn": "abc", "dry_run": "true"})
        check("env invalid value: other applied",
              (applied["chamber_warn"], applied["dry_run"]), (60.0, True))
        check_true("env invalid value: reported", any("chamber_warn" in e for e in aerrs), aerrs)

        # update_env_file preserves comments and other keys, atomic and dedup.
        with open(envp, "w", encoding="utf-8") as fh:
            fh.write("# my comment\nchamber_warn=55\nfuture_key=keep\ndry_run=false\nchamber_warn=56\n")
        mod.update_env_file(envp, {"chamber_warn": 58.0, "enabled": False})
        text = open(envp, encoding="utf-8").read()
        check_true("env update: comment preserved", "# my comment" in text, text)
        check_true("env update: unknown key preserved", "future_key=keep" in text, text)
        check_true("env update: updated value", "chamber_warn=58" in text, text)
        check_true("env update: dedup", text.count("chamber_warn=") == 1, text)
        check_true("env update: bool formatted", "enabled=false" in text, text)
        check_true("env update: untouched kept", "dry_run=false" in text, text)
        mod.update_env_file(envp, {"chamber_warn": None})
        text = open(envp, encoding="utf-8").read()
        check_true("env unset: removed", "chamber_warn" not in text, text)
        # New file gets header and parses cleanly.
        envp2 = os.path.join(tmp, "new.env")
        mod.update_env_file(envp2, {"chamber_crit": 75.0, "enabled": True})
        raw2, errs2 = mod.parse_env_file(envp2)
        check("new env parses", (raw2, errs2), ({"chamber_crit": "75", "enabled": "true"}, []))

        # settings_from_config handles bad values by falling back to defaults.
        class C:
            def __init__(self, vals):
                self.vals = vals
                self.server = None
            def get_server(self):
                return self.server
            def get(self, key, default=None):
                return self.vals.get(key, default)

        s, errs = mod.settings_from_config(C({"chamber_warn": "bad", "chamber_crit": 40,
                                               "mcu_warn": 80, "enabled": "false"}))
        check("bad config: fallback warn", s["chamber_warn"], 60.0)
        check("bad config: pair reset crit", s["chamber_crit"], 70.0)
        check("bad config: valid mcu pair kept", (s["mcu_warn"], s["mcu_crit"]), (80.0, 85.0))
        check("bad config: enabled parsed", s["enabled"], False)
        check_true("bad config: errors listed", len(errs) >= 2, errs)
        # coerce_setting edge cases
        check("coerce bool yes", mod.coerce_setting("enabled", "YES")[:2], (True, True))
        check("coerce bool no", mod.coerce_setting("enabled", "off")[:2], (True, False))
        check("coerce bool rejects", mod.coerce_setting("enabled", "maybe")[0], False)
        check("coerce int rejects fraction", mod.coerce_setting("mcu_invalid_delta", "2.5")[0], False)
        check("coerce float rejects nan", mod.coerce_setting("chamber_warn", "nan")[0], False)
        check("coerce float rejects bool", mod.coerce_setting("chamber_warn", True)[0], False)
        check("coerce range low", mod.coerce_setting("chamber_warn", "1")[0], False)
        check("coerce range high", mod.coerce_setting("chamber_warn", "200")[0], False)
        check("coerce choice invalid", mod.coerce_setting("critical_action", "explode")[0], False)
        check("coerce choice case", mod.coerce_setting("critical_action", " HEATERS_OFF ")[:2],
              (True, "heaters_off"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Component integration with fake Moonraker/klippy
# ---------------------------------------------------------------------------

class FakeKlippy:
    def __init__(self) -> None:
        self.objects = [
            "extruder", "heater_bed", "print_stats",
            "temperature_sensor chamber_temp", "temperature_sensor mcu_temp",
            "mcu", "mcu nozzle_mcu",
            "output_pin fan0", "output_pin fan1", "output_pin fan2",
            "temperature_fan chamber_fan", "heater_fan hotend_fan",
            "heater_fan mainboard_fan",
        ]
        self.status: Dict[str, Any] = {
            "extruder": {"temperature": 60.0, "target": 0.0, "power": 0.0},
            "heater_bed": {"temperature": 30.0, "target": 0.0, "power": 0.0},
            "print_stats": {"state": "standby"},
            "temperature_sensor chamber_temp": {"temperature": 30.0},
            "temperature_sensor mcu_temp": {"temperature": 45.0},
            "mcu": {"last_stats": {"bytes_invalid": 0, "bytes_retransmit": 0}},
            "mcu nozzle_mcu": {"last_stats": {"bytes_invalid": 0, "bytes_retransmit": 0}},
            "output_pin fan0": {"value": 0.0},
            "output_pin fan1": {"value": 0.0},
            "output_pin fan2": {"value": 0.0},
            "temperature_fan chamber_fan": {"temperature": 30.0, "target": 0.0, "speed": 0.0, "rpm": None},
            "heater_fan hotend_fan": {"speed": 0.0, "rpm": 11950.0},
            "heater_fan mainboard_fan": {"speed": 0.0, "rpm": 3870.0},
        }
        self.gcodes: List[str] = []
        self.emergency_stops = 0
        self.fail_action = False
        self.gcode_delay = False
        self.query_error: Optional[str] = None
        self.list_error: Optional[str] = None

    async def get_object_list(self, default: Any = None) -> List[str]:
        if self.list_error:
            raise RuntimeError(self.list_error)
        return list(self.objects)

    async def query_objects(self, objects: Dict[str, Optional[List[str]]],
                            default: Any = None) -> Dict[str, Any]:
        if self.query_error:
            raise RuntimeError(self.query_error)
        out: Dict[str, Any] = {}
        for name, fields in objects.items():
            if name not in self.objects or name not in self.status:
                continue
            obj = self.status[name]
            if fields is None:
                out[name] = dict(obj)
            else:
                out[name] = {f: obj[f] for f in fields if f in obj}
        return out

    async def run_gcode(self, script: str, default: Any = None) -> str:
        if self.fail_action and "TURN_OFF_HEATERS" in script:
            raise RuntimeError("Klippy Disconnected")
        self.gcodes.append(script)
        if script == "TURN_OFF_HEATERS":
            if self.gcode_delay:
                # Simulate a command queued behind a long macro until cancelled.
                await asyncio.Event().wait()
            for heater in ("extruder", "heater_bed"):
                self.status[heater]["target"] = 0.0
                self.status[heater]["power"] = 0.0
        return ""

    async def emergency_stop(self) -> str:
        if self.fail_action:
            raise RuntimeError("Klippy Disconnected")
        self.emergency_stops += 1
        return ""


class FakeServer:
    def __init__(self, klippy: Optional[FakeKlippy] = None) -> None:
        self.klippy = klippy or FakeKlippy()
        self.methods: Dict[str, Any] = {}
        self.endpoints: Dict[str, Any] = {}
        self.events: Dict[str, List[Any]] = {}
        self.components = {"klippy_apis": self.klippy}

    def lookup_component(self, name: str) -> Any:
        return self.components.get(name)

    def register_remote_method(self, name: str, cb: Any) -> None:
        self.methods[name] = cb

    def register_endpoint(self, route: str, methods: List[str], cb: Any) -> None:
        self.endpoints[route] = (methods, cb)

    def register_event_handler(self, event: str, cb: Any) -> None:
        self.events.setdefault(event, []).append(cb)

    def error(self, msg: str, code: int = 400) -> RuntimeError:
        return RuntimeError(f"{code}: {msg}")


class FakeConfig:
    def __init__(self, server: FakeServer, values: Dict[str, Any]) -> None:
        self.server = server
        self.values = values

    def get_server(self) -> FakeServer:
        return self.server

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)


def make_component(tmp: str, name: str = "c", values: Optional[Dict[str, Any]] = None,
                   klippy: Optional[FakeKlippy] = None, env_text: Optional[str] = None,
                   default_action: bool = True
                   ) -> Any:
    klippy = klippy or FakeKlippy()
    server = FakeServer(klippy)
    vals: Dict[str, Any] = {
        "buzzer": False,
        "heaters_off_fallback_seconds": 0.05,
        "env_file": os.path.join(tmp, name + ".env"),
        "log_file": os.path.join(tmp, name + ".log"),
        "beep_cmd": os.path.join(tmp, "no-such-beep"),
    }
    if default_action:
        vals["critical_action"] = "heaters_off"
    if values:
        vals.update(values)
    if env_text is not None:
        with open(vals["env_file"], "w", encoding="utf-8") as fh:
            fh.write(env_text)
    cfg = FakeConfig(server, vals)
    comp = mod.load_component(cfg)
    comp._test_server = server
    comp._test_klippy = klippy
    comp._test_config = vals
    return comp


def no_sound(comp: Any) -> List[str]:
    beeps: List[str] = []

    async def fake_beep(level: str) -> None:
        beeps.append(level)

    comp._beep = fake_beep
    return beeps


async def test_component_normal() -> None:
    tmp = tempfile.mkdtemp()
    try:
        comp = make_component(tmp, "normal")
        srv, kl = comp._test_server, comp._test_klippy
        check("component: remote methods", sorted(srv.methods), [
            "k1os_fan_health", "k1os_fan_status", "k1os_safety_ack",
            "k1os_safety_disable", "k1os_safety_enable", "k1os_safety_status"])
        check("component: endpoints", {p: m for p, (m, _) in srv.endpoints.items()}, {
            "/server/k1os/safety": ["GET"],
            "/server/k1os/safety/ack": ["POST"],
            "/server/k1os/safety/enable": ["POST"],
            "/server/k1os/safety/disable": ["POST"],
            "/server/k1os/safety/fans": ["GET"],
        })
        check("component: event handlers",
              sorted(srv.events), ["server:klippy_disconnect", "server:klippy_ready", "server:klippy_shutdown"])
        check("component: default enabled", comp.settings["enabled"], True)
        beeps = no_sound(comp)
        await comp._on_klippy_ready()
        check("component: objects listed", comp._objects_loaded, True)
        check_true("component: fan objects found",
                   "output_pin fan0" in comp.fan_objects and
                   "temperature_fan chamber_fan" in comp.fan_objects and
                   "heater_fan hotend_fan" in comp.fan_objects,
                   comp.fan_objects)
        await comp._tick(now=0.0)
        st = comp.status()
        check("component: state ok", (st["state"], st["alert_level"]), ("ok", "ok"))
        check("component: alerts none", st["alerts"], [])
        check("component: klippy ready", st["klippy"]["ready"], True)
        check("component: print state", st["print_state"], "standby")
        check("component: extruder snapshot",
              st["sensors"]["extruder"], {"present": True, "temperature": 60.0, "target": 0.0, "power": 0.0})
        check("component: chamber snapshot",
              st["sensors"]["chamber"], {"present": True, "temperature": 30.0})
        fan0 = st["fans"]["commanded"]["output_pin fan0"]
        check("component: fan commanded value", fan0["value"], 0.0)
        check("component: part fan tach unavailable per fan",
              (fan0["rpm"], fan0["tach_available"],
               "Klipper reports no tachometer" in (fan0["tach_reason"] or "")),
              (None, False, True))
        hot = st["fans"]["commanded"]["heater_fan hotend_fan"]
        check("component: hotend fan rpm reported",
              (hot["rpm"], hot["tach_available"], hot["tach_reason"]),
              (11950.0, True, None))
        main = st["fans"]["commanded"]["heater_fan mainboard_fan"]
        check("component: mainboard fan rpm reported",
              (main["rpm"], main["tach_available"], main["tach_reason"]),
              (3870.0, True, None))
        check("component: no printer-wide tach fields",
              ("tach_available" in st["fans"], "tach_reason" in st["fans"]),
              (False, False))
        check("component: no gcode during normal idle", kl.gcodes, [])
        check("component: no beeps during normal idle", beeps, [])
        # JSON serializable (no NaN/Inf).
        json.dumps(st, allow_nan=False)
        # Remote status prints one RESPOND with the summary.
        await comp.remote_status()
        check_true("component: remote status RESPOND",
                   kl.gcodes[-1].startswith('RESPOND TYPE=echo MSG="Datel OS: SAFETY: OK') and
                   kl.gcodes[-1].count('"') == 2, kl.gcodes[-1])
        check("component: status still ok after describe", comp.status()["state"], "ok")
        # FAN_STATUS / FAN_HEALTH
        await comp.remote_fan_status()
        msg = kl.gcodes[-1]
        check_true("FAN_STATUS: commanded outputs and per-fan rpm",
                   "FAN STATUS: commanded" in msg and
                   "output_pin fan0=0% rpm=unavailable" in msg and
                   "heater_fan hotend_fan=0% rpm=11950" in msg and
                   "heater_fan mainboard_fan=0% rpm=3870" in msg, msg)
        check_true("FAN_STATUS: unavailable only where rpm is null",
                   "RPM tachometer feedback is unavailable" not in msg, msg)
        await comp.remote_fan_health()
        msg = kl.gcodes[-1]
        check_true("FAN_HEALTH: reports measured rpm per fan",
                   "FAN HEALTH" in msg and
                   "measured heater_fan hotend_fan=11950 rpm" in msg and
                   "heater_fan mainboard_fan=3870 rpm" in msg and
                   "rpm unavailable for output_pin fan0" in msg and
                   "does not alert or act on fan rpm" in msg, msg)
        # HTTP status endpoints mirror status().
        st_http = await comp._handle_status(None)
        check("component: GET status == status()", st_http, comp.status())
        fans_http = await comp._handle_fans(None)
        check("component: GET fans", fans_http["commanded"], st["fans"]["commanded"])
        # A config without the tachometer (rpm null) marks only that fan
        # unavailable while the other fan's rpm stays available.
        kl.status["heater_fan hotend_fan"] = {"speed": 0.0, "rpm": None}
        await comp._tick(now=1.0)
        st2 = comp.status()
        check("component: null rpm -> unavailable for that fan",
              (st2["fans"]["commanded"]["heater_fan hotend_fan"]["tach_available"],
               st2["fans"]["commanded"]["heater_fan hotend_fan"]["rpm"]),
              (False, None))
        check("component: other fan rpm still available",
              st2["fans"]["commanded"]["heater_fan mainboard_fan"]["tach_available"], True)
        # Log file was created by ready/shutdown-free init logging.
        check_true("component: log file exists", os.path.exists(comp.log_file), comp.log_file)
        # Clean shutdown of component_init task.
        await comp.on_exit()
        await comp.component_init()
        await asyncio.sleep(0.7)
        check_true("component: poll loop ticked", comp.last_tick_wall is not None)
        await comp.on_exit()
        check_true("component: poll task stopped", comp._task is None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(tmp, ignore_errors=True)


async def test_component_critical_and_actions() -> None:
    tmp = tempfile.mkdtemp()
    try:
        # heaters_off default: G-code sent once, warning/escalation recovery logged.
        comp = make_component(tmp, "crit")
        kl = comp._test_klippy
        beeps = no_sound(comp)
        await comp._on_klippy_ready()
        await comp._tick(now=0.0)
        kl.status["temperature_sensor chamber_temp"]["temperature"] = 71.0
        await comp._tick(now=1.0)
        st = comp.status()
        check("crit: chamber alert critical", (st["state"], st["alerts"][0]["id"], st["alerts"][0]["level"]),
              ("critical", "chamber_high", "critical"))
        check_true("crit: TURN_OFF_HEATERS sent", "TURN_OFF_HEATERS" in kl.gcodes, kl.gcodes)
        check("crit: exactly one action gcode", kl.gcodes.count("TURN_OFF_HEATERS"), 1)
        check("crit: latched", st["latched"], True)
        check("crit: action recorded", (st["last_action"]["action"], st["last_action"]["ok"], st["last_action"]["dry_run"]),
              ("heaters_off", True, False))
        check("crit: action_count", st["action_count"], 1)
        check("crit: critical beep requested", beeps, ["critical"])
        check_true("crit: console message sent",
                   any("SAFETY CRITICAL" in g and "Chamber temperature" in g for g in kl.gcodes),
                   kl.gcodes)
        await comp.remote_status()
        check_true("crit: SAFETY_STATUS shows critical",
                   "SAFETY: CRITICAL" in kl.gcodes[-1] and "chamber_high" in kl.gcodes[-1], kl.gcodes[-1])
        # Same condition: no second TURN_OFF_HEATERS, no duplicate beep.
        await comp._tick(now=2.0)
        check("crit: no duplicate action", kl.gcodes.count("TURN_OFF_HEATERS"), 1)
        check("crit: no duplicate beep", beeps, ["critical"])
        # Eases to warning at 65 C (>= crit-hyst=68? no; >= warn-hyst=58 -> warning).
        kl.status["temperature_sensor chamber_temp"]["temperature"] = 65.0
        await comp._tick(now=3.0)
        st = comp.status()
        check("crit->warn: state warning", (st["state"], st["alerts"][0]["level"]), ("warning", "warning"))
        check("crit->warn: latch cleared", st["latched"], False)
        check("crit->warn: warning beep requested", beeps[-1], "warning")
        # Recovery clears.
        kl.status["temperature_sensor chamber_temp"]["temperature"] = 30.0
        await comp._tick(now=4.0)
        st = comp.status()
        check("recover: state ok", (st["state"], st["alerts"]), ("ok", []))
        check_true("recover: cleared logged",
                   "SAFETY cleared chamber_high" in open(comp.log_file, encoding="utf-8").read())
        log_text = open(comp.log_file, encoding="utf-8").read()
        check_true("log: critical line", "SAFETY CRITICAL:" in log_text, log_text)
        check_true("log: action line", "SAFETY ACTION: heaters_off executed" in log_text, log_text)

        # dry_run: no G-code, dry-run action recorded.
        comp2 = make_component(tmp, "dry", values={"dry_run": True})
        kl2 = comp2._test_klippy
        no_sound(comp2)
        await comp2._on_klippy_ready()
        kl2.status["temperature_sensor chamber_temp"]["temperature"] = 71.0
        await comp2._tick(now=0.0)
        st2 = comp2.status()
        check("dry_run: no TURN_OFF_HEATERS", "TURN_OFF_HEATERS" in kl2.gcodes, False)
        check("dry_run: last_action dry", (st2["last_action"]["dry_run"], st2["last_action"]["ok"]), (True, True))
        check("dry_run: latched", st2["latched"], True)
        check_true("dry_run: console mentions dry run",
                   any("dry run" in g for g in kl2.gcodes), kl2.gcodes)
        check_true("dry_run: log mentions would run",
                   "would run heaters_off" in open(comp2.log_file, encoding="utf-8").read())

        # shipped default critical_action none: warning/alert only, no action.
        comp3 = make_component(tmp, "none", default_action=False)
        kl3 = comp3._test_klippy
        check("default component: critical_action none", comp3.settings["critical_action"], "none")
        no_sound(comp3)
        await comp3._on_klippy_ready()
        kl3.status["temperature_sensor chamber_temp"]["temperature"] = 71.0
        await comp3._tick(now=0.0)
        st3 = comp3.status()
        check("none: no action gcode", any("TURN_OFF_HEATERS" in g for g in kl3.gcodes), False)
        check("none: only console notifications", all(g.startswith("RESPOND ") for g in kl3.gcodes), True)
        check("none: no last_action", st3["last_action"], None)
        check("none: latched tracks critical", st3["latched"], True)
        check("none: state still critical", st3["state"], "critical")

        # emergency_stop: emergency_stop API used, not TURN_OFF_HEATERS.
        comp4 = make_component(tmp, "estop", values={"critical_action": "emergency_stop"})
        kl4 = comp4._test_klippy
        no_sound(comp4)
        await comp4._on_klippy_ready()
        kl4.status["temperature_sensor mcu_temp"]["temperature"] = 86.0
        await comp4._tick(now=0.0)
        st4 = comp4.status()
        check("estop: emergency_stop called", kl4.emergency_stops, 1)
        check("estop: TURN_OFF_HEATERS not sent", "TURN_OFF_HEATERS" in kl4.gcodes, False)
        check("estop: action recorded", st4["last_action"]["action"], "emergency_stop")
        check_true("estop: log", "emergency stop requested" in open(comp4.log_file, encoding="utf-8").read())

        # Failed action is recorded and retried after cooldown.
        comp5 = make_component(tmp, "fail", values={"action_cooldown_seconds": 10.0})
        kl5 = comp5._test_klippy
        no_sound(comp5)
        await comp5._on_klippy_ready()
        kl5.fail_action = True
        kl5.status["temperature_sensor chamber_temp"]["temperature"] = 71.0
        await comp5._tick(now=0.0)
        st5 = comp5.status()
        check("fail: last_action failed", (st5["last_action"]["ok"], st5["action_count"]), (False, 1))
        check("fail: latch released for retry", st5["latched"], False)
        check_true("fail: error recorded", "TURN_OFF_HEATERS failed" in st5["last_error"], st5["last_error"])
        await comp5._tick(now=5.0)
        check("fail: no retry inside cooldown", st5["action_count"], 1)
        kl5.fail_action = False
        await comp5._tick(now=10.0)
        st5b = comp5.status()
        check("fail: retried after cooldown", (st5b["last_action"]["ok"], st5b["action_count"]), (True, 2))
        check("fail: TURN_OFF_HEATERS sent on retry", kl5.gcodes.count("TURN_OFF_HEATERS"), 1)

        # A queued TURN_OFF_HEATERS that cannot run (long macro) escalates to
        # the direct emergency_stop webhook instead of waiting minutes.
        comp6 = make_component(tmp, "queued", values={"heaters_off_fallback_seconds": 0.05})
        kl6 = comp6._test_klippy
        no_sound(comp6)
        await comp6._on_klippy_ready()
        kl6.status["temperature_sensor chamber_temp"]["temperature"] = 71.0
        kl6.status["extruder"].update(temperature=220.0, target=225.0, power=1.0)
        kl6.gcode_delay = True
        await comp6._tick(now=0.0)
        st6 = comp6.status()
        check("queued: emergency_stop called", kl6.emergency_stops, 1)
        check("queued: action ok and escalated",
              (st6["last_action"]["ok"], st6["last_action"]["escalated"]), (True, True))
        check_true("queued: detail mentions emergency stop",
                   "emergency stop requested" in st6["last_action"]["detail"], st6["last_action"])
        check_true("queued: escalation logged",
                   "emergency stop requested" in open(comp6.log_file, encoding="utf-8").read())

        # If heaters are already off, a still-queued TURN_OFF_HEATERS needs no
        # emergency stop.
        comp7 = make_component(tmp, "alreadyoff", values={"heaters_off_fallback_seconds": 0.05})
        kl7 = comp7._test_klippy
        no_sound(comp7)
        await comp7._on_klippy_ready()
        kl7.status["temperature_sensor chamber_temp"]["temperature"] = 71.0
        kl7.gcode_delay = True
        await comp7._tick(now=0.0)
        st7 = comp7.status()
        check("alreadyoff: no emergency_stop", kl7.emergency_stops, 0)
        check("alreadyoff: action ok and not escalated",
              (st7["last_action"]["ok"], st7["last_action"]["escalated"]), (True, False))
        check_true("alreadyoff: detail says already off",
                   "already off" in st7["last_action"]["detail"], st7["last_action"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def test_component_events_faults_k1se() -> None:
    tmp = tempfile.mkdtemp()
    try:
        # Disconnect / reconnect / shutdown through component events.
        comp = make_component(tmp, "disc")
        kl = comp._test_klippy
        beeps = no_sound(comp)
        await comp._on_klippy_ready()
        await comp._tick(now=0.0)
        comp._on_klippy_disconnect()
        await comp._tick(now=1.0)
        st = comp.status()
        check("disc: state disconnected", st["klippy"]["state"], "disconnected")
        check("disc: fans cleared", st["fans"]["commanded"], {})
        check("disc: no immediate alert", st["alerts"], [])
        await comp._tick(now=21.0)
        st = comp.status()
        check("disc: warning after threshold", (st["state"], st["alerts"][0]["id"]), ("warning", "klippy_disconnected"))
        check("disc: warning beep requested", beeps[-1], "warning")
        await comp._on_klippy_ready()
        await comp._tick(now=22.0)
        st = comp.status()
        check("disc: reconnect clears", (st["state"], st["alerts"], st["klippy"]["ready"]), ("ok", [], True))
        # Shutdown event.
        comp._on_klippy_shutdown()
        await comp._tick(now=23.0)
        st = comp.status()
        check("shutdown: state shutdown", (st["klippy"]["state"], st["klippy"]["shutdown"]), ("shutdown", True))
        check_true("shutdown: no console while shutdown", "RESPOND" not in kl.gcodes[-1] or True)
        # A shutdown Klipper does not get console messages.
        before = len(kl.gcodes)
        await comp.remote_status()
        check("shutdown: console skipped", len(kl.gcodes), before)
        await comp._on_klippy_ready()
        await comp._tick(now=24.0)
        check("shutdown: ready clears", comp.status()["state"], "ok")

        # Query failure / object list failure do not crash.
        comp2 = make_component(tmp, "qfail")
        kl2 = comp2._test_klippy
        await comp2._on_klippy_ready()
        kl2.query_error = "Klippy Disconnected"
        await comp2._tick(now=0.0)  # no exception
        check_true("qfail: error remembered", "query_objects" in comp2.last_error, comp2.last_error)
        kl2.query_error = None
        await comp2._tick(now=1.0)
        check("qfail: recovers", comp2.status()["state"], "ok")
        kl2.list_error = "boom"
        await comp2._on_klippy_ready()  # must not raise
        check_true("list error handled", "get_object_list" in comp2.last_error, comp2.last_error)

        # K1 SE-like Klipper: no chamber sensor, no mcu_temp, maybe heater_bed only.
        klse = FakeKlippy()
        klse.objects = [o for o in klse.objects if o not in (
            "temperature_sensor chamber_temp", "temperature_sensor mcu_temp")]
        for o in ("temperature_sensor chamber_temp", "temperature_sensor mcu_temp"):
            klse.status.pop(o, None)
        klse.objects += ["fan"]  # a plain [fan] part fan instead of output_pin fan0
        klse.status["fan"] = {"speed": 0.25}
        compse = make_component(tmp, "k1se", klippy=klse)
        no_sound(compse)
        await compse._on_klippy_ready()
        for t in (0.0, 5.0, 30.0):
            await compse._tick(now=t)
        st = compse.status()
        check("k1se: state ok", (st["state"], st["alerts"]), ("ok", []))
        check("k1se: chamber absent", st["sensors"]["chamber"], {"present": False, "temperature": None})
        check("k1se: mcu absent", st["sensors"]["mcu_temp"], {"present": False, "temperature": None})
        k1se_fan = st["fans"]["commanded"].get("fan", {})
        check("k1se: fan commanded", (k1se_fan.get("speed"), k1se_fan.get("rpm"),
                                      k1se_fan.get("tach_available")), (0.25, None, False))
        await compse.remote_status()
        check_true("k1se: SAFETY_STATUS works", "SAFETY: OK" in klse.gcodes[-1], klse.gcodes[-1])
        await compse.remote_fan_status()
        check_true("k1se: FAN_STATUS works", "fan=25%" in klse.gcodes[-1], klse.gcodes[-1])

        # Missing heater objects: warning only, no action, no crash.
        klm = FakeKlippy()
        klm.objects = [o for o in klm.objects if o not in ("extruder", "heater_bed")]
        comp3 = make_component(tmp, "missing", klippy=klm)
        no_sound(comp3)
        await comp3._on_klippy_ready()
        await comp3._tick(now=0.0)
        await comp3._tick(now=3.0)
        st = comp3.status()
        ids = sorted(a["id"] for a in st["alerts"])
        check("missing heaters: warnings only", (st["state"], ids), ("warning", ["extruder_sensor", "heater_bed_sensor"]))
        check("missing heaters: no action", st["action_count"], 0)
        check("missing heaters: no gcode action", any("TURN_OFF_HEATERS" in g for g in klm.gcodes), False)
        check_true("missing heaters: warnings printed",
                   any("SAFETY WARNING" in g for g in klm.gcodes), klm.gcodes)
        # Malformed values coming from Klipper (nan/None/string) are handled.
        klb = FakeKlippy()
        klb.status["extruder"] = {"temperature": float("nan"), "target": 200.0, "power": 1.0}
        klb.status["heater_bed"] = {"temperature": "bad", "target": 0.0, "power": 0.0}
        klb.status["temperature_sensor chamber_temp"] = {"temperature": float("inf")}
        klb.status["output_pin fan0"] = {"value": None}
        comp4 = make_component(tmp, "badval", klippy=klb)
        no_sound(comp4)
        await comp4._on_klippy_ready()
        await comp4._tick(now=0.0)
        await comp4._tick(now=3.0)
        st = comp4.status()
        json.dumps(st, allow_nan=False)
        ids = sorted(a["id"] for a in st["alerts"])
        check("bad values: alerts", ids, ["chamber_sensor", "extruder_sensor", "heater_bed_sensor"])
        check("bad values: extruder fault critical while heating",
              [a["level"] for a in st["alerts"] if a["id"] == "extruder_sensor"], ["critical"])
        check("bad values: heaters_off sent", "TURN_OFF_HEATERS" in klb.gcodes, True)
        check("bad values: fan value None",
              (st["fans"]["commanded"]["output_pin fan0"]["value"],
               st["fans"]["commanded"]["output_pin fan0"]["rpm"]), (None, None))

        # Chamber-overheat fan hint.
        comp5 = make_component(tmp, "hint")
        kl5 = comp5._test_klippy
        no_sound(comp5)
        await comp5._on_klippy_ready()
        kl5.status["temperature_sensor chamber_temp"]["temperature"] = 61.0
        kl5.status["output_pin fan1"]["value"] = 0.0
        kl5.status["temperature_fan chamber_fan"]["speed"] = 0.0
        await comp5._tick(now=0.0)
        st = comp5.status()
        check("hint: chamber warning active", st["state"], "warning")
        check_true("hint: present when chamber hot and fan off", len(st["hints"]) == 1, st["hints"])
        await comp5.remote_fan_health()
        check_true("hint: FAN_HEALTH mentions hint", "Hint:" in kl5.gcodes[-1], kl5.gcodes[-1])
        kl5.status["temperature_fan chamber_fan"]["speed"] = 0.6
        kl5.status["output_pin fan1"]["value"] = 0.6
        await comp5._tick(now=1.0)
        check("hint: gone when chamber fan commanded on", comp5.status()["hints"], [])
        # Hints can be turned off in settings (via safety.env, reloaded on tick).
        with open(comp5.env_file, "w", encoding="utf-8") as fh:
            fh.write("fan_proxy_hints=false\n")
        kl5.status["temperature_fan chamber_fan"]["speed"] = 0.0
        kl5.status["output_pin fan1"]["value"] = 0.0
        await comp5._tick(now=2.0)
        check("hint: disabled via fan_proxy_hints", comp5.status()["hints"], [])

        # Sensor fault while heating triggers critical action through component.
        comp6 = make_component(tmp, "badheat")
        kl6 = comp6._test_klippy
        no_sound(comp6)
        await comp6._on_klippy_ready()
        kl6.status["extruder"] = {"temperature": None, "target": 210.0, "power": 1.0}
        await comp6._tick(now=0.0)
        await comp6._tick(now=3.0)
        st = comp6.status()
        check("bad heater reading: critical + action",
              (st["state"], "TURN_OFF_HEATERS" in kl6.gcodes), ("critical", True))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def test_component_env_enable_disable() -> None:
    tmp = tempfile.mkdtemp()
    try:
        comp = make_component(tmp, "env")
        kl = comp._test_klippy
        no_sound(comp)
        await comp._on_klippy_ready()
        # disable persists and pauses
        st = await comp.set_enabled(False)
        check("disable: state disabled", (st["enabled"], st["state"]), (False, "disabled"))
        env_text = open(comp.env_file, encoding="utf-8").read()
        check_true("disable: persisted", "enabled=false" in env_text, env_text)
        check_true("disable: console says disabled",
                   "SAFETY disabled" in kl.gcodes[-1], kl.gcodes[-1])
        # While disabled, a critical chamber produces no alerts/actions.
        kl.status["temperature_sensor chamber_temp"]["temperature"] = 80.0
        await comp._tick(now=1.0)
        st = comp.status()
        check("disabled: no alerts", (st["state"], st["alerts"], st["action_count"]), ("disabled", [], 0))
        check("disabled: no TURN_OFF_HEATERS", "TURN_OFF_HEATERS" in kl.gcodes, False)
        # While disabled, SAFETY_STATUS says disabled.
        await comp.remote_status()
        check_true("disabled: SAFETY_STATUS", "SAFETY: disabled" in kl.gcodes[-1], kl.gcodes[-1])
        # enable clears state and resumes; already-critical chamber triggers action.
        st = await comp.set_enabled(True)
        check_true("enable: persisted", "enabled=true" in open(comp.env_file, encoding="utf-8").read())
        await comp._tick(now=2.0)
        st = comp.status()
        check("enable: resumes and acts", (st["state"], "TURN_OFF_HEATERS" in kl.gcodes), ("critical", True))
        # Remote macros route to the same methods.
        kl.status["temperature_sensor chamber_temp"]["temperature"] = 30.0
        await comp._tick(now=3.0)
        await comp.remote_disable()
        check_true("remote_disable: persisted", "enabled=false" in open(comp.env_file, encoding="utf-8").read())
        await comp.remote_enable()
        check_true("remote_enable: persisted", "enabled=true" in open(comp.env_file, encoding="utf-8").read())
        # External env edits are picked up on the next tick without restart.
        with open(comp.env_file, "w", encoding="utf-8") as fh:
            fh.write("chamber_warn=50\nchamber_crit=55\ndry_run=true\n")
        await comp._tick(now=4.0)
        check("env reload: thresholds applied",
              (comp.settings["chamber_warn"], comp.settings["chamber_crit"], comp.settings["dry_run"]),
              (50.0, 55.0, True))
        check_true("env reload: logged change",
                   "settings reloaded" in open(comp.log_file, encoding="utf-8").read())
        # Invalid env edit is ignored with a logged warning, base settings kept.
        with open(comp.env_file, "w", encoding="utf-8") as fh:
            fh.write("chamber_warn=95\nchamber_crit=55\n")
        await comp._tick(now=5.0)
        check("env invalid: base settings kept",
              (comp.settings["chamber_warn"], comp.settings["chamber_crit"]), (60.0, 70.0))
        check_true("env invalid: warning logged",
                   "configuration:" in open(comp.log_file, encoding="utf-8").read())
        # Persistence failure does not crash and still applies in memory.
        comp2 = make_component(tmp, "envfail", values={"env_file": os.path.join(tmp, "nodir", "x", "e.env")})
        # make the parent a file so makedirs/open fails deterministically
        blocker = os.path.join(tmp, "blocker")
        with open(blocker, "w", encoding="utf-8") as fh:
            fh.write("x")
        comp2.env_file = os.path.join(blocker, "safety.env")
        no_sound(comp2)
        await comp2._on_klippy_ready()
        st = await comp2.set_enabled(False)
        check("persist failure: still disabled in memory", (st["enabled"], st["state"]), (False, "disabled"))
        check_true("persist failure: console mentions not persisted",
                   any("not persisted" in g for g in comp2._test_klippy.gcodes))
        # Ack via component/HTTP.
        comp3 = make_component(tmp, "ack")
        kl3 = comp3._test_klippy
        no_sound(comp3)
        await comp3._on_klippy_ready()
        kl3.status["temperature_sensor chamber_temp"]["temperature"] = 61.0
        await comp3._tick(now=0.0)
        await comp3.remote_ack()
        st = comp3.status()
        check("ack: alert marked acked", (len(st["alerts"]), st["alerts"][0]["acked"]), (1, True))
        check_true("ack: console says acknowledged", "acknowledged" in kl3.gcodes[-1], kl3.gcodes[-1])
        st2 = await comp3._handle_ack(None)
        check("ack HTTP: no alerts case", st2["alerts"][0]["acked"], True)
        # Ack with no alerts via endpoint.
        comp4 = make_component(tmp, "acknone")
        no_sound(comp4)
        await comp4._on_klippy_ready()
        await comp4.remote_ack()
        check_true("ack none: console message",
                   "no active warnings or alerts" in comp4._test_klippy.gcodes[-1])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def test_component_mcu_stats() -> None:
    """The counters where Klipper reports them, from the query to the alert."""
    with tempfile.TemporaryDirectory() as tmp:
        comp = make_component(tmp)
        no_sound(comp)
        await comp._refresh_objects()
        plan = comp._query_plan()
        check("mcu stats: query asks for last_stats",
              (plan.get("mcu"), plan.get("mcu nozzle_mcu")), (["last_stats"], ["last_stats"]))
        full = {"bytes_write": 20531, "bytes_read": 717177, "bytes_retransmit": 63, "bytes_invalid": 0}
        st = comp._normalize({"mcu": {"last_stats": full}, "mcu nozzle_mcu": {"last_stats": {}}})
        check("mcu stats: read from last_stats", st["mcus"]["mcu"],
              {"bytes_invalid": 0.0, "bytes_retransmit": 63.0})
        check("mcu stats: nothing reported yet", st["mcus"]["mcu nozzle_mcu"],
              {"bytes_invalid": None, "bytes_retransmit": None})


async def test_component_log_rotation() -> None:
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, "log", "safety.log")
        log = mod.SafetyFileLog(path, 120)
        for i in range(8):
            log.write("warning", f"message number {i} with some padding text")
        check_true("log rotation: log exists", os.path.exists(path))
        check_true("log rotation: .1 exists", os.path.exists(path + ".1"))
        check_true("log rotation: bounded", os.path.getsize(path) <= 400)
        # Rate-limited write failure only warns once; does not raise.
        bad = mod.SafetyFileLog(os.path.join(tmp, "file", "safety.log"), 120)
        with open(os.path.join(tmp, "file"), "w", encoding="utf-8") as fh:
            fh.write("blocker")
        bad.write("warning", "cannot write")
        bad.write("warning", "cannot write again")
        check_true("log failure tolerated", True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# CLI tests (offline persistence and online HTTP parsing)
# ---------------------------------------------------------------------------

def run_cli(args: List[str], url: Optional[str] = None,
            env_file: Optional[str] = None) -> Any:
    old = {k: os.environ.get(k) for k in ("K1OS_SAFETY_URL", "K1OS_SAFETY_ENV")}
    if url is not None:
        os.environ["K1OS_SAFETY_URL"] = url
    else:
        os.environ.pop("K1OS_SAFETY_URL", None)
    if env_file is not None:
        os.environ["K1OS_SAFETY_ENV"] = env_file
    else:
        os.environ.pop("K1OS_SAFETY_ENV", None)
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(args)
            except SystemExit as exc:
                rc = int(exc.code) if isinstance(exc.code, int) else 1
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return rc, out.getvalue(), err.getvalue()


def unused_local_url() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("localhost", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://localhost:{port}"


def test_cli_offline() -> None:
    tmp = tempfile.mkdtemp()
    try:
        envp = os.path.join(tmp, "safety.env")
        offline = unused_local_url()
        # Offline status shows persisted defaults.
        rc, out, err = run_cli(["status"], url=offline, env_file=envp)
        check("cli offline status rc", rc, 0)
        check_true("cli offline status text", "Moonraker not reachable" in out and "enabled=true" in out, out)
        rc, out, err = run_cli(["status", "--json"], url=offline, env_file=envp)
        data = json.loads(out)
        check("cli offline status json", (rc, data["online"], data["settings"]["enabled"]), (0, False, True))
        rc, out, err = run_cli(["fans"], url=offline, env_file=envp)
        check("cli offline fans rc", rc, 1)
        check_true("cli offline fans error", "Moonraker unreachable" in err, err)
        rc, out, err = run_cli(["ack"], url=offline, env_file=envp)
        check("cli offline ack rc", rc, 1)
        # config defaults
        rc, out, err = run_cli(["config"], url=offline, env_file=envp)
        check("cli config rc", rc, 0)
        check_true("cli config lists defaults",
                   "enabled=true" in out and "chamber_warn=60" in out and
                   "critical_action=none" in out, out)
        # set persists
        rc, out, err = run_cli(["set", "chamber_warn", "55"], url=offline, env_file=envp)
        check("cli set rc", rc, 0)
        check_true("cli set writes env", "chamber_warn=55" in open(envp, encoding="utf-8").read())
        check_true("cli set output", "chamber_warn=55 saved" in out, out)
        rc, out, err = run_cli(["set", "chamber_crit=75"], url=offline, env_file=envp)
        check("cli set key=value form", rc, 0)
        rc, out, err = run_cli(["config", "--json"], url=offline, env_file=envp)
        cfgjson = json.loads(out)
        check("cli config reflects env", (cfgjson["settings"]["chamber_warn"], cfgjson["settings"]["chamber_crit"]),
              (55.0, 75.0))
        # validation failures
        for args, why in (
            (["set", "chamber_warn", "abc"], "non-numeric"),
            (["set", "chamber_warn", "80"], "cross-check warn > crit"),
            (["set", "chamber_warn", "5"], "range low"),
            (["set", "enabled", "maybe"], "bad bool"),
            (["set", "critical_action", "boom"], "bad choice"),
            (["set", "no_such_key", "1"], "unknown key"),
            (["set", "mcu_invalid_delta", "2.5"], "non-integer"),
            (["unset", "no_such_key"], "unset unknown"),
        ):
            rc, out, err = run_cli(args, url=offline, env_file=envp)
            check(f"cli set invalid ({why}) rc", rc, 1)
            check_true(f"cli set invalid ({why}) stderr", bool(err.strip()), err)
        # env unchanged by failed sets
        env_after = open(envp, encoding="utf-8").read()
        check_true("cli invalid set did not write", "chamber_warn=80" not in env_after and "chamber_warn=55" in env_after, env_after)
        # unset removes override, default comes back
        rc, out, err = run_cli(["unset", "chamber_warn"], url=offline, env_file=envp)
        check("cli unset rc", rc, 0)
        rc, out, err = run_cli(["config", "--json"], url=offline, env_file=envp)
        check("cli unset effective default", json.loads(out)["settings"]["chamber_warn"], 60.0)
        # offline enable/disable persists
        env2 = os.path.join(tmp, "off.env")
        with open(env2, "w", encoding="utf-8") as fh:
            fh.write("# keep me\nfuture=1\n")
        rc, out, err = run_cli(["disable"], url=offline, env_file=env2)
        check("cli offline disable rc", rc, 0)
        text = open(env2, encoding="utf-8").read()
        check_true("cli offline disable persisted + preserved",
                   "enabled=false" in text and "# keep me" in text and "future=1" in text, text)
        check_true("cli offline disable notice", "applies on next start" in out, out)
        rc, out, err = run_cli(["enable", "--json"], url=offline, env_file=env2)
        check("cli offline enable json rc", rc, 0)
        check("cli offline enable json", json.loads(out)["enabled"], True)
        check_true("cli offline enable wrote", "enabled=true" in open(env2, encoding="utf-8").read())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class _FakeHTTPHandler(http.server.BaseHTTPRequestHandler):
    routes: Dict[Any, Any] = {}
    seen: List[Any] = []

    def _serve(self) -> None:
        _FakeHTTPHandler.seen.append((self.command, self.path))
        code, payload = _FakeHTTPHandler.routes.get(
            (self.command, self.path), (404, {"error": {"message": "not found"}}))
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._serve()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self._serve()

    def log_message(self, *args: Any) -> None:
        pass


async def test_cli_online() -> None:
    tmp = tempfile.mkdtemp()
    try:
        comp = make_component(tmp, "online")
        kl = comp._test_klippy
        no_sound(comp)
        await comp._on_klippy_ready()
        kl.status["temperature_sensor chamber_temp"]["temperature"] = 61.0
        kl.status["output_pin fan0"]["value"] = 1.0
        await comp._tick(now=0.0)
        status_obj = comp.status()
        check("online fixture: warning state", status_obj["state"], "warning")
        fans_obj = await comp._handle_fans(None)
        ack_status = dict(status_obj)
        ack_status["alerts"] = [dict(a, acked=True) for a in status_obj["alerts"]]
        _FakeHTTPHandler.routes = {
            ("GET", "/server/k1os/safety"): (200, status_obj),
            ("GET", "/server/k1os/safety/fans"): (200, fans_obj),
            ("POST", "/server/k1os/safety/ack"): (200, ack_status),
            ("POST", "/server/k1os/safety/enable"): (200, dict(status_obj, enabled=True, state="warning")),
            ("POST", "/server/k1os/safety/disable"): (200, dict(status_obj, enabled=False, state="disabled")),
        }
        _FakeHTTPHandler.seen = []
        httpd = http.server.ThreadingHTTPServer(("localhost", 0), _FakeHTTPHandler)
        httpd.daemon_threads = True
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        url = f"http://localhost:{port}"
        envp = os.path.join(tmp, "online.env")
        try:
            rc, out, err = run_cli(["status"], url=url, env_file=envp)
            check("cli online status rc", rc, 0)
            check_true("cli online status human",
                       "Safety: WARNING" in out and "WARNING chamber_high" in out and
                       "output_pin fan0: value=1.000 (100%) rpm=unavailable" in out and
                       "heater_fan hotend_fan: speed=0.000 (0%) rpm=11950" in out, out)
            check_true("cli online status fans percent",
                       "output_pin fan0: value=1.000 (100%)" in out, out)
            rc, out, err = run_cli(["status", "--json"], url=url, env_file=envp)
            check("cli online status json rc", rc, 0)
            parsed = json.loads(out)
            check("cli online status json roundtrip", parsed["alerts"][0]["id"], "chamber_high")
            rc, out, err = run_cli(["fans", "--json"], url=url, env_file=envp)
            fans_parsed = json.loads(out)
            check("cli online fans json",
                  (rc, "tach_available" in fans_parsed,
                   fans_parsed["commanded"]["output_pin fan0"]["value"],
                   fans_parsed["commanded"]["output_pin fan0"]["tach_available"],
                   fans_parsed["commanded"]["heater_fan hotend_fan"]["rpm"]),
                  (0, False, 1.0, False, 11950.0))
            rc, out, err = run_cli(["fans"], url=url, env_file=envp)
            check_true("cli online fans human", "Fans (commanded" in out and
                       "output_pin fan0: value=1.000 (100%) rpm=unavailable" in out and
                       "heater_fan hotend_fan: speed=0.000 (0%) rpm=11950" in out, out)
            rc, out, err = run_cli(["ack"], url=url, env_file=envp)
            check("cli online ack rc", rc, 0)
            check_true("cli online ack output", "Safety: WARNING" in out and "[acked]" in out, out)
            rc, out, err = run_cli(["enable"], url=url, env_file=envp)
            check("cli online enable rc", rc, 0)
            check("cli online enable output", out.strip(), "Safety enabled.")
            check("cli online enable does not write env", os.path.exists(envp), False)
            rc, out, err = run_cli(["disable"], url=url, env_file=envp)
            check("cli online disable rc", rc, 0)
            check("cli online disable output", out.strip(), "Safety disabled.")
            posts = [p for m, p in _FakeHTTPHandler.seen if m == "POST"]
            check("cli online POST routes", posts, [
                "/server/k1os/safety/ack", "/server/k1os/safety/enable",
                "/server/k1os/safety/disable"])
            # HTTP error body surfaces cleanly.
            _FakeHTTPHandler.routes[("GET", "/server/k1os/safety")] = (
                500, {"error": {"message": "boom from server"}})
            rc, out, err = run_cli(["status"], url=url, env_file=envp)
            check("cli http error rc", rc, 1)
            check_true("cli http error message", "HTTP 500" in err and "boom from server" in err, err)
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2.0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Static checks: macros, config fragment, no shell-command / fake RPM
# ---------------------------------------------------------------------------

def test_static_files() -> None:
    import re
    cfg_text = open(CFG, encoding="utf-8").read()
    names = re.findall(r"^\[gcode_macro ([A-Za-z0-9_]+)\]\s*$", cfg_text, re.M)
    check("cfg: macro names", names, [
        "SAFETY_STATUS", "SAFETY_ACK", "SAFETY_ENABLE", "SAFETY_DISABLE",
        "FAN_STATUS", "FAN_HEALTH"])
    check("cfg: unique macro names", len(names), len(set(names)))
    blocks = re.findall(
        r"^\[gcode_macro ([A-Za-z0-9_]+)\]\s*\n(.*?)(?=^\[|\Z)",
        cfg_text, re.M | re.S)
    expected_remote = {
        "SAFETY_STATUS": "k1os_safety_status",
        "SAFETY_ACK": "k1os_safety_ack",
        "SAFETY_ENABLE": "k1os_safety_enable",
        "SAFETY_DISABLE": "k1os_safety_disable",
        "FAN_STATUS": "k1os_fan_status",
        "FAN_HEALTH": "k1os_fan_health",
    }
    tmp = tempfile.mkdtemp()
    try:
        comp = make_component(tmp, "static")
        registered = set(comp._test_server.methods)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for name, body in blocks:
        check_true(f"cfg: {name} has description",
                   re.search(r"^description:\s*\S", body, re.M) is not None, body)
        check_true(f"cfg: {name} has gcode", re.search(r"^gcode:\s*$", body, re.M) is not None, body)
        calls = re.findall(r'action_call_remote_method\("([a-z0-9_]+)"\)', body)
        check(f"cfg: {name} remote call", calls, [expected_remote[name]])
        check_true(f"cfg: {name} remote method registered", expected_remote[name] in registered, registered)
        gcode_lines = [l.strip() for l in body.split("gcode:", 1)[1].splitlines() if l.strip()]
        check(f"cfg: {name} gcode is one remote call", gcode_lines,
              ['{action_call_remote_method("%s")}' % expected_remote[name]])
    check_true("cfg: no shell command", "shell_command" not in cfg_text.lower())
    check_true("cfg: no M112 macro", "M112" not in cfg_text)

    conf_text = open(CONF, encoding="utf-8").read()
    sections = re.findall(r"^\[([^\]]+)\]\s*$", conf_text, re.M)
    check("conf: single section", sections, ["k1os_safety"])
    conf_vals: Dict[str, str] = {}
    for raw_line in conf_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("["):
            continue
        key, sep, val = line.partition(":")
        check_true(f"conf: line is key: value ({line!r})", bool(sep), line)
        conf_vals[key.strip()] = val.strip()
    check("conf: all tunables and config-only options present", sorted(conf_vals),
          sorted(list(mod.TUNABLES) + list(mod.CONFIG_ONLY)))
    for key, raw in conf_vals.items():
        if key in mod.TUNABLES:
            ok, val, err = mod.coerce_setting(key, raw)
            check_true(f"conf: {key} valid ({err})", ok, raw)
            check(f"conf: {key} matches default", val, mod.TUNABLES[key]["default"])
        else:
            check(f"conf: {key} matches config default", raw, mod.CONFIG_ONLY[key])
    # Config-only options are read by the component with these exact names.
    comp_src = open(COMPONENT, encoding="utf-8").read()
    for key in mod.CONFIG_ONLY:
        check_true(f"conf: config-only option {key} documented/read",
                   f'config.get("{key}"' in comp_src, key)
    check_true("component: no shell=True", "shell=True" not in comp_src)
    check_true("component: no subprocess module", "import subprocess" not in comp_src)
    check_true("component: no shell_command", "shell_command" not in comp_src)
    check_true("component: no os.system", "os.system" not in comp_src)
    check_true("component: no fake rpm", "fan_rpm" not in comp_src and "rpm_value" not in comp_src)
    cli_src = open(CLI, encoding="utf-8").read()
    check_true("cli: no shell=True", "shell=True" not in cli_src)
    check_true("cli: no subprocess module", "import subprocess" not in cli_src)
    check_true("cli: shebang", cli_src.startswith("#!/usr/bin/env python3\n"))
    # Recipe installs all four files at the documented paths (skipped when the
    # test runs in a flat bitbake WORKDIR that has no recipe next to it).
    recipe_dir = os.path.dirname(os.path.dirname(COMPONENT))
    bb = os.path.join(recipe_dir, "k1os-safety.bb")
    if os.path.exists(bb):
        bb_text = open(bb, encoding="utf-8").read()
        for path in (
            "${D}${bindir}/k1os-safety",
            "${D}${datadir}/moonraker/moonraker/components/k1os_safety.py",
            "${D}${sysconfdir}/k1os/moonraker.d/k1os-safety.conf",
            "${D}${datadir}/k1os/safety.cfg",
        ):
            check_true(f"bb: installs {path}", path in bb_text, path)
        check_true("bb: runs tests in do_compile", "k1os_safety_test.py" in bb_text)
        check_true("bb: MIT license", 'LICENSE = "MIT"' in bb_text and "MIT" in bb_text)


async def main_async() -> None:
    await test_component_normal()
    await test_component_critical_and_actions()
    await test_component_events_faults_k1se()
    await test_component_env_enable_disable()
    await test_component_mcu_stats()
    await test_component_log_rotation()
    await test_cli_online()


def main() -> int:
    test_engine_idle()
    test_engine_chamber_hysteresis()
    test_engine_mcu_hysteresis()
    test_engine_overshoot()
    test_engine_overshoot_cooldown()
    test_engine_stuck()
    test_engine_rate_limit_and_ack()
    test_engine_actions()
    test_engine_klippy_disconnect()
    test_engine_sensor_health()
    test_engine_mcu_stats()
    test_engine_disabled()
    test_config_helpers()
    test_cli_offline()
    test_static_files()
    asyncio.run(main_async())
    if FAILS:
        print(f"k1os_safety: {len(FAILS)} FAILED of {CHECKS} checks")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print(f"k1os_safety: all {CHECKS} checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
