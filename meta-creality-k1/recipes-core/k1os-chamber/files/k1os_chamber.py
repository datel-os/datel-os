# k1os_chamber: opt-in material-aware chamber and heat-soak profiles for
# Datel OS (K1C enclosure, passive heat from the bed and nozzle, rear
# chamber/exhaust fan on PC0 and chamber thermistor on main MCU PC5).
#
# Off by default. The enable state and selected material profile live in
# /usr/data/k1os/chamber.env; profiles live in
# /usr/share/k1os/chamber-profiles.json (read-only, shipped by the recipe).
# Nothing here changes a fan target or waits unless the feature is enabled.
#
# Remote methods (Klipper action_call_remote_method, see chamber.cfg):
#   k1os_chamber_status, k1os_chamber_enable, k1os_chamber_disable,
#   k1os_chamber_profile, k1os_chamber_vent, k1os_chamber_prepare,
#   k1os_chamber_soak_begin, k1os_chamber_soak_end
# HTTP endpoints:
#   GET  /server/k1os/chamber/status
#   GET  /server/k1os/chamber/profiles
#   POST /server/k1os/chamber/enable   {"profile": "ABS"} (optional)
#   POST /server/k1os/chamber/disable
#   POST /server/k1os/chamber/profile  {"name": "ABS"}
#   POST /server/k1os/chamber/vent     {"target": 30} (optional)
#
# Fan policy: the stock [temperature_fan chamber_fan] stays the only owner
# of PC0 (fan1 is never written here). A profile with fan_policy "exhaust"
# sets its fan_target_c so the fan runs above a cool target; "hold" sets a
# higher target so the fan stays off while the chamber warms and only
# exhausts above it. The target found before the first change is saved and
# restored on disable.
#
# Heat soak: the Klipper macro waits with TEMPERATURE_WAIT ... ALLOW_CANCEL=1
# while a task here watches the chamber for the profile's limit and a
# timeout, and calls HEATER_INTERRUPT to end the wait. HEATER_INTERRUPT is
# the one G-code Klipper accepts while a wait holds the G-code mutex.
#
# MIT License, part of Datel OS.
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import shlex
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from ..common import WebRequest
    from ..confighelper import ConfigHelper
    from .klippy_apis import KlippyAPI

NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
PROFILE_RE = re.compile(r"^[A-Z][A-Z0-9+_-]{0,23}$")
ENV_KEYS = ("enabled", "profile", "fan_baseline", "fan_applied")
SOAK_POLL_S = 1.0
SOAK_MIN_S = 0.1
SOAK_MAX_S = 3600.0
DEFAULT_PROFILES_FILE = "/usr/share/k1os/chamber-profiles.json"
DEFAULT_ENV_FILE = "/usr/data/k1os/chamber.env"
DEFAULT_PROFILE = "PLA"


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _safe_float(value: Any) -> Optional[float]:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _gcode_str(text: Any) -> str:
    """One line safe inside RESPOND MSG=\"...\"."""
    return re.sub(r"[\r\n\"]", " ", str(text)).strip()


def _fmt_num(value: Any) -> str:
    num = _safe_float(value)
    if num is None:
        return "?"
    if abs(num - round(num)) < 1e-6:
        return str(int(round(num)))
    return ("%.1f" % num).rstrip("0").rstrip(".")


def _lit_num(value: Any) -> str:
    num = _safe_float(value)
    if num is None:
        num = 0.0
    return repr(float(num))


def _lit_value(value: Any) -> str:
    """Compact Python literal for SET_GCODE_VARIABLE (no spaces: shlex-safe)."""
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        if any(ch in value for ch in ("\n", "\r")):
            raise ValueError("unsupported character in macro variable string")
        return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
    if isinstance(value, dict):
        return "{" + ",".join(
            f"{_lit_value(str(k))}:{_lit_value(v)}" for k, v in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_lit_value(v) for v in value) + "]"
    raise ValueError(f"unsupported macro variable type: {type(value).__name__}")


def _gv_literal(value: Any) -> str:
    """A dict/list literal for SET_GCODE_VARIABLE that survives shlex.

    The literal must not contain whitespace or double quotes; wrapping it in
    double quotes leaves the single-quoted Python strings intact after shlex.
    """
    literal = _lit_value(value)
    if any(ch in literal for ch in (" ", '"', "\n", "\r")):
        raise ValueError("unsupported character in macro variable literal")
    return '"' + literal + '"'


def _gv_string(value: str) -> str:
    """A string literal for SET_GCODE_VARIABLE that survives Klipper parsing.

    Klipper runs extended commands (SET_GCODE_VARIABLE among them) through
    shlex in posix mode before ast.literal_eval, so VALUE="ABS" would reach
    literal_eval as ABS and be rejected. The Klipper idiom VALUE="'ABS'"
    (single quotes inside double quotes) leaves the single-quoted literal
    after shlex, and keeps lower-case names intact.
    """
    text = str(value)
    if any(ch in text for ch in ("'", '"', "\n", "\r")):
        raise ValueError("unsupported character in macro variable string")
    return '"' + "'" + text + "'" + '"'


def _read_env(path: str) -> Dict[str, str]:
    env: Dict[str, str] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return env
    for line in lines:
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, _, val = text.partition("=")
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        try:
            parts = shlex.split(val, posix=True)
        except ValueError:
            parts = [val.strip()]
        env[key] = " ".join(parts)
    return env


def _write_env(path: str, updates: Dict[str, Optional[str]]) -> None:
    """Set or remove keys in an env file, keeping every other line."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        lines = []
    if not lines:
        lines = ["# k1os-chamber settings (managed by k1os_chamber / k1os-chamber)"]
    pending = dict(updates)
    out: List[str] = []
    for line in lines:
        match = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)=", line)
        if match and match.group(1) in pending:
            val = pending.pop(match.group(1))
            if val is not None:
                out.append(f"{match.group(1)}={val}")
            continue
        out.append(line)
    for key, val in pending.items():
        if val is not None:
            out.append(f"{key}={val}")
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(out) + "\n")
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, path)


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} must be a number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{what} must be a finite number")
    return num


def _range(value: Any, what: str, upper: float) -> List[float]:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"{what} must be a two-number list [min, max]")
    low = _number(value[0], what)
    high = _number(value[1], what)
    if low < 0 or low > high or high > upper:
        raise ValueError(f"{what} must satisfy 0 <= min <= max <= {upper:g}")
    return [low, high]


def validate_profiles(data: Any) -> Tuple[str, Dict[str, str], Dict[str, Dict[str, Any]]]:
    """Check the shipped profile JSON; returns (default, aliases, profiles)."""
    if not isinstance(data, dict):
        raise ValueError("profiles file must contain a JSON object")
    raw_profiles = data.get("profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        raise ValueError("profiles must be a non-empty object")
    profiles: Dict[str, Dict[str, Any]] = {}
    for raw_name, raw in raw_profiles.items():
        if not isinstance(raw_name, str):
            raise ValueError("profile names must be strings")
        name = raw_name.strip().upper()
        if name != raw_name or not PROFILE_RE.match(name):
            raise ValueError(f"invalid profile name: {raw_name!r}")
        if not isinstance(raw, dict):
            raise ValueError(f"profile {name} must be an object")
        for key in ("label", "notes"):
            if not isinstance(raw.get(key), str) or not raw[key].strip():
                raise ValueError(f"profile {name}: {key} must be a non-empty string")
        chamber_target = _number(raw.get("chamber_target_c"), f"{name}.chamber_target_c")
        chamber_min = _number(raw.get("chamber_min_c"), f"{name}.chamber_min_c")
        chamber_max = _number(raw.get("chamber_max_c"), f"{name}.chamber_max_c")
        soak_target = _number(raw.get("soak_target_c"), f"{name}.soak_target_c")
        soak_timeout = _number(raw.get("soak_timeout_min"), f"{name}.soak_timeout_min")
        fan_target = _number(raw.get("fan_target_c"), f"{name}.fan_target_c")
        if not (0.0 <= chamber_min <= chamber_target <= chamber_max <= 80.0):
            raise ValueError(
                f"profile {name}: need 0 <= chamber_min_c <= chamber_target_c "
                "<= chamber_max_c <= 80")
        if not (0.0 <= soak_target <= chamber_max <= 80.0):
            raise ValueError(f"profile {name}: soak_target_c must be 0..chamber_max_c")
        if soak_target > 0 and soak_timeout <= 0:
            raise ValueError(f"profile {name}: soak_target_c needs soak_timeout_min > 0")
        if soak_target == 0 and soak_timeout < 0:
            raise ValueError(f"profile {name}: soak_timeout_min cannot be negative")
        if not (0.0 <= fan_target <= 80.0):
            raise ValueError(f"profile {name}: fan_target_c must be 0..80 C")
        policy = raw.get("fan_policy")
        if policy not in ("exhaust", "hold"):
            raise ValueError(f"profile {name}: fan_policy must be exhaust or hold")
        if policy == "hold" and soak_target > 0 and fan_target < soak_target:
            raise ValueError(
                f"profile {name}: a hold fan_target_c below soak_target_c would fight the soak")
        bed = _range(raw.get("bed_temp_range_c"), f"{name}.bed_temp_range_c", 130.0)
        nozzle = _range(raw.get("nozzle_temp_range_c"), f"{name}.nozzle_temp_range_c", 350.0)
        profiles[name] = {
            "label": raw["label"].strip(),
            "notes": raw["notes"].strip(),
            "chamber_target_c": chamber_target,
            "chamber_min_c": chamber_min,
            "chamber_max_c": chamber_max,
            "soak_target_c": soak_target,
            "soak_timeout_min": soak_timeout,
            "fan_policy": policy,
            "fan_target_c": fan_target,
            "bed_temp_range_c": bed,
            "nozzle_temp_range_c": nozzle,
        }
    aliases: Dict[str, str] = {}
    raw_aliases = data.get("aliases", {})
    if not isinstance(raw_aliases, dict):
        raise ValueError("aliases must be an object")
    for raw_alias, raw_target in raw_aliases.items():
        if not isinstance(raw_alias, str) or not isinstance(raw_target, str):
            raise ValueError("aliases must map names to names")
        alias = raw_alias.strip().upper()
        target = raw_target.strip().upper()
        if not PROFILE_RE.match(alias):
            raise ValueError(f"invalid profile alias: {raw_alias!r}")
        if target not in profiles:
            raise ValueError(f"alias {alias} points at unknown profile {target}")
        if alias in profiles and alias != target:
            raise ValueError(f"alias {alias} conflicts with a profile")
        aliases[alias] = target
    default = str(data.get("default") or next(iter(profiles))).strip().upper()
    if default not in profiles:
        raise ValueError(f"default profile {default} is not defined")
    return default, aliases, profiles


def load_profiles_file(path: str) -> Tuple[str, Dict[str, str], Dict[str, Dict[str, Any]]]:
    with open(path, encoding="utf-8") as fh:
        return validate_profiles(json.load(fh))


def resolve_profile(name: Any, profiles: Dict[str, Any], aliases: Dict[str, str]) -> str:
    if not isinstance(name, str):
        raise ValueError("profile name must be text")
    key = name.strip().upper()
    if not key or len(key) > 24 or not PROFILE_RE.match(key):
        raise ValueError(f"unknown profile: {str(name)[:32]!r}")
    key = aliases.get(key, key)
    if key not in profiles:
        raise ValueError(
            f"unknown profile: {str(name)[:32]!r} (use {', '.join(sorted(profiles))})")
    return key


def _fmt_env_float(value: Optional[float]) -> Optional[str]:
    if value is None:
        return None
    return f"{float(value):g}"


class K1osChamber:
    def __init__(self, config: ConfigHelper) -> None:
        self.server = config.get_server()
        self.eventloop = self.server.get_event_loop()
        self.env_file: str = str(config.get("env_file", DEFAULT_ENV_FILE))
        self.profiles_file: str = str(config.get("profiles_file", DEFAULT_PROFILES_FILE))
        fan = str(config.get("fan_section", "chamber_fan")).strip()
        sensor = str(config.get("sensor_section", "chamber_temp")).strip()
        self.fan_section = fan if NAME_RE.match(fan) else "chamber_fan"
        self.sensor_section = sensor if NAME_RE.match(sensor) else "chamber_temp"
        self.fan_obj = f"temperature_fan {self.fan_section}"
        self.sensor_obj = f"temperature_sensor {self.sensor_section}"
        self.config_enabled = bool(config.getboolean("enabled", False))
        max_target = _safe_float(config.getfloat("fan_target_max", 60.0))
        self.fan_target_max = max_target if max_target is not None and 0.0 < max_target <= 120.0 else 60.0
        vent_default = _safe_float(config.getfloat("vent_target", 30.0))
        if vent_default is None or not (0.0 <= vent_default <= self.fan_target_max):
            vent_default = min(30.0, self.fan_target_max)
        self.vent_target_default = vent_default
        self.klippy_apis: KlippyAPI = self.server.lookup_component("klippy_apis")

        self.profiles: Dict[str, Dict[str, Any]] = {}
        self.aliases: Dict[str, str] = {}
        self.default_profile = DEFAULT_PROFILE
        self.profiles_error: Optional[str] = None
        try:
            self.default_profile, self.aliases, self.profiles = load_profiles_file(self.profiles_file)
        except Exception as exc:
            self.profiles_error = str(exc)
            logging.warning(f"k1os_chamber: profiles file {self.profiles_file}: {exc}")
            self.profiles = {}
            self.aliases = {}
            self.default_profile = DEFAULT_PROFILE

        self.enabled = False
        self.profile = self.default_profile
        self.fan_ok = False
        self._baseline: Optional[float] = None
        self._applied: Optional[float] = None
        self.last_error: Optional[str] = None
        self._load_state_from_env()

        self.klippy_ready = False
        self.sensor_present = False
        self.fan_present = False
        self.available = False
        self.live: Dict[str, Optional[float]] = {
            "chamber": None,
            "fan_temp": None,
            "fan_target": None,
            "fan_speed": None,
            "bed_temp": None,
            "bed_target": None,
        }
        self._lock = asyncio.Lock()
        self._vars_warned = False
        self._soak: Optional[Dict[str, Any]] = None
        self._soak_task: Optional[asyncio.Task] = None
        self._soak_gen = 0

        for name, callback in (
            ("k1os_chamber_status", self.remote_status),
            ("k1os_chamber_enable", self.remote_enable),
            ("k1os_chamber_disable", self.remote_disable),
            ("k1os_chamber_profile", self.remote_profile),
            ("k1os_chamber_vent", self.remote_vent),
            ("k1os_chamber_prepare", self.remote_prepare),
            ("k1os_chamber_print_start", self.remote_print_start),
            ("k1os_chamber_soak_begin", self.remote_soak_begin),
            ("k1os_chamber_soak_end", self.remote_soak_end),
        ):
            self.server.register_remote_method(name, callback)
        self.server.register_endpoint(
            "/server/k1os/chamber/status", ["GET"], self._handle_status)
        self.server.register_endpoint(
            "/server/k1os/chamber/profiles", ["GET"], self._handle_profiles)
        self.server.register_endpoint(
            "/server/k1os/chamber/enable", ["POST"], self._handle_enable)
        self.server.register_endpoint(
            "/server/k1os/chamber/disable", ["POST"], self._handle_disable)
        self.server.register_endpoint(
            "/server/k1os/chamber/profile", ["POST"], self._handle_profile)
        self.server.register_endpoint(
            "/server/k1os/chamber/vent", ["POST"], self._handle_vent)
        self.server.register_event_handler("server:klippy_ready", self._on_klippy_ready)
        self.server.register_event_handler("server:klippy_disconnect", self._on_klippy_disconnect)

    # ----- state and persistence -----------------------------------------

    def _load_state_from_env(self) -> None:
        env = _read_env(self.env_file)
        if "enabled" in env:
            self.enabled = _truthy(env.get("enabled"))
        else:
            self.enabled = self.config_enabled
        name = env.get("profile", "").strip()
        if name and self.profiles:
            try:
                self.profile = resolve_profile(name, self.profiles, self.aliases)
            except ValueError:
                self.profile = self.default_profile
        else:
            self.profile = self.default_profile
        # fan_baseline/fan_applied may also be left by a CLI disable while
        # Moonraker was down: klippy_ready restores the fan target then.
        self._baseline = _safe_float(env.get("fan_baseline"))
        self._applied = _safe_float(env.get("fan_applied"))

    def _persist(self) -> None:
        _write_env(self.env_file, {
            "enabled": "1" if self.enabled else "0",
            "profile": self.profile,
            "fan_baseline": _fmt_env_float(self._baseline),
            "fan_applied": _fmt_env_float(self._applied),
        })

    def _current_profile(self) -> Optional[Dict[str, Any]]:
        return self.profiles.get(self.profile)

    def _require_profile(self) -> Dict[str, Any]:
        profile = self.profiles.get(self.profile)
        if profile is None:
            reason = self.profiles_error or "profile not found"
            raise self.server.error(f"chamber profiles are not loaded: {reason}", 500)
        return profile

    def _policy_fan_target(self, profile: Dict[str, Any]) -> float:
        target = float(profile["fan_target_c"])
        return min(max(target, 0.0), self.fan_target_max)

    def _parse_target(self, value: Any, what: str = "target") -> float:
        raw = str(value).strip()
        try:
            target = float(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{what} must be a number in degrees C") from None
        if not math.isfinite(target) or target < 0.0 or target > self.fan_target_max:
            raise ValueError(f"{what} must be between 0 and {self.fan_target_max:g} C")
        return round(target, 2)

    # ----- Klipper side ----------------------------------------------------

    async def _on_klippy_ready(self) -> None:
        self.klippy_ready = True
        self._vars_warned = False
        objects = set()
        try:
            objects = set(await self.klippy_apis.get_object_list())
        except Exception as exc:
            logging.warning(f"k1os_chamber: could not list Klipper objects: {exc}")
        self.sensor_present = self.sensor_obj in objects
        self.fan_present = self.fan_obj in objects
        self.available = self.sensor_present and self.fan_present
        subscriptions: Dict[str, Optional[List[str]]] = {}
        if self.sensor_present:
            subscriptions[self.sensor_obj] = ["temperature"]
        if self.fan_present:
            subscriptions[self.fan_obj] = ["temperature", "target", "speed"]
        if "heater_bed" in objects:
            subscriptions["heater_bed"] = ["temperature", "target"]
        if subscriptions:
            try:
                status = await self.klippy_apis.subscribe_objects(
                    subscriptions, self._on_status)
                if isinstance(status, dict):
                    self._on_status(status)
            except Exception as exc:
                logging.warning(f"k1os_chamber: could not subscribe to Klipper status: {exc}")
        async with self._lock:
            if self.enabled:
                if self.available:
                    try:
                        await self._apply_policy_locked()
                    except Exception as exc:
                        self.fan_ok = False
                        self.last_error = f"chamber fan policy failed: {exc}"
                        logging.warning(f"k1os_chamber: {self.last_error}")
                await self._sync_macro_vars_locked()
            elif (self._baseline is not None and self._applied is not None
                  and self.fan_present):
                # A CLI disable while Moonraker was down leaves the restore
                # for the next start.
                try:
                    await self._restore_baseline_locked()
                    self._persist()
                except Exception as exc:
                    logging.warning(f"k1os_chamber: pending fan target restore failed: {exc}")

    def _on_klippy_disconnect(self) -> None:
        self.klippy_ready = False
        self.sensor_present = False
        self.fan_present = False
        self.available = False
        for key in self.live:
            self.live[key] = None
        if self._soak and self._soak.get("active"):
            self._soak["active"] = False
            self._soak["reason"] = "disconnected"
            self._soak["ended_at"] = time.time()
        self._cancel_soak_task()

    def _on_status(self, status: Dict[str, Any], eventtime: float = 0.0) -> None:
        if not isinstance(status, dict):
            return
        sensor = status.get(self.sensor_obj)
        if isinstance(sensor, dict):
            temp = _safe_float(sensor.get("temperature"))
            if temp is not None:
                self.live["chamber"] = temp
        fan = status.get(self.fan_obj)
        if isinstance(fan, dict):
            temp = _safe_float(fan.get("temperature"))
            if temp is not None:
                self.live["fan_temp"] = temp
            target = _safe_float(fan.get("target"))
            if target is not None:
                self.live["fan_target"] = target
            speed = _safe_float(fan.get("speed"))
            if speed is not None:
                self.live["fan_speed"] = speed
        bed = status.get("heater_bed")
        if isinstance(bed, dict):
            temp = _safe_float(bed.get("temperature"))
            if temp is not None:
                self.live["bed_temp"] = temp
            target = _safe_float(bed.get("target"))
            if target is not None:
                self.live["bed_target"] = target

    async def _query_fan_state_locked(self) -> Dict[str, Any]:
        result = await self.klippy_apis.query_objects(
            {self.fan_obj: ["temperature", "target", "speed"]})
        state: Dict[str, Any] = {}
        if isinstance(result, dict) and isinstance(result.get(self.fan_obj), dict):
            state = result[self.fan_obj]
        if state:
            self._on_status({self.fan_obj: state})
        return state

    async def _query_fan_target_locked(self) -> Optional[float]:
        state = await self._query_fan_state_locked()
        return _safe_float(state.get("target"))

    async def _set_fan_target_locked(self, target: float) -> None:
        value = float(target)
        if not math.isfinite(value):
            raise ValueError("fan target is not a finite number")
        # Keep the command independent of any user text: only numbers and a
        # validated section name reach this string.
        cmd = (f"SET_TEMPERATURE_FAN_TARGET TEMPERATURE_FAN={self.fan_section} "
               f"TARGET={value:g}")
        await self.klippy_apis.run_gcode(cmd, None)

    def _reconcile_baseline_locked(self, current: Optional[float]) -> None:
        """Keep the saved baseline across restarts, adopt a changed config."""
        if current is None:
            return
        if self._baseline is None:
            self._baseline = current
            self._applied = None
            return
        same_as_baseline = abs(current - self._baseline) < 0.05
        same_as_applied = (self._applied is not None
                           and abs(current - self._applied) < 0.05)
        # _KCHAMBER_START applies the profile's fan target directly in
        # Klipper so it takes effect during the start macro; recognise any
        # shipped profile target as ours as well.
        same_as_policy = any(
            abs(current - self._policy_fan_target(profile)) < 0.05
            for profile in self.profiles.values())
        if same_as_baseline or same_as_applied or same_as_policy:
            return
        # The target was changed by the user outside this feature: adopt it
        # as the baseline to return to.
        self._baseline = current
        self._applied = None

    async def _apply_policy_locked(self) -> None:
        if not self.enabled or not self.fan_present:
            return
        profile = self._require_profile()
        target = self._policy_fan_target(profile)
        current = await self._query_fan_target_locked()
        if current is None:
            raise RuntimeError("Klipper does not report the chamber fan target")
        self._reconcile_baseline_locked(current)
        if self._baseline is None:
            self._baseline = current
        if abs(current - target) >= 0.01:
            await self._set_fan_target_locked(target)
        self._applied = target
        self.fan_ok = True
        self.live["fan_target"] = target
        self.last_error = None
        self._persist()

    async def _restore_baseline_locked(self) -> bool:
        baseline, applied = self._baseline, self._applied
        if baseline is None or applied is None:
            self._baseline = None
            self._applied = None
            return True
        if not self.fan_present:
            self._baseline = None
            self._applied = None
            return True
        current: Optional[float] = None
        try:
            current = await self._query_fan_target_locked()
        except Exception as exc:
            logging.warning(f"k1os_chamber: could not read chamber fan target: {exc}")
        if current is None or abs(current - baseline) >= 0.01:
            try:
                await self._set_fan_target_locked(baseline)
            except Exception as exc:
                self.last_error = f"restoring chamber fan target failed: {exc}"
                logging.warning(f"k1os_chamber: {self.last_error}")
                return False
            self.live["fan_target"] = baseline
        self._baseline = None
        self._applied = None
        return True

    async def _interrupt_wait(self) -> None:
        try:
            # Must contain INTERRUPT: Klipper runs this without the G-code
            # mutex that a blocking TEMPERATURE_WAIT holds.
            await self.klippy_apis.run_gcode("HEATER_INTERRUPT", None)
        except Exception as exc:
            logging.warning(f"k1os_chamber: HEATER_INTERRUPT failed: {exc}")

    def _macro_profile_table(self) -> Dict[str, Dict[str, Any]]:
        table: Dict[str, Dict[str, Any]] = {}
        for name, prof in sorted(self.profiles.items()):
            soak_max = _safe_float(prof.get("chamber_max_c"))
            if soak_max is None:
                soak_max = 40.0
            soak_timeout = _safe_float(prof.get("soak_timeout_min"))
            if soak_timeout is None:
                soak_timeout = 0.0
            fan_target = _safe_float(prof.get("fan_target_c"))
            if fan_target is None:
                fan_target = self.vent_target_default
            fan_target = min(max(fan_target, 0.0), self.fan_target_max)
            chamber_target = _safe_float(prof.get("chamber_target_c"))
            if chamber_target is None:
                chamber_target = 30.0
            soak_target = _safe_float(prof.get("soak_target_c"))
            if soak_target is None:
                soak_target = 0.0
            table[name] = {
                "chamber_target_c": float(chamber_target),
                "chamber_max_c": float(soak_max),
                "fan_policy": str(prof.get("fan_policy", "exhaust")),
                "fan_target_c": float(fan_target),
                "soak_target_c": float(soak_target),
                "soak_timeout_min": float(soak_timeout),
            }
        return table

    async def _sync_macro_vars_locked(self) -> bool:
        if not self.klippy_ready:
            return False
        profile = self._current_profile() or {}
        soak_max = _safe_float(profile.get("chamber_max_c"))
        if soak_max is None:
            soak_max = 40.0
        soak_timeout = _safe_float(profile.get("soak_timeout_min"))
        if soak_timeout is None:
            soak_timeout = 0.0
        fan_target = _safe_float(profile.get("fan_target_c"))
        if fan_target is None:
            fan_target = self.vent_target_default
        fan_target = min(max(fan_target, 0.0), self.fan_target_max)
        try:
            values = [
                ("enabled", "True" if self.enabled else "False"),
                ("available", "True" if self.available else "False"),
                ("fan_ok", "True" if self.fan_ok else "False"),
                ("profile", _gv_string(self.profile)),
                # full Klipper object name: TEMPERATURE_WAIT takes the config
                # section name ("temperature_sensor chamber_temp"), which
                # needs quoting in G-code because it contains a space.
                ("sensor_name", _gv_string(self.sensor_obj)),
                ("fan_name", _gv_string(self.fan_section)),
                ("chamber_target_c", _lit_num(profile.get("chamber_target_c", 30.0))),
                ("chamber_max_c", _lit_num(soak_max)),
                ("fan_policy", _gv_string(str(profile.get("fan_policy", "exhaust")))),
                ("fan_target_c", _lit_num(fan_target)),
                ("soak_target_c", _lit_num(profile.get("soak_target_c", 0.0))),
                ("soak_max_c", _lit_num(soak_max)),
                ("soak_timeout_s", _lit_num(soak_timeout * 60.0)),
                ("profiles", _gv_literal(self._macro_profile_table())),
                ("aliases", _gv_literal(self.aliases)),
            ]
        except ValueError as exc:
            if not self._vars_warned:
                self._vars_warned = True
                logging.warning(f"k1os_chamber: could not build macro variables: {exc}")
            return False
        script = "\n".join(
            f"SET_GCODE_VARIABLE MACRO=_KCHAMBER VARIABLE={key} VALUE={value}"
            for key, value in values)
        try:
            await self.klippy_apis.run_gcode(script, None)
            return True
        except Exception as exc:
            if not self._vars_warned:
                self._vars_warned = True
                logging.warning(
                    "k1os_chamber: could not sync _KCHAMBER variables "
                    f"(is chamber.cfg included in k1os_kalico.cfg?): {exc}")
            return False

    # ----- console ---------------------------------------------------------

    async def _console_lines(self, lines: Any) -> None:
        if isinstance(lines, str):
            lines = [lines]
        safe = [_gcode_str(line) for line in lines if str(line).strip()]
        if not safe:
            return
        if not self.klippy_ready:
            for line in safe:
                logging.info(f"k1os_chamber: {line}")
            return
        script = "\n".join(f'RESPOND TYPE=echo MSG="{line}"' for line in safe)
        try:
            await self.klippy_apis.run_gcode(script, None)
        except Exception:
            for line in safe:
                logging.info(f"k1os_chamber: {line}")

    # ----- operations ------------------------------------------------------

    async def enable(self, profile: Optional[Any] = None) -> Dict[str, Any]:
        async with self._lock:
            if not self.profiles:
                self._require_profile()  # raises the server error with the reason
            new_profile = self.profile
            if profile is not None and str(profile).strip():
                try:
                    new_profile = resolve_profile(profile, self.profiles, self.aliases)
                except ValueError as exc:
                    raise self.server.error(str(exc), 400)
            self.enabled = True
            self.profile = new_profile
            self._persist()
            if self.klippy_ready:
                if self.available:
                    try:
                        await self._apply_policy_locked()
                    except Exception as exc:
                        self.fan_ok = False
                        self.last_error = f"chamber fan policy failed: {exc}"
                        logging.warning(f"k1os_chamber: {self.last_error}")
                await self._sync_macro_vars_locked()
            return self.status()

    async def disable(self) -> Dict[str, Any]:
        async with self._lock:
            soak_active = bool(self._soak and self._soak.get("active"))
            if (not self.enabled and not soak_active
                    and self._baseline is None and self._applied is None):
                return self.status()
            self.enabled = False
            self.fan_ok = False
            if soak_active:
                await self._cancel_soak_locked("disabled", interrupt=True)
            else:
                self._cancel_soak_task()
            restore_ok = True
            if self._baseline is not None or self._applied is not None:
                restore_ok = await self._restore_baseline_locked()
            if restore_ok:
                self._baseline = None
                self._applied = None
                self.last_error = None
            self._persist()
            if self.klippy_ready:
                await self._sync_macro_vars_locked()
            return self.status()

    async def set_profile(self, name: Any) -> Dict[str, Any]:
        async with self._lock:
            if not self.profiles:
                self._require_profile()
            try:
                new_profile = resolve_profile(name, self.profiles, self.aliases)
            except ValueError as exc:
                raise self.server.error(str(exc), 400)
            self.profile = new_profile
            self._persist()
            if self.klippy_ready and self.enabled:
                if self.available:
                    try:
                        await self._apply_policy_locked()
                    except Exception as exc:
                        self.fan_ok = False
                        self.last_error = f"chamber fan policy failed: {exc}"
                        logging.warning(f"k1os_chamber: {self.last_error}")
                await self._sync_macro_vars_locked()
            return self.status()

    async def vent(self, target: Optional[Any] = None) -> Dict[str, Any]:
        async with self._lock:
            if not self.enabled:
                raise self.server.error(
                    "chamber profiles are off; enable first with CHAMBER_ENABLE or "
                    "k1os-chamber enable", 409)
            if not self.klippy_ready:
                raise self.server.error("Klipper is not ready", 503)
            if not self.fan_present:
                raise self.server.error("chamber fan is not available on this printer", 409)
            if target is None or (isinstance(target, str) and not target.strip()):
                value = self.vent_target_default
            else:
                try:
                    value = self._parse_target(target)
                except ValueError as exc:
                    raise self.server.error(str(exc), 400)
            try:
                current = await self._query_fan_target_locked()
                if current is None:
                    raise RuntimeError("Klipper does not report the chamber fan target")
                if self._baseline is None:
                    self._baseline = current
                await self._set_fan_target_locked(value)
                self._applied = value
                self.live["fan_target"] = value
                self.last_error = None
                self._persist()
            except Exception as exc:
                self.last_error = f"chamber vent failed: {exc}"
                logging.warning(f"k1os_chamber: {self.last_error}")
                raise self.server.error(self.last_error, 502)
            return self.status()

    async def prepare(self) -> Dict[str, Any]:
        async with self._lock:
            if not self.enabled or not self.available:
                return self.status()
            try:
                await self._apply_policy_locked()
            except Exception as exc:
                self.fan_ok = False
                self.last_error = f"chamber fan policy failed: {exc}"
                logging.warning(f"k1os_chamber: {self.last_error}")
            if self.klippy_ready:
                await self._sync_macro_vars_locked()
            return self.status()

    async def print_start(self, material: Optional[Any] = None,
                          applied: Any = False) -> Dict[str, Any]:
        """Record the profile chosen by _KCHAMBER_START for a print start.

        With applied=True the Klipper macro already selected the profile in
        its own variables and applied the fan target before homing, so the
        component only updates/persists its choice and applied target; it must
        not queue SET_GCODE_VARIABLE or fan commands behind START_PRINT.
        """
        local_applied = _truthy(applied)
        async with self._lock:
            if not self.enabled:
                return self.status()
            requested = str(material).strip() if material is not None else ""
            if requested:
                try:
                    new_profile = resolve_profile(requested, self.profiles, self.aliases)
                except ValueError as exc:
                    self.last_error = f"print start material not recognised: {exc}"
                    logging.warning(f"k1os_chamber: {self.last_error}")
                    return self.status()
                if new_profile != self.profile:
                    self.profile = new_profile
                    self._persist()
                    logging.info(
                        f"k1os_chamber: print start material {requested!r} selected "
                        f"profile {new_profile}")
            if not self.available:
                if self.klippy_ready and not local_applied:
                    await self._sync_macro_vars_locked()
                return self.status()
            if local_applied:
                target = self._policy_fan_target(self._require_profile())
                self._applied = target
                self.live["fan_target"] = target
                self.fan_ok = True
                self.last_error = None
                self._persist()
                return self.status()
            try:
                await self._apply_policy_locked()
            except Exception as exc:
                self.fan_ok = False
                self.last_error = f"chamber fan policy failed: {exc}"
                logging.warning(f"k1os_chamber: {self.last_error}")
            if self.klippy_ready:
                await self._sync_macro_vars_locked()
            return self.status()

    # ----- heat soak -------------------------------------------------------

    def _cancel_soak_task(self) -> None:
        self._soak_gen += 1
        task, self._soak_task = self._soak_task, None
        if task is not None and not task.done():
            task.cancel()

    async def _cancel_soak_locked(self, reason: str, interrupt: bool) -> None:
        soak = self._soak
        active = bool(soak and soak.get("active"))
        self._cancel_soak_task()
        if soak is not None and active:
            soak["active"] = False
            soak["reason"] = reason
            soak["ended_at"] = time.time()
            soak["last_temp"] = self.live.get("chamber")
            if interrupt:
                await self._interrupt_wait()

    def soak_begin(self, target: Optional[Any] = None,
                   timeout_s: Optional[Any] = None) -> Dict[str, Any]:
        """Start the soak guard (synchronous so it never waits on G-code)."""
        if not self.enabled:
            raise ValueError("chamber profiles are off")
        if not self.available:
            raise ValueError("chamber fan or sensor is not available on this printer")
        profile = self._require_profile()
        if target is None or (isinstance(target, str) and not target.strip()):
            wanted = float(profile["soak_target_c"])
        else:
            try:
                wanted = float(str(target).strip())
            except (TypeError, ValueError):
                raise ValueError("soak target must be a number in degrees C") from None
            if not math.isfinite(wanted):
                raise ValueError("soak target must be a finite number")
        if wanted <= 0:
            raise ValueError(f"profile {self.profile} needs no chamber heat soak")
        max_c = float(profile["chamber_max_c"])
        if max_c > 0 and wanted > max_c:
            raise ValueError(
                f"soak target {_fmt_num(wanted)} C is above the {_fmt_num(max_c)} C "
                f"chamber limit for {self.profile}")
        if timeout_s is None or (isinstance(timeout_s, str) and not timeout_s.strip()):
            timeout = float(profile["soak_timeout_min"]) * 60.0
        else:
            try:
                timeout = float(str(timeout_s).strip())
            except (TypeError, ValueError):
                raise ValueError("soak timeout must be a number of seconds") from None
            if not math.isfinite(timeout):
                raise ValueError("soak timeout must be a finite number")
        if timeout <= 0:
            raise ValueError("soak timeout must be greater than 0")
        timeout = min(max(timeout, SOAK_MIN_S), SOAK_MAX_S)
        old_active = bool(self._soak and self._soak.get("active"))
        self._cancel_soak_task()
        if old_active:
            self.eventloop.create_task(self._interrupt_wait())
        now = time.time()
        self._soak = {
            "active": True,
            "target": wanted,
            "max_c": max_c,
            "timeout_s": timeout,
            "started_at": now,
            "ended_at": None,
            "reason": None,
            "last_temp": self.live.get("chamber"),
        }
        self.last_error = None
        gen = self._soak_gen
        self._soak_task = self.eventloop.create_task(
            self._soak_monitor(gen, time.monotonic() + timeout, wanted, max_c))
        return dict(self._soak)

    async def _soak_monitor(self, gen: int, deadline: float,
                            target: float, max_c: float) -> None:
        try:
            while True:
                await asyncio.sleep(SOAK_POLL_S)
                if gen != self._soak_gen:
                    return
                soak = self._soak
                if soak is None or not soak.get("active"):
                    return
                temp = self.live.get("chamber")
                if temp is not None and temp >= target and not (max_c > 0 and temp > max_c):
                    soak["reason"] = "reached"
                    soak["last_temp"] = temp
                    return
                if max_c > 0 and temp is not None and temp > max_c:
                    soak["reason"] = "over_max"
                    soak["last_temp"] = temp
                    await self._interrupt_wait()
                    return
                if time.monotonic() >= deadline:
                    soak["reason"] = "timeout"
                    soak["last_temp"] = temp
                    await self._interrupt_wait()
                    return
        except asyncio.CancelledError:
            return
        except Exception:
            logging.exception("k1os_chamber: heat soak monitor failed")
            soak = self._soak
            if soak is not None and soak.get("active"):
                soak["reason"] = "error"
                soak["ended_at"] = time.time()
            try:
                await self._interrupt_wait()
            except Exception:
                pass

    async def soak_end(self, temperature: Optional[Any] = None) -> Dict[str, Any]:
        soak = self._soak
        if soak is None:
            await self._console_lines(["Chamber: no heat soak is recorded"])
            return {"active": False, "reason": "none"}
        self._cancel_soak_task()
        temp = _safe_float(temperature)
        if temp is None:
            temp = self.live.get("chamber")
        if temp is None:
            temp = soak.get("last_temp")
        now = time.time()
        elapsed = max(0.0, now - float(soak.get("started_at") or now))
        target = float(soak.get("target") or 0.0)
        max_c = float(soak.get("max_c") or 0.0)
        reason = soak.get("reason")
        if reason is None:
            if temp is not None and temp >= target and not (max_c > 0 and temp > max_c):
                reason = "reached"
            elif not self.enabled:
                reason = "disabled"
            else:
                reason = "interrupted"
        soak["active"] = False
        soak["ended_at"] = now
        soak["reason"] = reason
        if temp is not None:
            soak["last_temp"] = temp
        tstr = _fmt_num(target)
        cstr = _fmt_num(temp) if temp is not None else "?"
        secs = int(round(elapsed))
        if reason == "reached":
            lines = [f"Chamber: {self.profile} heat soak reached {cstr} C "
                     f"(target {tstr} C) in {secs} s"]
        elif reason == "timeout":
            lines = [f"Chamber: {self.profile} heat soak timed out after {secs} s at "
                     f"{cstr} C (target {tstr} C); continuing without the full soak"]
        elif reason == "over_max":
            lines = [f"Chamber: {self.profile} heat soak stopped: chamber {cstr} C is "
                     f"above the {_fmt_num(max_c)} C limit"]
        elif reason == "disabled":
            lines = ["Chamber: heat soak cancelled, chamber profiles are disabled"]
        elif reason == "disconnected":
            lines = ["Chamber: heat soak ended, Klipper disconnected"]
        else:
            lines = [f"Chamber: {self.profile} heat soak interrupted at {cstr} C "
                     f"(target {tstr} C)"]
        await self._console_lines(lines)
        return dict(soak)

    async def _soak_fail_guard(self, message: str) -> None:
        # If the macro reaches TEMPERATURE_WAIT after soak_begin was
        # rejected, HEATER_INTERRUPT ends that wait instead of letting it
        # hang. Giving the macro a moment to reach the wait is deliberate.
        try:
            await asyncio.sleep(0.25)
            await self._interrupt_wait()
            await self._console_lines([f"Chamber: heat soak not started: {message}"])
        except asyncio.CancelledError:
            return
        except Exception:
            logging.exception("k1os_chamber: soak fail guard failed")

    # ----- status ----------------------------------------------------------

    def status_lines(self) -> List[str]:
        if not self.enabled:
            live = ""
            if self.live.get("chamber") is not None:
                live = f" Chamber sensor: {self.live['chamber']:.1f} C."
            if self.profiles:
                return [
                    f"Chamber: off (opt-in, default off). Selected profile: "
                    f"{self.profile}.{live} Enable with CHAMBER_ENABLE or "
                    f"'k1os-chamber enable'."
                ]
            return [
                "Chamber: off (opt-in, default off). No chamber profiles are "
                f"loaded: {self.profiles_error or self.profiles_file}"
            ]
        profile = self._current_profile()
        if profile is None:
            return [
                f"Chamber: on, profile {self.profile}, but no profile data is "
                f"loaded: {self.profiles_error or self.profiles_file}"
            ]
        soak_target = float(profile["soak_target_c"])
        if soak_target > 0:
            soak_text = (f"soak >={_fmt_num(soak_target)} C up to "
                         f"{_fmt_num(profile['soak_timeout_min'])} min "
                         f"(limit {_fmt_num(profile['chamber_max_c'])} C)")
        else:
            soak_text = "no soak"
        bed = profile["bed_temp_range_c"]
        nozzle = profile["nozzle_temp_range_c"]
        policy = profile["fan_policy"]
        policy_text = ("fan hold (off below target, exhaust above)"
                       if policy == "hold" else "fan exhaust (runs above target)")
        lines = [
            f"Chamber: on, profile {self.profile} - chamber "
            f"~{_fmt_num(profile['chamber_target_c'])} C; {soak_text}",
            f"Chamber: {policy_text} at {_fmt_num(profile['fan_target_c'])} C; "
            f"bed {_fmt_num(bed[0])}-{_fmt_num(bed[1])} C; nozzle "
            f"{_fmt_num(nozzle[0])}-{_fmt_num(nozzle[1])} C",
        ]
        if not self.available:
            missing = []
            if not self.fan_present:
                missing.append(f"temperature_fan {self.fan_section}")
            if not self.sensor_present:
                missing.append(f"temperature_sensor {self.sensor_section}")
            lines.append(
                "Chamber: not available on this printer (needs "
                + " and ".join(missing) + "); no fan changes or waits")
        else:
            chamber = self.live.get("chamber")
            fan_temp = self.live.get("fan_temp")
            fan_target = self.live.get("fan_target")
            fan_speed = self.live.get("fan_speed")
            baseline = self._baseline
            parts = []
            parts.append("chamber " + (f"{chamber:.1f} C" if chamber is not None else "? C"))
            if fan_temp is not None:
                parts.append(f"fan sensor {fan_temp:.1f} C")
            if fan_target is not None:
                target_text = f"fan target {fan_target:.1f} C"
                if baseline is not None:
                    target_text += f" (baseline {baseline:.1f} C)"
                parts.append(target_text)
            if fan_speed is not None:
                parts.append(f"fan speed {fan_speed:.2f}")
            if self.live.get("bed_temp") is not None:
                parts.append(
                    f"bed {self.live['bed_temp']:.1f}/"
                    f"{_fmt_num(self.live.get('bed_target'))} C")
            lines.append("Chamber live: " + ", ".join(parts))
            soak = self._soak
            if soak and soak.get("active"):
                remaining = max(0.0, float(soak.get("timeout_s") or 0.0)
                                - (time.time() - float(soak.get("started_at") or time.time())))
                lines.append(
                    f"Chamber soak: waiting for {_fmt_num(soak.get('target'))} C "
                    f"(limit {_fmt_num(soak.get('max_c'))} C, "
                    f"{int(remaining)} s left)")
            elif soak and soak.get("reason"):
                lines.append(
                    f"Chamber soak: last {soak.get('reason')} at "
                    f"{_fmt_num(soak.get('last_temp'))} C")
            else:
                lines.append("Chamber soak: idle")
        if self.last_error:
            lines.append(f"Chamber warning: {self.last_error}")
        return lines

    def status(self) -> Dict[str, Any]:
        profile = self._current_profile()
        soak = dict(self._soak) if self._soak else None
        if soak is not None and soak.get("active"):
            soak["remaining_s"] = max(
                0.0, float(soak.get("timeout_s") or 0.0)
                - (time.time() - float(soak.get("started_at") or time.time())))
        return {
            "enabled": self.enabled,
            "profile": self.profile,
            "profiles": sorted(self.profiles.keys()),
            "profile_info": dict(profile) if profile else None,
            "available": self.available,
            "fan_ok": self.fan_ok,
            "fan_present": self.fan_present,
            "sensor_present": self.sensor_present,
            "klippy_ready": self.klippy_ready,
            "fan_name": self.fan_section,
            "sensor_name": self.sensor_section,
            "fan": {
                "target": self.live.get("fan_target"),
                "temperature": self.live.get("fan_temp"),
                "speed": self.live.get("fan_speed"),
                "baseline": self._baseline,
                "applied": self._applied,
            },
            "chamber_temperature": self.live.get("chamber"),
            "bed": {
                "temperature": self.live.get("bed_temp"),
                "target": self.live.get("bed_target"),
            },
            "soak": soak,
            "last_error": self.last_error,
            "env_file": self.env_file,
            "profiles_file": self.profiles_file,
            "lines": self.status_lines(),
        }

    # ----- remote methods (Klipper action_call_remote_method) --------------

    async def remote_status(self, **kwargs: Any) -> None:
        await self._console_lines(self.status_lines())

    async def remote_enable(self, profile: Optional[Any] = None,
                            name: Optional[Any] = None, material: Optional[Any] = None,
                            **kwargs: Any) -> None:
        chosen = profile
        if chosen is None or (isinstance(chosen, str) and not chosen.strip()):
            chosen = name if name is not None else material
        try:
            status = await self.enable(chosen)
            lines = list(status.get("lines") or self.status_lines())
            if self.last_error:
                lines.append(f"Chamber warning: {self.last_error}")
            await self._console_lines(lines)
        except Exception as exc:
            await self._console_lines([f"Chamber: enable failed: {exc}"])

    async def remote_disable(self, **kwargs: Any) -> None:
        try:
            status = await self.disable()
            lines = list(status.get("lines") or self.status_lines())
            if self.last_error:
                lines.append(f"Chamber warning: {self.last_error}")
            await self._console_lines(lines)
        except Exception as exc:
            await self._console_lines([f"Chamber: disable failed: {exc}"])

    async def remote_profile(self, name: Optional[Any] = None,
                             material: Optional[Any] = None,
                             **kwargs: Any) -> None:
        chosen = name if name not in (None, "") else material
        if chosen is None or (isinstance(chosen, str) and not chosen.strip()):
            await self._console_lines(self.status_lines())
            return
        try:
            status = await self.set_profile(chosen)
            lines = list(status.get("lines") or self.status_lines())
            if self.last_error:
                lines.append(f"Chamber warning: {self.last_error}")
            await self._console_lines(lines)
        except Exception as exc:
            await self._console_lines([f"Chamber: profile not changed: {exc}"])

    async def remote_vent(self, target: Optional[Any] = None, **kwargs: Any) -> None:
        try:
            status = await self.vent(target)
            await self._console_lines(status.get("lines") or self.status_lines())
        except Exception as exc:
            await self._console_lines([f"Chamber: vent failed: {exc}"])

    async def remote_prepare(self, **kwargs: Any) -> None:
        try:
            status = await self.prepare()
            lines = list(status.get("lines") or self.status_lines())
            if self.last_error:
                lines.append(f"Chamber warning: {self.last_error}")
            await self._console_lines(lines)
        except Exception as exc:
            await self._console_lines([f"Chamber: prepare failed: {exc}"])

    async def remote_print_start(self, material: Optional[Any] = None,
                                 **kwargs: Any) -> None:
        try:
            status = await self.print_start(material, applied=kwargs.get("applied"))
            if self.last_error:
                logging.warning(f"k1os_chamber: {self.last_error}")
        except Exception as exc:
            logging.warning(f"k1os_chamber: print start profile failed: {exc}")

    async def remote_soak_begin(self, target: Optional[Any] = None,
                                timeout_s: Optional[Any] = None,
                                **kwargs: Any) -> None:
        try:
            self.soak_begin(target, timeout_s)
        except Exception as exc:
            message = str(exc)
            self.last_error = message
            logging.warning(f"k1os_chamber: heat soak rejected: {message}")
            self.eventloop.create_task(self._soak_fail_guard(message))

    async def remote_soak_end(self, temperature: Optional[Any] = None,
                              **kwargs: Any) -> None:
        try:
            await self.soak_end(temperature)
        except Exception as exc:
            logging.warning(f"k1os_chamber: soak end failed: {exc}")

    # ----- HTTP endpoints ---------------------------------------------------

    def _request_args(self, web_request: Optional[Any]) -> Dict[str, Any]:
        try:
            args = web_request.get_args() if web_request is not None else {}
            return dict(args) if isinstance(args, dict) else {}
        except Exception:
            return {}

    async def _handle_status(self, web_request: WebRequest) -> Dict[str, Any]:
        return self.status()

    async def _handle_profiles(self, web_request: WebRequest) -> Dict[str, Any]:
        return {
            "default": self.default_profile,
            "aliases": self.aliases,
            "profiles": self.profiles,
            "error": self.profiles_error,
        }

    async def _handle_enable(self, web_request: WebRequest) -> Dict[str, Any]:
        args = self._request_args(web_request)
        profile = args.get("profile")
        if profile is None:
            profile = args.get("name")
        if profile is None:
            profile = args.get("material")
        return await self.enable(profile)

    async def _handle_disable(self, web_request: WebRequest) -> Dict[str, Any]:
        return await self.disable()

    async def _handle_profile(self, web_request: WebRequest) -> Dict[str, Any]:
        args = self._request_args(web_request)
        name = args.get("name")
        if name is None:
            name = args.get("material")
        if name is None or (isinstance(name, str) and not name.strip()):
            raise self.server.error("profile name is required", 400)
        return await self.set_profile(name)

    async def _handle_vent(self, web_request: WebRequest) -> Dict[str, Any]:
        args = self._request_args(web_request)
        return await self.vent(args.get("target"))


def load_component(config: ConfigHelper) -> K1osChamber:
    return K1osChamber(config)
