# k1os_safety: safety supervisor for Datel OS using only the printer's stock
# sensors (chamber thermistor, MCU temperature, heater temperatures/power,
# MCU serial statistics) and the on-board buzzer.
#
# Polls Klipper through Moonraker's klippy_apis every poll_interval seconds,
# evaluates thresholds with hysteresis and persistence, logs to the journal
# and /usr/data/k1os/log/safety.log, beeps and prints a console message on
# warnings, and on a sustained critical condition (by default) runs
# TURN_OFF_HEATERS once per episode. It never sends motion commands.
#
# Klipper reports rpm for fans with a tachometer (hotend and mainboard fan
# when fan_tachometer.cfg is active); other fans report null.  FAN_STATUS
# reports per-fan rpm where a number is available and "unavailable" where it
# is null, and never invents RPM.  Fan-stop handling belongs to the separate
# _FAN_WATCH macro, not to this supervisor.
# See docs/KALICO.md#fan-speed in the source tree.
#
# Settings come from [k1os_safety] in moonraker.conf, with overrides persisted
# in /usr/data/k1os/safety.env (read again on every poll, so edits apply
# without a restart).
#
# MIT License, part of Datel OS.
from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from ..common import WebRequest
    from ..confighelper import ConfigHelper
    from .klippy_apis import KlippyAPI

VERSION = 1

TACH_UNAVAILABLE_REASON = (
    "unavailable: Klipper reports no tachometer rpm for this fan"
)

# Tunables: everything here can be set in [k1os_safety] or overridden in
# safety.env (one key=value per line).
TUNABLES: Dict[str, Dict[str, Any]] = {
    "enabled": {"kind": "bool", "default": True},
    "critical_action": {
        "kind": "choice", "default": "none",
        "choices": ("none", "heaters_off", "emergency_stop"),
    },
    "dry_run": {"kind": "bool", "default": False},
    "buzzer": {"kind": "bool", "default": True},
    "console": {"kind": "bool", "default": True},
    "fan_proxy_hints": {"kind": "bool", "default": True},
    "poll_interval": {"kind": "float", "default": 1.0, "min": 0.5, "max": 10.0},
    # chamber thermistor (absent on K1 SE: then skipped)
    "chamber_warn": {"kind": "float", "default": 60.0, "min": 20.0, "max": 110.0},
    "chamber_crit": {"kind": "float", "default": 70.0, "min": 30.0, "max": 120.0},
    "chamber_hyst": {"kind": "float", "default": 2.0, "min": 0.0, "max": 20.0},
    # main MCU internal temperature sensor (datasheet operating range to 85 C)
    "mcu_warn": {"kind": "float", "default": 75.0, "min": 30.0, "max": 115.0},
    "mcu_crit": {"kind": "float", "default": 85.0, "min": 40.0, "max": 125.0},
    "mcu_hyst": {"kind": "float", "default": 3.0, "min": 0.0, "max": 20.0},
    # heater temperature above target (only while target > 0)
    "overshoot_warn": {"kind": "float", "default": 15.0, "min": 2.0, "max": 100.0},
    "overshoot_crit": {"kind": "float", "default": 25.0, "min": 3.0, "max": 150.0},
    "overshoot_hyst": {"kind": "float", "default": 3.0, "min": 0.0, "max": 20.0},
    "overshoot_seconds": {"kind": "float", "default": 3.0, "min": 0.0, "max": 120.0},
    # When the heater is commanded off (power <= min_power), a temperature
    # above target is a normal cool-down unless it is still rising by at
    # least min_rise C; e.g. START_PRINT drops the nozzle from 225 to 140 C
    # for probing.
    "overshoot_min_power": {"kind": "float", "default": 0.05, "min": 0.0, "max": 1.0},
    "overshoot_min_rise": {"kind": "float", "default": 3.0, "min": 0.0, "max": 20.0},
    # heater far below target at high power, with temperature stalled
    "undershoot_delta": {"kind": "float", "default": 20.0, "min": 5.0, "max": 100.0},
    "undershoot_power": {"kind": "float", "default": 0.9, "min": 0.1, "max": 1.0},
    "undershoot_seconds": {"kind": "float", "default": 30.0, "min": 5.0, "max": 600.0},
    "undershoot_min_rise": {"kind": "float", "default": 3.0, "min": 0.0, "max": 50.0},
    "undershoot_target_extruder": {"kind": "float", "default": 150.0, "min": 50.0, "max": 300.0},
    "undershoot_target_bed": {"kind": "float", "default": 60.0, "min": 20.0, "max": 120.0},
    # bad/missing temperature reading must persist this long before alerting
    "sensor_fault_seconds": {"kind": "float", "default": 3.0, "min": 0.0, "max": 60.0},
    "disconnect_warn_seconds": {"kind": "float", "default": 20.0, "min": 0.0, "max": 600.0},
    "warn_repeat_seconds": {"kind": "float", "default": 300.0, "min": 10.0, "max": 3600.0},
    "crit_repeat_seconds": {"kind": "float", "default": 300.0, "min": 10.0, "max": 3600.0},
    "action_cooldown_seconds": {"kind": "float", "default": 15.0, "min": 0.0, "max": 300.0},
    # How long heaters_off waits for the queued TURN_OFF_HEATERS to finish
    # before checking the heater state and falling back to emergency_stop.
    # G-code waits behind a running macro; the direct webhook does not.
    "heaters_off_fallback_seconds": {"kind": "float", "default": 3.0, "min": 0.0, "max": 60.0},
    # optional low-confidence MCU serial warnings
    "mcu_stats": {"kind": "bool", "default": True},
    "mcu_invalid_delta": {"kind": "int", "default": 5, "min": 1, "max": 100000},
    "mcu_retransmit_delta": {"kind": "int", "default": 100, "min": 1, "max": 10000000},
    "mcu_hold_seconds": {"kind": "float", "default": 60.0, "min": 5.0, "max": 3600.0},
    "log_max_bytes": {"kind": "int", "default": 262144, "min": 1024, "max": 16777216},
}

# Read from moonraker.conf only (not overridden in safety.env).
CONFIG_ONLY = {
    "beep_cmd": "/usr/bin/k1os-beep",
    "log_file": "/usr/data/k1os/log/safety.log",
    "env_file": "/usr/data/k1os/safety.env",
}

LEVEL_RANK = {"warning": 1, "critical": 2}
HEATERS = ("extruder", "heater_bed")
HEATER_LABELS = {"extruder": "Extruder", "heater_bed": "Bed"}
SENSOR_KEYS = ("extruder", "heater_bed", "chamber", "mcu_temp")
SENSOR_LABELS = {
    "extruder": "Extruder thermistor",
    "heater_bed": "Bed thermistor",
    "chamber": "Chamber thermistor",
    "mcu_temp": "MCU temperature sensor",
}
# Plausible ranges; readings outside are treated as a sensor fault.
SENSOR_RANGES = {
    "extruder": (-30.0, 400.0),
    "heater_bed": (-30.0, 160.0),
    "chamber": (-30.0, 130.0),
    "mcu_temp": (-40.0, 130.0),
}

CROSS_CHECKS = (
    ("chamber_warn", "chamber_crit"),
    ("mcu_warn", "mcu_crit"),
    ("overshoot_warn", "overshoot_crit"),
)

ENV_HEADER = (
    "# Datel OS safety overrides (safety.env). One key=value per line; keys not\n"
    "# listed fall back to [k1os_safety] in moonraker.conf. Written by\n"
    "# k1os-safety and Moonraker's k1os_safety component.\n"
)
ENV_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


def _gcode_str(text: str) -> str:
    """A string safe inside RESPOND MSG=\"...\"."""
    return re.sub(r"[\r\n\"]", " ", str(text)).strip()


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def parse_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value in (0, 1):
            return bool(value)
        return None
    s = str(value).strip().lower()
    if s in ("1", "true", "yes", "on", "enabled"):
        return True
    if s in ("0", "false", "no", "off", "disabled"):
        return False
    return None


def coerce_setting(key: str, raw: Any) -> Tuple[bool, Any, str]:
    """Validate one tunable. Returns (ok, value, error)."""
    spec = TUNABLES[key]
    kind = spec["kind"]
    if kind == "bool":
        val = parse_bool(raw)
        if val is None:
            return False, None, f"expected true or false, got {raw!r}"
        return True, val, ""
    if kind == "choice":
        val = str(raw).strip().lower()
        if val not in spec["choices"]:
            return False, None, (
                f"expected one of {', '.join(spec['choices'])}, got {raw!r}")
        return True, val, ""
    if kind in ("int", "float"):
        if isinstance(raw, bool):
            return False, None, f"expected a number, got {raw!r}"
        try:
            num = float(str(raw).strip())
        except (TypeError, ValueError):
            return False, None, f"expected a number, got {raw!r}"
        if not math.isfinite(num):
            return False, None, f"expected a finite number, got {raw!r}"
        if kind == "int":
            if num != int(num):
                return False, None, f"expected an integer, got {raw!r}"
            val: Any = int(num)
        else:
            val = float(num)
            if raw is not None and isinstance(raw, float) and val == int(val):
                # keep floats as floats; no special formatting needed
                pass
        lo = spec.get("min")
        hi = spec.get("max")
        if lo is not None and val < lo:
            return False, None, f"{val} is below the minimum {lo}"
        if hi is not None and val > hi:
            return False, None, f"{val} is above the maximum {hi}"
        return True, val, ""
    return False, None, f"unknown setting type {kind!r}"


def cross_errors(settings: Dict[str, Any]) -> List[str]:
    errs: List[str] = []
    for low, high in CROSS_CHECKS:
        if settings[high] < settings[low]:
            errs.append(
                f"{high} ({settings[high]}) must not be below {low} ({settings[low]})")
    return errs


def defaults() -> Dict[str, Any]:
    return {k: v["default"] for k, v in TUNABLES.items()}


def settings_from_config(config: Any) -> Tuple[Dict[str, Any], List[str]]:
    """Base settings from [k1os_safety]; never raises on bad values."""
    settings = defaults()
    errors: List[str] = []
    for key, spec in TUNABLES.items():
        raw = config.get(key, spec["default"])
        if raw is None:
            raw = spec["default"]
        ok, val, err = coerce_setting(key, raw)
        if ok:
            settings[key] = val
        else:
            errors.append(f"{key}: {err}; using default {spec['default']!r}")
    bad = cross_errors(settings)
    if bad:
        errors.extend(bad)
        # Inconsistent ordering in moonraker.conf: fall back to the defaults
        # of the whole pair rather than run with a critical limit below its
        # warning limit.
        for low, high in CROSS_CHECKS:
            if settings[high] < settings[low]:
                settings[low] = TUNABLES[low]["default"]
                settings[high] = TUNABLES[high]["default"]
    return settings, errors


def parse_env_file(path: str) -> Tuple[Dict[str, str], List[str]]:
    """Read key=value overrides from safety.env. Missing file is not an error."""
    values: Dict[str, str] = {}
    errors: List[str] = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        return values, errors
    except OSError as exc:
        return values, [f"{path}: {exc}"]
    for lineno, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = ENV_LINE_RE.match(line)
        if not m:
            errors.append(f"line {lineno}: expected key=value")
            continue
        key = m.group(1).strip().lower()
        val = m.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key not in TUNABLES:
            errors.append(f"line {lineno}: unknown key {key!r}")
            continue
        values[key] = val
    return values, errors


def apply_env_overrides(
    base: Dict[str, Any], raw_overrides: Dict[str, str]
) -> Tuple[Dict[str, Any], List[str]]:
    """Apply valid env overrides; ignore all of them if the result is
    internally inconsistent (e.g. chamber_warn above chamber_crit)."""
    candidate = dict(base)
    errors: List[str] = []
    for key, raw in raw_overrides.items():
        ok, val, err = coerce_setting(key, raw)
        if ok:
            candidate[key] = val
        else:
            errors.append(f"{key}: {err}; override ignored")
    bad = cross_errors(candidate)
    if bad:
        errors.extend(f"{e}; all safety.env overrides ignored" for e in bad)
        return dict(base), errors
    return candidate, errors


def format_env_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return ("%.6f" % value).rstrip("0").rstrip(".")
    return str(value).strip()


def update_env_file(path: str, updates: Dict[str, Any]) -> None:
    """Atomically update safety.env, preserving comments and other keys.
    A value of None removes the key. Raises OSError on write failure."""
    updates_fmt: Dict[str, Optional[str]] = {
        k: (None if v is None else format_env_value(v)) for k, v in updates.items()
    }
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        lines = []
    out: List[str] = []
    seen = set()
    for raw_line in lines:
        line = raw_line.strip()
        if line and not line.startswith("#"):
            m = ENV_LINE_RE.match(line)
            if m and m.group(1).strip().lower() in updates_fmt:
                key = m.group(1).strip().lower()
                seen.add(key)
                val = updates_fmt[key]
                if val is not None:
                    out.append(f"{key}={val}")
                continue
        out.append(raw_line)
    # Drop stale duplicate keys for keys we are setting.
    for key, val in updates_fmt.items():
        if key not in seen and val is not None:
            out.append(f"{key}={val}")
    # De-duplicate any key that appeared more than once with an update.
    dedup: List[str] = []
    written = set()
    for line in out:
        s = line.strip()
        m = ENV_LINE_RE.match(s) if (s and not s.startswith("#")) else None
        if m:
            key = m.group(1).strip().lower()
            if key in updates_fmt:
                if key in written:
                    continue
                written.add(key)
        dedup.append(line)
    body = "\n".join(dedup).rstrip("\n")
    if not any(l.strip().startswith("#") for l in dedup):
        body = ENV_HEADER.rstrip("\n") + ("\n" + body if body else "")
    text = body + "\n"
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def threshold_level(
    value: float, warn: float, crit: float, hyst: float,
    prev_level: Optional[str]
) -> Optional[str]:
    """Warning/critical threshold with hysteresis against the previous level."""
    if value >= crit:
        return "critical"
    if prev_level == "critical" and value >= crit - hyst:
        return "critical"
    if value >= warn:
        return "warning"
    if prev_level in ("warning", "critical") and value >= warn - hyst:
        return "warning"
    return None


class Alert:
    __slots__ = (
        "id", "level", "message", "value", "since", "updated", "acked",
        "last_notify",
    )

    def __init__(self, alert_id: str, level: str, message: str, value: Any,
                 now: float) -> None:
        self.id = alert_id
        self.level = level
        self.message = message
        self.value = value
        self.since = now
        self.updated = now
        self.acked = False
        self.last_notify = now

    def as_dict(self, now: float) -> Dict[str, Any]:
        return {
            "id": self.id,
            "level": self.level,
            "message": self.message,
            "value": self.value,
            "since_seconds": round(max(0.0, now - self.since), 1),
            "acked": self.acked,
        }


class SafetyEngine:
    """Pure, synchronous safety state machine; the component feeds it
    normalized snapshots with a monotonic timestamp."""

    def __init__(self, settings: Dict[str, Any]) -> None:
        self.settings = dict(settings)
        self.alerts: Dict[str, Alert] = {}
        self.action_taken = False
        self.last_action_time: Optional[float] = None
        self.last_action_mode: Optional[str] = None
        self.action_alerts: List[str] = []
        self._klippy_down_since: Optional[float] = None
        self._reset_runtime()

    # ----- state helpers -------------------------------------------------

    def _reset_runtime(self) -> None:
        self._overshoot: Dict[str, Dict[str, Optional[float]]] = {
            h: {"warn_since": None, "crit_since": None, "cool_ref": None,
                "prev_temp": None, "last_target": None}
            for h in HEATERS
        }
        self._stuck: Dict[str, Dict[str, Optional[float]]] = {
            h: {"since": None, "temp0": None} for h in HEATERS
        }
        self._sensor_fault: Dict[str, Dict[str, Optional[float]]] = {
            k: {"since": None} for k in SENSOR_KEYS
        }
        # mcu name -> {"invalid": baseline, "retransmit": baseline, "last_bad": time}
        self._mcus: Dict[str, Dict[str, Optional[float]]] = {}

    def _active_level(self, alert_id: str) -> Optional[str]:
        alert = self.alerts.get(alert_id)
        return alert.level if alert is not None else None

    def _raise(self, alert_id: str, now: float, level: str, message: str,
               value: Any, events: List[Dict[str, Any]]) -> None:
        cur = self.alerts.get(alert_id)
        if cur is None:
            self.alerts[alert_id] = Alert(alert_id, level, message, value, now)
            events.append({
                "type": "raised", "id": alert_id, "level": level,
                "message": message, "value": value,
            })
            return
        if cur.level != level:
            prev = cur.level
            cur.level = level
            cur.message = message
            cur.value = value
            cur.updated = now
            cur.acked = False
            cur.last_notify = now
            events.append({
                "type": "escalated" if LEVEL_RANK[level] > LEVEL_RANK[prev]
                else "deescalated",
                "id": alert_id, "level": level, "prev_level": prev,
                "message": message, "value": value,
            })
        else:
            cur.message = message
            cur.value = value
            cur.updated = now

    def _clear(self, alert_id: str, now: float, reason: str,
               events: List[Dict[str, Any]]) -> None:
        cur = self.alerts.pop(alert_id, None)
        if cur is not None:
            events.append({
                "type": "cleared", "id": alert_id, "prev_level": cur.level,
                "message": cur.message, "reason": reason,
            })

    def _clear_all(self, now: float, reason: str,
                   events: List[Dict[str, Any]]) -> None:
        for alert_id in list(self.alerts):
            self._clear(alert_id, now, reason, events)

    def _reset_action_latch(self, now: float, reason: str,
                            events: List[Dict[str, Any]]) -> None:
        if self.action_taken:
            self.action_taken = False
            self.action_alerts = []
            events.append({"type": "action_reset", "reason": reason})

    # ----- public API ----------------------------------------------------

    def ack(self, now: float) -> List[str]:
        acked = []
        for alert in self.alerts.values():
            alert.acked = True
            alert.last_notify = now
            acked.append(alert.id)
        return acked

    def action_failed(self, now: float) -> None:
        """Let the component retry after the cooldown if a critical condition
        persists after the action G-code failed."""
        self.action_taken = False
        self.action_alerts = []

    def active_alerts(self) -> List[Alert]:
        return sorted(
            self.alerts.values(),
            key=lambda a: (-LEVEL_RANK[a.level], a.since, a.id))

    def highest_level(self) -> str:
        level = "ok"
        for alert in self.alerts.values():
            if alert.level == "critical":
                return "critical"
            if alert.level == "warning":
                level = "warning"
        return level

    def evaluate(self, now: float, snap: Dict[str, Any]) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        if not self.settings["enabled"]:
            if self.alerts:
                self._clear_all(now, "safety disabled", events)
            self._reset_action_latch(now, "safety disabled", events)
            self._reset_runtime()
            self._klippy_down_since = None
            return events

        state = str(snap.get("klippy_state", "disconnected"))
        ready = state == "ready"
        if ready:
            self._klippy_down_since = None
            self._clear("klippy_disconnected", now, "Klipper is ready", events)
            self._eval_chamber(now, snap, events)
            self._eval_mcu_temp(now, snap, events)
            self._eval_heaters(now, snap, events)
            self._eval_mcu_stats(now, snap, events)
        else:
            if self._klippy_down_since is None:
                self._klippy_down_since = now
                # Data is unknown while Klipper is away: clear stale alerts
                # and the latch so a condition still present after reconnect
                # is evaluated (and acted on) afresh.
                self._clear_all(now, "Klipper unavailable", events)
                self._reset_action_latch(now, "Klipper unavailable", events)
                self._reset_runtime()
            elapsed = max(0.0, now - self._klippy_down_since)
            if elapsed >= self.settings["disconnect_warn_seconds"]:
                self._raise(
                    "klippy_disconnected", now, "warning",
                    f"Klipper is not ready ({state})", round(elapsed, 1), events)

        self._emit_repeats(now, events)
        self._eval_action(now, events)
        return events

    # ----- rule helpers --------------------------------------------------

    def _emit_repeats(self, now: float, events: List[Dict[str, Any]]) -> None:
        for alert in self.active_alerts():
            if alert.acked:
                continue
            interval = (self.settings["crit_repeat_seconds"]
                        if alert.level == "critical"
                        else self.settings["warn_repeat_seconds"])
            if now - alert.last_notify >= interval:
                alert.last_notify = now
                events.append({
                    "type": "repeat", "id": alert.id, "level": alert.level,
                    "message": alert.message, "value": alert.value,
                })

    def _eval_action(self, now: float, events: List[Dict[str, Any]]) -> None:
        active_crit = [a for a in self.active_alerts() if a.level == "critical"]
        if not active_crit:
            if self.action_taken:
                self._reset_action_latch(now, "critical conditions cleared", events)
            return
        if self.action_taken:
            return
        cooldown = self.settings["action_cooldown_seconds"]
        if (self.last_action_time is not None
                and now - self.last_action_time < cooldown):
            return
        mode = self.settings["critical_action"]
        self.action_taken = True
        self.last_action_time = now
        self.last_action_mode = mode
        self.action_alerts = [a.id for a in active_crit]
        if mode == "none":
            return
        events.append({
            "type": "action", "action": mode,
            "dry_run": bool(self.settings["dry_run"]),
            "alerts": list(self.action_alerts),
            "message": "; ".join(a.message for a in active_crit),
        })

    def _sensor_check(self, key: str, present: bool, raw_temp: Any,
                      now: float, events: List[Dict[str, Any]],
                      optional: bool = False, critical: bool = False) -> Optional[float]:
        """Validate a temperature reading; alert after sensor_fault_seconds.
        Returns the finite reading when usable, else None."""
        alert_id = f"{key}_sensor"
        label = SENSOR_LABELS[key]
        if not present:
            if optional:
                self._sensor_fault[key]["since"] = None
                self._clear(alert_id, now, "sensor not configured", events)
                return None
            bad = True
            message = f"{label} is missing from Klipper status"
            value: Any = None
        else:
            temp = _finite(raw_temp)
            lo, hi = SENSOR_RANGES[key]
            if temp is None or temp < lo or temp > hi:
                bad = True
                if temp is None:
                    message = f"{label} reading is malformed or missing"
                    value = None
                else:
                    message = f"{label} reading {temp:.1f} C is out of range ({lo:.0f}..{hi:.0f} C)"
                    value = temp
            else:
                bad = False
                message = ""
                value = temp
        if not bad:
            self._sensor_fault[key]["since"] = None
            self._clear(alert_id, now, "sensor reading valid", events)
            return value
        st = self._sensor_fault[key]
        if st["since"] is None:
            st["since"] = now
        if now - float(st["since"]) >= self.settings["sensor_fault_seconds"]:
            level = "critical" if critical else "warning"
            self._raise(alert_id, now, level, message, value, events)
        return None

    def _eval_chamber(self, now: float, snap: Dict[str, Any],
                      events: List[Dict[str, Any]]) -> None:
        ch = snap.get("chamber") or {}
        present = bool(ch.get("present"))
        temp = self._sensor_check(
            "chamber", present, ch.get("temperature"), now, events,
            optional=True)
        if temp is None:
            # Sensor absent (K1 SE) or invalid; never keep a stale chamber alarm.
            self._clear("chamber_high", now, "no valid chamber reading", events)
            return
        s = self.settings
        prev = self._active_level("chamber_high")
        level = threshold_level(
            temp, s["chamber_warn"], s["chamber_crit"], s["chamber_hyst"], prev)
        if level is None:
            self._clear("chamber_high", now, "chamber temperature normal", events)
            return
        threshold = s["chamber_crit"] if level == "critical" else s["chamber_warn"]
        msg = (f"Chamber temperature {temp:.1f} C is at/above the "
               f"{level} limit {threshold:.1f} C")
        self._raise("chamber_high", now, level, msg, temp, events)

    def _eval_mcu_temp(self, now: float, snap: Dict[str, Any],
                       events: List[Dict[str, Any]]) -> None:
        mt = snap.get("mcu_temp") or {}
        present = bool(mt.get("present"))
        temp = self._sensor_check(
            "mcu_temp", present, mt.get("temperature"), now, events,
            optional=True)
        if temp is None:
            self._clear("mcu_high", now, "no valid MCU temperature reading", events)
            return
        s = self.settings
        prev = self._active_level("mcu_high")
        level = threshold_level(
            temp, s["mcu_warn"], s["mcu_crit"], s["mcu_hyst"], prev)
        if level is None:
            self._clear("mcu_high", now, "MCU temperature normal", events)
            return
        threshold = s["mcu_crit"] if level == "critical" else s["mcu_warn"]
        msg = (f"Main MCU temperature {temp:.1f} C is at/above the "
               f"{level} limit {threshold:.1f} C")
        self._raise("mcu_high", now, level, msg, temp, events)

    def _eval_heaters(self, now: float, snap: Dict[str, Any],
                      events: List[Dict[str, Any]]) -> None:
        s = self.settings
        for name in HEATERS:
            data = snap.get(name) or {}
            present = bool(data.get("present"))
            raw_temp = data.get("temperature")
            target = _finite(data.get("target"))
            power = _finite(data.get("power"))
            heating = ((target is not None and target > 0)
                       or (power is not None and power > 0.05))
            temp = self._sensor_check(
                name, present, raw_temp, now, events, critical=heating)
            if temp is None:
                self._reset_overshoot(name)
                self._reset_stuck(name)
                self._clear(f"{name}_overshoot", now, "no valid temperature reading", events)
                self._clear(f"{name}_stuck", now, "no valid temperature reading", events)
                continue
            self._eval_overshoot(name, temp, target, power, now, events)
            self._eval_stuck(name, temp, target, power, now, events)

    def _reset_overshoot(self, name: str) -> None:
        st = self._overshoot[name]
        st["warn_since"] = None
        st["crit_since"] = None
        st["cool_ref"] = None
        st["prev_temp"] = None
        st["last_target"] = None

    def _clear_overshoot_holds(self, name: str) -> None:
        st = self._overshoot[name]
        st["warn_since"] = None
        st["crit_since"] = None

    def _reset_stuck(self, name: str) -> None:
        self._stuck[name]["since"] = None
        self._stuck[name]["temp0"] = None

    def _eval_overshoot(self, name: str, temp: float, target: Optional[float],
                        power: Optional[float], now: float,
                        events: List[Dict[str, Any]]) -> None:
        s = self.settings
        alert_id = f"{name}_overshoot"
        label = HEATER_LABELS[name]
        if target is None or target <= 0:
            self._reset_overshoot(name)
            self._clear(alert_id, now, "heater target is off", events)
            return
        excess = temp - target
        warn = s["overshoot_warn"]
        crit = s["overshoot_crit"]
        hyst = s["overshoot_hyst"]
        hold = s["overshoot_seconds"]
        st = self._overshoot[name]
        prev_temp = st.get("prev_temp")
        prev_target = st.get("last_target")
        # Remember the temperature at the moment a target is lowered, so a
        # cool-down with residual heat (START_PRINT lowers 225/220 -> 140 C
        # while the heater is off) is not mistaken for runaway.  Comparing
        # against this reference with overshoot_min_rise C allowance keeps a
        # slow residual rise (a few degrees) safe while a heater stuck on
        # still climbs well past the allowance and is caught.
        if prev_target is not None and target < float(prev_target) - 0.5:
            st["cool_ref"] = prev_temp if prev_temp is not None else temp
        elif prev_target is not None and target > float(prev_target) + 0.5:
            st["cool_ref"] = None
        st["last_target"] = target
        st["prev_temp"] = temp
        active = self._active_level(alert_id)
        if power is not None and power <= s["overshoot_min_power"]:
            cool_ref = st.get("cool_ref")
            if cool_ref is None:
                st["cool_ref"] = temp
                cool_ref = temp
            if temp <= float(cool_ref) + s["overshoot_min_rise"]:
                if active is not None:
                    self._clear_overshoot_holds(name)
                    self._clear(alert_id, now,
                                "heater is off and within the cool-down allowance",
                                events)
                else:
                    self._clear_overshoot_holds(name)
                return
        else:
            st["cool_ref"] = None
        msg = (f"{label} temperature {temp:.1f} C is {excess:.1f} C above "
               f"target {target:.1f} C")
        if active is None:
            raw = "critical" if excess >= crit else ("warning" if excess >= warn else None)
            if raw is None:
                self._clear_overshoot_holds(name)
                return
            if st["warn_since"] is None:
                st["warn_since"] = now
            if raw == "critical":
                if st["crit_since"] is None:
                    st["crit_since"] = now
            else:
                st["crit_since"] = None
            warn_ready = now - float(st["warn_since"]) >= hold
            crit_ready = (st["crit_since"] is not None
                          and now - float(st["crit_since"]) >= hold)
            if not warn_ready:
                return
            level = "critical" if crit_ready else "warning"
            # The message names the sustained level; both timers start
            # together when the reading jumps straight past the critical limit.
            self._raise(alert_id, now, level, msg, round(excess, 2), events)
            return
        if active == "critical":
            if excess >= crit - hyst:
                self._raise(alert_id, now, "critical", msg, round(excess, 2), events)
            elif excess >= warn - hyst:
                st["crit_since"] = None
                self._raise(alert_id, now, "warning", msg, round(excess, 2), events)
            else:
                self._clear_overshoot_holds(name)
                self._clear(alert_id, now, "overshoot ended", events)
            return
        # active == "warning"
        if excess >= crit:
            if st["crit_since"] is None:
                st["crit_since"] = now
            if now - float(st["crit_since"]) >= hold:
                self._raise(alert_id, now, "critical", msg, round(excess, 2), events)
            else:
                self._raise(alert_id, now, "warning", msg, round(excess, 2), events)
            return
        st["crit_since"] = None
        if excess >= warn - hyst:
            self._raise(alert_id, now, "warning", msg, round(excess, 2), events)
        else:
            self._clear_overshoot_holds(name)
            self._clear(alert_id, now, "overshoot ended", events)

    def _eval_stuck(self, name: str, temp: float, target: Optional[float],
                    power: Optional[float], now: float,
                    events: List[Dict[str, Any]]) -> None:
        s = self.settings
        alert_id = f"{name}_stuck"
        label = HEATER_LABELS[name]
        st = self._stuck[name]
        active = self._active_level(alert_id)
        if target is None or power is None:
            self._reset_stuck(name)
            self._clear(alert_id, now, "heater data unavailable", events)
            return
        min_target = (s["undershoot_target_extruder"] if name == "extruder"
                      else s["undershoot_target_bed"])
        delta = s["undershoot_delta"]
        min_power = s["undershoot_power"]
        window = s["undershoot_seconds"]
        min_rise = s["undershoot_min_rise"]
        if active is not None:
            clear_margin = min(5.0, delta * 0.25)
            clear_power = max(0.0, min_power - 0.15)
            if (target < min_target
                    or temp >= target - delta + clear_margin
                    or power <= clear_power):
                self._reset_stuck(name)
                self._clear(alert_id, now, "heater is tracking its target", events)
            return
        cond = (target >= min_target and temp <= target - delta
                and power >= min_power)
        if not cond:
            self._reset_stuck(name)
            return
        if st["since"] is None:
            st["since"] = now
            st["temp0"] = temp
            return
        elapsed = now - float(st["since"])
        if elapsed < window:
            return
        rise = temp - float(st["temp0"])  # type: ignore[arg-type]
        if rise < min_rise:
            msg = (f"{label} is not keeping up: {temp:.1f} C vs target "
                   f"{target:.1f} C at {power * 100:.0f}% power for "
                   f"{elapsed:.0f} s (rose {rise:.1f} C)")
            self._raise(alert_id, now, "warning", msg, round(target - temp, 2), events)
        else:
            # Still climbing; judge the next window from here.
            st["since"] = now
            st["temp0"] = temp

    def _eval_mcu_stats(self, now: float, snap: Dict[str, Any],
                        events: List[Dict[str, Any]]) -> None:
        s = self.settings
        mcus = snap.get("mcus") or {}
        if s["mcu_stats"]:
            for name, stats in mcus.items():
                if not isinstance(stats, dict):
                    continue
                inv = _finite(stats.get("bytes_invalid"))
                ret = _finite(stats.get("bytes_retransmit"))
                if inv is None and ret is None:
                    continue
                entry = self._mcus.setdefault(
                    name, {"invalid": None, "retransmit": None, "last_bad": None})
                first = entry["invalid"] is None and entry["retransmit"] is None
                details: List[str] = []
                value: Any = None
                if inv is not None:
                    if entry["invalid"] is None:
                        entry["invalid"] = inv
                    elif inv < float(entry["invalid"]):
                        entry["invalid"] = inv  # counter reset, new baseline
                    elif inv - float(entry["invalid"]) >= s["mcu_invalid_delta"]:
                        details.append(
                            f"{int(inv - float(entry['invalid']))} invalid bytes")
                        value = int(inv - float(entry["invalid"]))
                        entry["invalid"] = inv
                if ret is not None:
                    if entry["retransmit"] is None:
                        entry["retransmit"] = ret
                    elif ret < float(entry["retransmit"]):
                        entry["retransmit"] = ret
                    elif ret - float(entry["retransmit"]) >= s["mcu_retransmit_delta"]:
                        details.append(
                            f"{int(ret - float(entry['retransmit']))} retransmitted bytes")
                        if value is None:
                            value = int(ret - float(entry["retransmit"]))
                        entry["retransmit"] = ret
                if first:
                    continue
                if details:
                    entry["last_bad"] = now
                    msg = f"MCU '{name}' serial statistics: {', '.join(details)}"
                    self._raise(f"mcu_comm:{name}", now, "warning", msg, value, events)
        # Expire warnings for MCUs that have been quiet long enough, or when
        # the check is disabled.
        for alert_id in list(self.alerts):
            if not alert_id.startswith("mcu_comm:"):
                continue
            name = alert_id[len("mcu_comm:"):]
            entry = self._mcus.get(name)
            if not s["mcu_stats"] or name not in mcus or entry is None:
                self._clear(alert_id, now, "MCU statistics check cleared", events)
                continue
            last_bad = entry.get("last_bad")
            if last_bad is None or now - float(last_bad) >= s["mcu_hold_seconds"]:
                self._clear(alert_id, now, "MCU serial statistics stable", events)
                entry["last_bad"] = None


class SafetyFileLog:
    """Append-only log under /usr/data/k1os/log with small rotation (one
    backup .1) and journal mirroring; never raises into the poll loop."""

    def __init__(self, path: str, max_bytes: int) -> None:
        self.path = path
        self.max_bytes = int(max_bytes)
        self._failed = False

    def set_max_bytes(self, max_bytes: int) -> None:
        self.max_bytes = int(max_bytes)

    def _rotate_if_needed(self) -> None:
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return
        if size >= self.max_bytes:
            try:
                os.replace(self.path, self.path + ".1")
            except OSError:
                pass

    def write(self, level: str, message: str) -> None:
        line = (f"{time.strftime('%Y-%m-%dT%H:%M:%S')} "
                f"[{level.upper()}] {message}")
        if level == "debug":
            logging.debug(f"k1os_safety: {message}")
        elif level == "info":
            logging.info(f"k1os_safety: {message}")
        elif level == "error":
            logging.error(f"k1os_safety: {message}")
        else:
            logging.warning(f"k1os_safety: {message}")
        if level == "debug":
            level = "debug"
        try:
            directory = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(directory, exist_ok=True)
            self._rotate_if_needed()
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            self._failed = False
        except OSError as exc:
            if not self._failed:
                self._failed = True
                logging.warning(f"k1os_safety: cannot write {self.path}: {exc}")


def _fan_field_list(name: str) -> Optional[List[str]]:
    """Klipper status fields to query for a fan-like object, or None."""
    if name.startswith("output_pin fan"):
        return ["value"]
    if name.startswith("temperature_fan "):
        return ["temperature", "target", "speed", "rpm"]
    if name in ("fan", "fan_generic", "heater_fan", "controller_fan"):
        return ["speed", "rpm"]
    if name.startswith(("fan ", "fan_generic ", "heater_fan ", "controller_fan ")):
        return ["speed", "rpm"]
    return None


class K1osSafety:
    def __init__(self, config: ConfigHelper) -> None:
        self.server = config.get_server()
        self.klippy_apis: KlippyAPI = self.server.lookup_component("klippy_apis")
        self.beep_cmd: str = str(config.get("beep_cmd", CONFIG_ONLY["beep_cmd"]))
        self.log_file: str = str(config.get("log_file", CONFIG_ONLY["log_file"]))
        self.env_file: str = str(config.get("env_file", CONFIG_ONLY["env_file"]))
        self._base_settings, self._config_errors = settings_from_config(config)
        self.settings: Dict[str, Any] = dict(self._base_settings)
        self._env_overrides: Dict[str, str] = {}
        self._env_errors: Tuple[str, ...] = ()
        self._logged_config_errors: Tuple[str, ...] = ()
        self.engine = SafetyEngine(self.settings)
        self._logger = SafetyFileLog(
            self.log_file, int(self.settings["log_max_bytes"]))
        self.klippy_ready = False
        self.klippy_shutdown = False
        self.available_objects: set[str] = set()
        self.fan_objects: Dict[str, List[str]] = {}
        self._objects_loaded = False
        self._current_snapshot: Dict[str, Any] = {
            "klippy_state": "disconnected",
            "extruder": {"present": False, "temperature": None, "target": None, "power": None},
            "heater_bed": {"present": False, "temperature": None, "target": None, "power": None},
            "chamber": {"present": False, "temperature": None},
            "mcu_temp": {"present": False, "temperature": None},
            "mcus": {}, "fans": {}, "print_state": None,
        }
        self.last_tick_mono: Optional[float] = None
        self.last_tick_wall: Optional[float] = None
        self.last_error: str = ""
        self.last_action: Dict[str, Any] = {}
        self.action_count = 0
        self._notify_lock = asyncio.Lock()
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self._last_loop_error_at = 0.0
        self._query_fail_logged = 0.0
        self._beep_missing_warned = False
        self._ready_logged = False

        # Initial env overrides (before endpoints so status is populated).
        self._reload_env(initial=True)
        self.engine.settings = dict(self.settings)
        self._logger.set_max_bytes(int(self.settings["log_max_bytes"]))
        self._log_config_errors()

        self.server.register_remote_method("k1os_safety_status", self.remote_status)
        self.server.register_remote_method("k1os_safety_ack", self.remote_ack)
        self.server.register_remote_method("k1os_safety_enable", self.remote_enable)
        self.server.register_remote_method("k1os_safety_disable", self.remote_disable)
        self.server.register_remote_method("k1os_fan_status", self.remote_fan_status)
        self.server.register_remote_method("k1os_fan_health", self.remote_fan_health)
        self.server.register_endpoint(
            "/server/k1os/safety", ["GET"], self._handle_status)
        self.server.register_endpoint(
            "/server/k1os/safety/ack", ["POST"], self._handle_ack)
        self.server.register_endpoint(
            "/server/k1os/safety/enable", ["POST"], self._handle_enable)
        self.server.register_endpoint(
            "/server/k1os/safety/disable", ["POST"], self._handle_disable)
        self.server.register_endpoint(
            "/server/k1os/safety/fans", ["GET"], self._handle_fans)
        self.server.register_event_handler(
            "server:klippy_ready", self._on_klippy_ready)
        self.server.register_event_handler(
            "server:klippy_disconnect", self._on_klippy_disconnect)
        self.server.register_event_handler(
            "server:klippy_shutdown", self._on_klippy_shutdown)

    # ----- lifecycle -----------------------------------------------------

    async def component_init(self) -> None:
        # In case Klipper became ready before this component registered its
        # event handler, seed the state from klippy_connection.
        try:
            klippy = self.server.lookup_component("klippy_connection")
            if (klippy is not None and not self.klippy_ready
                    and callable(getattr(klippy, "is_ready", None))
                    and klippy.is_ready()):
                self.klippy_ready = True
                try:
                    await self._refresh_objects()
                except Exception as exc:
                    self.last_error = f"get_object_list: {exc}"
                    self._objects_loaded = False
        except Exception:
            pass
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._poll_loop())

    async def on_exit(self) -> None:
        self._stopping = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None

    async def _poll_loop(self) -> None:
        while not self._stopping:
            started = time.monotonic()
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                now = time.monotonic()
                if now - self._last_loop_error_at >= 30.0:
                    self._last_loop_error_at = now
                    logging.exception("k1os_safety: poll failed")
                    self._logger.write("error", f"poll failed: {self.last_error}")
            interval = max(0.5, float(self.settings.get("poll_interval", 1.0)))
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(0.05, interval - elapsed))

    # ----- configuration -------------------------------------------------

    def _log_config_errors(self) -> None:
        all_errors = tuple(self._config_errors) + tuple(self._env_errors)
        if not all_errors:
            self._logged_config_errors = ()
            return
        if all_errors == self._logged_config_errors:
            return
        self._logged_config_errors = all_errors
        for err in all_errors:
            self._logger.write("warning", f"configuration: {err}")

    def _reload_env(self, initial: bool = False) -> bool:
        raw, errors = parse_env_file(self.env_file)
        new_settings, apply_errors = apply_env_overrides(
            self._base_settings, raw)
        all_errors = tuple(errors) + tuple(apply_errors)
        changed = new_settings != self.settings
        if changed:
            diff = []
            for key in sorted(TUNABLES):
                if self.settings.get(key) != new_settings[key]:
                    diff.append(
                        f"{key} {self.settings.get(key)!r}->{new_settings[key]!r}")
            self.settings = new_settings
            if hasattr(self, "engine"):
                self.engine.settings = dict(self.settings)
            if hasattr(self, "_logger"):
                self._logger.set_max_bytes(int(self.settings["log_max_bytes"]))
            if not initial and diff:
                self._logger.write(
                    "info", "settings reloaded: " + ", ".join(diff))
        self._env_overrides = raw
        self._env_errors = all_errors
        if hasattr(self, "_logger"):
            self._log_config_errors()
        return changed

    async def _persist_updates(self, updates: Dict[str, Any]) -> bool:
        try:
            update_env_file(self.env_file, updates)
            return True
        except OSError as exc:
            self._logger.write(
                "error", f"cannot persist settings to {self.env_file}: {exc}")
            return False

    # ----- Klipper events / snapshot -------------------------------------

    def klippy_state(self) -> str:
        if self.klippy_shutdown:
            return "shutdown"
        if self.klippy_ready:
            return "ready"
        return "disconnected"

    async def _on_klippy_ready(self) -> None:
        was_ready = self.klippy_ready
        self.klippy_ready = True
        self.klippy_shutdown = False
        if not was_ready:
            self._ready_logged = True
            self._logger.write("info", "Klipper is ready")
        try:
            await self._refresh_objects()
        except Exception as exc:
            self.last_error = f"get_object_list: {exc}"
            self._logger.write("warning", f"could not list Klipper objects: {exc}")
            self._objects_loaded = False

    def _on_klippy_disconnect(self) -> None:
        if self.klippy_ready or not self.klippy_shutdown:
            self._logger.write("info", "Klipper disconnected")
        self.klippy_ready = False
        self.klippy_shutdown = False
        self.available_objects = set()
        self.fan_objects = {}
        self._objects_loaded = False

    def _on_klippy_shutdown(self) -> None:
        self._logger.write("info", "Klipper reported shutdown")
        self.klippy_ready = False
        self.klippy_shutdown = True

    async def _refresh_objects(self) -> None:
        objs = await self.klippy_apis.get_object_list()
        if not isinstance(objs, (list, tuple, set)):
            raise RuntimeError(f"unexpected object list {type(objs).__name__}")
        self.available_objects = {str(o) for o in objs}
        self.fan_objects = {}
        for name in sorted(self.available_objects):
            fields = _fan_field_list(name)
            if fields:
                self.fan_objects[name] = fields
        self._objects_loaded = True

    def _query_plan(self) -> Dict[str, Optional[List[str]]]:
        plan: Dict[str, Optional[List[str]]] = {}
        avail = self.available_objects
        if "extruder" in avail:
            plan["extruder"] = ["temperature", "target", "power"]
        if "heater_bed" in avail:
            plan["heater_bed"] = ["temperature", "target", "power"]
        if "print_stats" in avail:
            plan["print_stats"] = ["state"]
        for obj in ("temperature_sensor chamber_temp", "temperature_sensor mcu_temp"):
            if obj in avail:
                plan[obj] = ["temperature"]
        for name in sorted(avail):
            if (name == "mcu" or name.startswith("mcu ")) and name not in plan:
                plan[name] = ["bytes_invalid", "bytes_retransmit"]
        for name, fields in self.fan_objects.items():
            plan[name] = list(fields)
        return plan

    def _normalize(self, status: Dict[str, Any]) -> Dict[str, Any]:
        def num(value: Any) -> Optional[float]:
            return _finite(value)

        snap: Dict[str, Any] = {"klippy_state": "ready", "print_state": None}
        ps = status.get("print_stats")
        if isinstance(ps, dict) and isinstance(ps.get("state"), str):
            snap["print_state"] = ps["state"]
        for heater in HEATERS:
            obj = status.get(heater)
            if isinstance(obj, dict):
                snap[heater] = {
                    "present": True,
                    "temperature": num(obj.get("temperature")),
                    "target": num(obj.get("target")),
                    "power": num(obj.get("power")),
                }
            else:
                snap[heater] = {
                    "present": False, "temperature": None,
                    "target": None, "power": None,
                }
        for key, obj_name in (("chamber", "temperature_sensor chamber_temp"),
                              ("mcu_temp", "temperature_sensor mcu_temp")):
            obj = status.get(obj_name)
            if isinstance(obj, dict):
                snap[key] = {"present": True, "temperature": num(obj.get("temperature"))}
            else:
                snap[key] = {"present": False, "temperature": None}
        mcus: Dict[str, Dict[str, Any]] = {}
        for name, obj in status.items():
            if (name == "mcu" or name.startswith("mcu ")) and isinstance(obj, dict):
                mcus[name] = {
                    "bytes_invalid": num(obj.get("bytes_invalid")),
                    "bytes_retransmit": num(obj.get("bytes_retransmit")),
                }
        snap["mcus"] = mcus
        fans: Dict[str, Dict[str, Any]] = {}
        for name, fields in self.fan_objects.items():
            obj = status.get(name)
            if not isinstance(obj, dict):
                continue
            entry: Dict[str, Any] = {}
            for field in fields:
                if field in ("value", "speed", "target", "temperature", "rpm"):
                    entry[field] = num(obj.get(field))
                else:
                    value = obj.get(field)
                    entry[field] = value if isinstance(
                        value, (str, int, float, bool)) else None
            fans[name] = entry
        snap["fans"] = fans
        return snap

    async def _build_snapshot(self) -> Optional[Dict[str, Any]]:
        state = self.klippy_state()
        if state != "ready":
            return {
                "klippy_state": state, "print_state": None,
                "extruder": {"present": False, "temperature": None, "target": None, "power": None},
                "heater_bed": {"present": False, "temperature": None, "target": None, "power": None},
                "chamber": {"present": False, "temperature": None},
                "mcu_temp": {"present": False, "temperature": None},
                "mcus": {}, "fans": {},
            }
        if not self._objects_loaded:
            try:
                await self._refresh_objects()
            except Exception as exc:
                now = time.monotonic()
                self.last_error = f"get_object_list: {exc}"
                if now - self._query_fail_logged >= 30.0:
                    self._query_fail_logged = now
                    logging.info(f"k1os_safety: object list unavailable: {exc}")
                return None
        plan = self._query_plan()
        if not plan:
            return None
        try:
            status = await self.klippy_apis.query_objects(plan)
        except Exception as exc:
            now = time.monotonic()
            self.last_error = f"query_objects: {exc}"
            if now - self._query_fail_logged >= 30.0:
                self._query_fail_logged = now
                logging.info(f"k1os_safety: query failed: {exc}")
            return None
        if not isinstance(status, dict):
            return None
        return self._normalize(status)

    # ----- main tick -----------------------------------------------------

    async def _tick(self, now: Optional[float] = None,
                    snapshot: Optional[Dict[str, Any]] = None) -> None:
        now = time.monotonic() if now is None else float(now)
        self._reload_env()
        if snapshot is None:
            snapshot = await self._build_snapshot()
            if snapshot is None:
                return
        async with self._notify_lock:
            events = self.engine.evaluate(now, snapshot)
            self._current_snapshot = snapshot
            self.last_tick_mono = now
            self.last_tick_wall = time.time()
            self.last_error = ""
            await self._handle_events(events, now)

    # ----- notifications / actions ---------------------------------------

    async def _console(self, message: str, force: bool = False) -> bool:
        if not force and not self.settings["console"]:
            return False
        if not self.klippy_ready or self.klippy_shutdown:
            return False
        text = message if message.startswith("Datel OS:") else f"Datel OS: {message}"
        text = _gcode_str(text)
        if len(text) > 380:
            text = text[:377].rstrip() + "..."
        try:
            await self.klippy_apis.run_gcode(
                f'RESPOND TYPE=echo MSG="{text}"', None)
            return True
        except Exception as exc:
            logging.info(f"k1os_safety: console message failed: {exc}")
            return False

    async def _beep(self, level: str) -> None:
        if not self.settings["buzzer"]:
            return
        pattern = "error" if level == "critical" else "attention"
        try:
            proc = await asyncio.create_subprocess_exec(
                self.beep_cmd, pattern,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
        except FileNotFoundError:
            if not self._beep_missing_warned:
                self._beep_missing_warned = True
                logging.info(f"k1os_safety: buzzer command not found: {self.beep_cmd}")
            return
        except Exception as exc:
            logging.info(f"k1os_safety: buzzer failed: {exc}")
            return
        try:
            await asyncio.wait_for(proc.wait(), 5.0)
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass

    async def _attempt_emergency_stop(self) -> tuple:
        """Call Klipper's direct emergency_stop webhook, off the G-code queue."""
        try:
            await asyncio.wait_for(self.klippy_apis.emergency_stop(), timeout=5.0)
            return True, "emergency stop requested"
        except Exception as exc:
            return False, f"emergency stop failed: {exc}"

    async def _query_heater_state(self) -> Optional[Dict[str, Any]]:
        """Read the heater targets/power without waiting on the G-code mutex."""
        try:
            status = await asyncio.wait_for(
                self.klippy_apis.query_objects({
                    "extruder": ["target", "power"],
                    "heater_bed": ["target", "power"],
                }),
                timeout=2.0,
            )
        except Exception:
            return None
        return status if isinstance(status, dict) else None

    @staticmethod
    def _heaters_still_on(status: Optional[Dict[str, Any]]) -> bool:
        """True when a heater is still commanded on, or state is unknown."""
        if not isinstance(status, dict):
            return True
        seen = False
        for name in HEATERS:
            obj = status.get(name)
            if not isinstance(obj, dict):
                continue
            seen = True
            target = _finite(obj.get("target"))
            power = _finite(obj.get("power"))
            if ((target is not None and target > 0.0)
                    or (power is not None and power > 0.05)):
                return True
        return not seen

    async def _cancel_action_task(self, task: asyncio.Future) -> None:
        if not task.done():
            task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    async def _action_heaters_off(self) -> tuple:
        """Turn heaters off without letting a busy G-code queue delay it.

        TURN_OFF_HEATERS is ordinary G-code and can wait behind a long macro.
        Wait a short grace period for it; if it has not finished and heaters
        are still on (or Klipper cannot be queried), use the direct
        emergency_stop webhook, which responds even while G-code waits.
        """
        task = asyncio.ensure_future(
            self.klippy_apis.run_gcode("TURN_OFF_HEATERS"))
        try:
            grace = max(0.0, float(self.settings.get(
                "heaters_off_fallback_seconds", 3.0)))
        except (TypeError, ValueError):
            grace = 3.0
        done, _ = await asyncio.wait({task}, timeout=grace)
        if task in done:
            try:
                task.result()
                return True, "TURN_OFF_HEATERS sent"
            except Exception as exc:
                estop_ok, estop_detail = await self._attempt_emergency_stop()
                return estop_ok, (
                    f"TURN_OFF_HEATERS failed: {exc}; {estop_detail}")
        status = await self._query_heater_state()
        await self._cancel_action_task(task)
        if self._heaters_still_on(status):
            estop_ok, estop_detail = await self._attempt_emergency_stop()
            return estop_ok, (
                f"TURN_OFF_HEATERS not confirmed after {grace:g} s "
                f"(heaters still on or state unknown); {estop_detail}")
        return True, (
            f"heaters already off; TURN_OFF_HEATERS still queued after "
            f"{grace:g} s")

    async def _run_action(self, ev: Dict[str, Any], now: float) -> None:
        mode = str(ev.get("action", "none"))
        dry = bool(ev.get("dry_run", False))
        alerts = list(ev.get("alerts", []))
        wall = time.time()
        if dry:
            text = (f"SAFETY CRITICAL (dry run): would run {mode} for "
                    f"{', '.join(alerts)}")
            self._logger.write("error", text)
            self.last_action = {
                "action": mode, "dry_run": True, "ok": True, "at": wall,
                "alerts": alerts, "detail": "dry run: no G-code sent",
                "escalated": False,
            }
            await self._console(
                f"SAFETY critical (dry run): would run {mode}", force=True)
            return
        ok = False
        detail = ""
        escalated = False
        if mode == "heaters_off":
            ok, detail = await self._action_heaters_off()
            escalated = ok and "emergency stop" in detail
        elif mode == "emergency_stop":
            ok, detail = await self._attempt_emergency_stop()
        else:
            return
        self.action_count += 1
        self.last_action = {
            "action": mode, "dry_run": False, "ok": ok, "at": wall,
            "alerts": alerts, "detail": detail, "escalated": escalated,
        }
        if ok:
            self._logger.write(
                "error",
                f"SAFETY ACTION: {mode} executed for {', '.join(alerts)} ({detail})")
        else:
            self._logger.write(
                "error",
                f"SAFETY ACTION FAILED: {mode} for {', '.join(alerts)}: {detail}")
            self.engine.action_failed(now)
            self.last_error = detail
        await self._console(
            f"SAFETY critical action: {detail} ({', '.join(alerts)})",
            force=True)

    async def _handle_events(self, events: List[Dict[str, Any]],
                             now: float) -> None:
        if not events:
            return
        console_msgs: List[str] = []
        sound_level: Optional[str] = None

        def want_sound(level: str) -> None:
            nonlocal sound_level
            if sound_level is None or LEVEL_RANK[level] > LEVEL_RANK[sound_level]:
                sound_level = level

        for ev in events:
            typ = ev.get("type")
            if typ == "raised":
                level = ev["level"]
                msg = f"SAFETY {level.upper()}: {ev['message']}"
                self._logger.write("warning" if level == "warning" else "error", msg)
                console_msgs.append(msg)
                want_sound(level)
            elif typ == "escalated":
                msg = (f"SAFETY CRITICAL: {ev['message']} "
                       f"(escalated from {ev['prev_level']})")
                self._logger.write("error", msg)
                console_msgs.append(msg)
                want_sound("critical")
            elif typ == "deescalated":
                msg = (f"SAFETY WARNING: {ev['message']} "
                       f"(eased from {ev['prev_level']})")
                self._logger.write("warning", msg)
                console_msgs.append(msg)
                want_sound("warning")
            elif typ == "repeat":
                msg = f"SAFETY {ev['level'].upper()} (still active): {ev['message']}"
                self._logger.write(
                    "warning" if ev["level"] == "warning" else "error", msg)
                console_msgs.append(msg)
            elif typ == "cleared":
                msg = (f"SAFETY cleared {ev['id']} ({ev['prev_level']}): "
                       f"{ev['reason']}")
                self._logger.write("info", msg)
                console_msgs.append(msg)
            elif typ == "action":
                await self._run_action(ev, now)
            elif typ == "action_reset":
                self._logger.write(
                    "info", f"SAFETY critical latch cleared: {ev['reason']}")
            else:
                continue
        for msg in console_msgs[:6]:
            await self._console(msg)
        if len(console_msgs) > 6:
            await self._console(
                f"SAFETY: {len(console_msgs) - 6} more messages in safety.log",
                force=True)
        if sound_level is not None:
            await self._beep(sound_level)

    # ----- status / descriptions -----------------------------------------

    def _fan_status(self) -> Dict[str, Any]:
        snap = self._current_snapshot or {}
        fans = snap.get("fans") or {}
        commanded: Dict[str, Dict[str, Any]] = {}
        for name, fields in fans.items():
            if not isinstance(fields, dict):
                continue
            entry = dict(fields)
            rpm = _finite(entry.get("rpm"))
            entry["rpm"] = rpm
            entry["tach_available"] = rpm is not None
            entry["tach_reason"] = None if rpm is not None else TACH_UNAVAILABLE_REASON
            commanded[name] = entry
        return {
            "commanded": commanded,
            "note": "commanded duty/PWM plus per-fan rpm where Klipper reports "
                    "a tachometer value; no RPM is fabricated",
        }

    def _hints(self) -> List[str]:
        if not self.settings["fan_proxy_hints"]:
            return []
        alerts = self.engine.alerts
        if "chamber_high" not in alerts:
            return []
        fans = self._current_snapshot.get("fans") or {}
        speed: Optional[float] = None
        tf = fans.get("temperature_fan chamber_fan")
        if isinstance(tf, dict):
            speed = _finite(tf.get("speed"))
        if speed is None:
            op = fans.get("output_pin fan1")
            if isinstance(op, dict):
                speed = _finite(op.get("value"))
            elif "output_pin fan1" not in fans:
                # No fan telemetry at all: no hint rather than a guess.
                speed = None
        if speed is not None and speed <= 0.05:
            return [
                "chamber is hot while the chamber/exhaust fan is commanded off "
                "(fan1/chamber_fan); thermal hint only, not proof of a fan fault"
            ]
        return []

    def status(self) -> Dict[str, Any]:
        now = self.last_tick_mono if self.last_tick_mono is not None else time.monotonic()
        alerts = [a.as_dict(now) for a in self.engine.active_alerts()]
        level = self.engine.highest_level()
        enabled = bool(self.settings["enabled"])
        snap = self._current_snapshot or {}
        return {
            "version": VERSION,
            "enabled": enabled,
            "state": "disabled" if not enabled else level,
            "alert_level": level,
            "alerts": alerts,
            "latched": bool(self.engine.action_taken),
            "critical_action": self.settings["critical_action"],
            "dry_run": bool(self.settings["dry_run"]),
            "action_count": self.action_count,
            "last_action": self.last_action or None,
            "klippy": {
                "ready": self.klippy_ready,
                "shutdown": self.klippy_shutdown,
                "state": self.klippy_state(),
            },
            "print_state": snap.get("print_state"),
            "sensors": {
                "extruder": snap.get("extruder"),
                "heater_bed": snap.get("heater_bed"),
                "chamber": snap.get("chamber"),
                "mcu_temp": snap.get("mcu_temp"),
                "mcus": snap.get("mcus") or {},
            },
            "fans": self._fan_status(),
            "hints": self._hints(),
            "settings": {k: self.settings[k] for k in TUNABLES},
            "last_update": self.last_tick_wall,
            "last_error": self.last_error,
        }

    def describe_status(self) -> str:
        st = self.status()
        if not st["enabled"]:
            return "SAFETY: disabled (monitoring paused). SAFETY_ENABLE turns it on"
        level = st["alert_level"]
        parts = [f"SAFETY: {level.upper()}"]
        if not st["klippy"]["ready"]:
            parts.append(f"Klipper {st['klippy']['state']}")
        for alert in st["alerts"][:3]:
            parts.append(f"{alert['level'].upper()} {alert['id']}: {alert['message']}")
        if len(st["alerts"]) > 3:
            parts.append(f"+{len(st['alerts']) - 3} more (SAFETY_STATUS)")
        if st["latched"]:
            parts.append("critical latch active")
        if st["last_action"]:
            act = st["last_action"]
            tag = "dry-run" if act.get("dry_run") else ("ok" if act.get("ok") else "failed")
            parts.append(f"last action {act.get('action')} ({tag})")
        if level == "ok" and not st["latched"]:
            parts.append("no active warnings or alerts")
        parts.append(
            f"limits: chamber {self.settings['chamber_warn']:.0f}/"
            f"{self.settings['chamber_crit']:.0f} C, MCU {self.settings['mcu_warn']:.0f}/"
            f"{self.settings['mcu_crit']:.0f} C, action {self.settings['critical_action']}")
        return "; ".join(parts)

    def describe_fans(self) -> str:
        fi = self._fan_status()
        parts = []
        for name, fields in fi["commanded"].items():
            if "value" in fields and fields["value"] is not None:
                text = f"{name}={fields['value'] * 100:.0f}%"
            elif "speed" in fields and fields["speed"] is not None:
                text = f"{name}={fields['speed'] * 100:.0f}%"
                if fields.get("target") is not None and fields.get("target", 0) > 0:
                    text += f" (target {fields['target']:.0f} C)"
            else:
                text = name
            rpm = fields.get("rpm")
            if rpm is not None:
                text += f" rpm={rpm:.0f}"
            else:
                text += " rpm=unavailable"
            parts.append(text)
        cmds = ", ".join(parts) if parts else "no fan objects reported by Klipper"
        msg = f"FAN STATUS: commanded {cmds}"
        hints = self._hints()
        if hints:
            msg += " Hint: " + "; ".join(hints)
        return msg

    def describe_fan_health(self) -> str:
        fi = self._fan_status()
        measured = []
        unavailable = []
        for name, fields in fi["commanded"].items():
            rpm = fields.get("rpm")
            if rpm is not None:
                measured.append(f"{name}={rpm:.0f} rpm")
            else:
                unavailable.append(name)
        parts = ["FAN HEALTH:"]
        if measured:
            parts.append("measured " + ", ".join(measured))
        else:
            parts.append("no measured rpm reported by Klipper")
        if unavailable:
            parts.append("rpm unavailable for " + ", ".join(unavailable))
        parts.append("k1os_safety does not alert or act on fan rpm "
                     "(the separate _FAN_WATCH pauses a print when a watched fan stops)")
        hints = self._hints()
        if hints:
            parts.append("Hint: " + "; ".join(hints))
        else:
            parts.append("no thermal fan hints right now")
        return "; ".join(parts)

    # ----- HTTP endpoints / remote methods -------------------------------

    async def ack(self) -> Dict[str, Any]:
        async with self._notify_lock:
            now = time.monotonic()
            ids = self.engine.ack(now)
            if ids:
                msg = "SAFETY acknowledged: " + ", ".join(ids)
            else:
                msg = "SAFETY: no active warnings or alerts to acknowledge"
            self._logger.write("info", msg)
            await self._console(msg, force=True)
            return self.status()

    async def set_enabled(self, enabled: bool) -> Dict[str, Any]:
        async with self._notify_lock:
            persisted = await self._persist_updates({"enabled": bool(enabled)})
            self._reload_env()
            # Even if persistence failed, apply in memory for this session.
            if bool(self.settings["enabled"]) != bool(enabled):
                self.settings["enabled"] = bool(enabled)
                self.engine.settings = dict(self.settings)
            if not enabled:
                now = time.monotonic()
                events = self.engine.evaluate(now, self._current_snapshot)
                await self._handle_events(events, now)
            msg = ("SAFETY enabled" if enabled
                   else "SAFETY disabled (monitoring paused, no alerts or actions)")
            if not persisted:
                msg += " (not persisted: safety.env is not writable)"
            self._logger.write("info", msg)
            await self._console(msg, force=True)
            return self.status()

    async def remote_status(self, **kwargs: Any) -> None:
        try:
            await self._console(self.describe_status(), force=True)
        except Exception as exc:
            logging.info(f"k1os_safety: remote_status failed: {exc}")

    async def remote_ack(self, **kwargs: Any) -> None:
        try:
            await self.ack()
        except Exception as exc:
            logging.info(f"k1os_safety: remote_ack failed: {exc}")

    async def remote_enable(self, **kwargs: Any) -> None:
        try:
            await self.set_enabled(True)
        except Exception as exc:
            logging.info(f"k1os_safety: remote_enable failed: {exc}")

    async def remote_disable(self, **kwargs: Any) -> None:
        try:
            await self.set_enabled(False)
        except Exception as exc:
            logging.info(f"k1os_safety: remote_disable failed: {exc}")

    async def remote_fan_status(self, **kwargs: Any) -> None:
        try:
            await self._console(self.describe_fans(), force=True)
        except Exception as exc:
            logging.info(f"k1os_safety: remote_fan_status failed: {exc}")

    async def remote_fan_health(self, **kwargs: Any) -> None:
        try:
            await self._console(self.describe_fan_health(), force=True)
        except Exception as exc:
            logging.info(f"k1os_safety: remote_fan_health failed: {exc}")

    async def _handle_status(self, web_request: WebRequest) -> Dict[str, Any]:
        return self.status()

    async def _handle_fans(self, web_request: WebRequest) -> Dict[str, Any]:
        return self._fan_status()

    async def _handle_ack(self, web_request: WebRequest) -> Dict[str, Any]:
        return await self.ack()

    async def _handle_enable(self, web_request: WebRequest) -> Dict[str, Any]:
        return await self.set_enabled(True)

    async def _handle_disable(self, web_request: WebRequest) -> Dict[str, Any]:
        return await self.set_enabled(False)


def load_component(config: ConfigHelper) -> K1osSafety:
    return K1osSafety(config)
