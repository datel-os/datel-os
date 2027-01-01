#!/usr/bin/env python3
"""Host-side tests for k1os-chamber (component, CLI, profiles and macros).

    python3 k1os_chamber_test.py <dir with the k1os-chamber files>

Run by the recipe's do_compile on the build host and from the source tree.
No Moonraker, Klipper or printer is needed: Klipper/Moonraker APIs are faked
and the CLI is tested against a small local HTTP server and against the
saved-settings fallback.
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FAILS = 0


def check(what: str, got, want) -> None:
    global FAILS
    if got == want:
        print("ok   %s" % what)
    else:
        FAILS += 1
        print("FAIL %s: got %r, want %r" % (what, got, want))


def check_true(what: str, cond) -> None:
    check(what, bool(cond), True)


def load_module(name: str, path: str):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def read_env_simple(path: str) -> dict:
    out = {}
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return out
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, _, v = s.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


class HttpError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.message = msg
        self.code = code


class FakeKlippy:
    def __init__(self, objects=None, fan_target=35.0, chamber_temp=28.0):
        self.objects = list(objects if objects is not None else [
            "temperature_fan chamber_fan", "temperature_sensor chamber_temp", "heater_bed"])
        self.fan_target = float(fan_target)
        self.fan_speed = 0.0
        self.chamber_temp = float(chamber_temp)
        self.bed_temp = 22.0
        self.bed_target = 0.0
        self.gcode = []
        self.responses = []
        self.macro_vars = {}
        self.interrupts = 0
        self.reject_targets = set()
        self.subscribed = None
        self.callback = None

    async def get_object_list(self):
        return list(self.objects)

    async def query_objects(self, objects):
        result = {}
        for obj in objects:
            if obj == "temperature_fan chamber_fan" and obj in self.objects:
                result[obj] = {"temperature": self.chamber_temp,
                               "target": self.fan_target, "speed": self.fan_speed}
            elif obj == "temperature_sensor chamber_temp" and obj in self.objects:
                result[obj] = {"temperature": self.chamber_temp}
            elif obj == "heater_bed" and obj in self.objects:
                result[obj] = {"temperature": self.bed_temp, "target": self.bed_target}
        return result

    async def subscribe_objects(self, objects, callback=None, default=None):
        self.subscribed = objects
        self.callback = callback
        return await self.query_objects(objects)

    @staticmethod
    def extended_params(text):
        """Klipper's shlex parsing of extended (underscore) commands."""
        raw = text.split(None, 1)[1] if " " in text else ""
        lex = shlex.shlex(raw, posix=True)
        lex.whitespace_split = True
        lex.commenters = "#;"
        params = {}
        for token in lex:
            if "=" in token:
                key, value = token.split("=", 1)
                params[key.upper()] = value
        return params

    async def run_gcode(self, script, default=None):
        self.gcode.append(script)
        for line in script.splitlines():
            text = line.strip()
            if not text:
                continue
            if text.startswith("SET_TEMPERATURE_FAN_TARGET"):
                params = self.extended_params(text)
                target = float(params["TARGET"])
                if target in self.reject_targets:
                    raise RuntimeError("Requested temperature out of range")
                self.fan_target = target
                if target <= 0:
                    self.fan_speed = 0.0
                elif self.chamber_temp > target:
                    self.fan_speed = 1.0
                else:
                    self.fan_speed = 0.0
            elif text.startswith("SET_GCODE_VARIABLE"):
                params = self.extended_params(text)
                try:
                    value = ast.literal_eval(params["VALUE"])
                except (SyntaxError, ValueError) as exc:
                    raise RuntimeError(f"Unable to parse '{params['VALUE']}' as a literal: {exc}")
                self.macro_vars.setdefault(params["MACRO"], {})[params["VARIABLE"]] = value
            elif text == "HEATER_INTERRUPT":
                self.interrupts += 1
            elif text.startswith("RESPOND"):
                self.responses.append(text)
        return ""


class FakeServer:
    def __init__(self, klippy):
        self.klippy = klippy
        self.methods = {}
        self.endpoints = {}
        self.events = {}
        self.components = {"klippy_apis": klippy}

    def lookup_component(self, name):
        return self.components[name]

    def register_remote_method(self, name, fn):
        self.methods[name] = fn

    def register_endpoint(self, route, methods, fn):
        self.endpoints[route] = (methods, fn)

    def register_event_handler(self, event, fn):
        self.events.setdefault(event, []).append(fn)

    def get_event_loop(self):
        return asyncio.get_running_loop()

    def error(self, msg, code=400):
        return HttpError(msg, code)


class FakeConfig:
    def __init__(self, server, **opts):
        self.server = server
        self.opts = opts

    def get_server(self):
        return self.server

    def get(self, key, default=None):
        return self.opts.get(key, default)

    def getboolean(self, key, default=False):
        if key not in self.opts:
            return default
        val = self.opts[key]
        if isinstance(val, bool):
            return val
        return str(val).strip().lower() in ("1", "true", "yes", "on")

    def getfloat(self, key, default=0.0):
        try:
            return float(self.opts.get(key, default))
        except (TypeError, ValueError):
            return default


class FakeRequest:
    def __init__(self, args=None):
        self.args = args or {}

    def get_args(self):
        return self.args


def make_component(mod, tmp, klippy, **opts):
    env_file = opts.setdefault("env_file", os.path.join(tmp, "chamber.env"))
    opts.setdefault("profiles_file", PROFILES)
    server = FakeServer(klippy)
    comp = mod.load_component(FakeConfig(server, **opts))
    return comp, server, env_file


async def klippy_ready(server):
    for cb in server.events.get("server:klippy_ready", []):
        await cb()


async def call(srv, path, args=None):
    _methods, fn = srv.endpoints[path]
    return await fn(FakeRequest(args or {}))


async def expect_http_error(coro, code=None):
    try:
        await coro
        return None
    except HttpError as exc:
        if code is not None and exc.code != code:
            return f"wrong code {exc.code}"
        return exc


# --------------------------------------------------------------------------
# Static checks: profiles JSON, macro cfg, moonraker fragment, shell wrapper
# --------------------------------------------------------------------------

REQUIRED_MACROS = [
    "_KCHAMBER", "CHAMBER_STATUS", "CHAMBER_ENABLE", "CHAMBER_DISABLE",
    "CHAMBER_PROFILE", "CHAMBER_PREPARE", "CHAMBER_VENT",
    "_KCHAMBER_SOAK_BEGIN", "_KCHAMBER_SOAK_END",
    "CHAMBER_HEAT_SOAK", "_KCHAMBER_START", "_KCHAMBER_BEFORE_PRINT",
]
SYNCED_VARS = [
    "enabled", "available", "fan_ok", "profile", "sensor_name", "fan_name",
    "chamber_target_c", "chamber_max_c", "fan_policy", "fan_target_c",
    "soak_target_c", "soak_max_c", "soak_timeout_s", "profiles", "aliases",
]
REQUIRED_PROFILES = ["PLA", "PETG", "TPU", "ABS", "ASA", "PA", "PC"]


def parse_cfg_sections(text):
    sections = {}
    order = []
    current = None
    buf = []
    for line in text.splitlines():
        m = re.match(r"^\[([^\]]+)\]\s*$", line)
        if m:
            if current is not None:
                sections[current] = buf
            current = m.group(1).strip()
            order.append(current)
            buf = []
        elif current is not None:
            buf.append(line)
    if current is not None:
        sections[current] = buf
    return sections, order


def gcode_body(section_lines):
    body = []
    in_gcode = False
    for line in section_lines:
        if re.match(r"^gcode:\s*", line):
            in_gcode = True
            rest = line.split(":", 1)[1].strip()
            if rest:
                body.append(rest)
            continue
        if in_gcode:
            body.append(line)
    return "\n".join(body)


def apply_gcode_vars(text, macro):
    """Apply SET_GCODE_VARIABLE lines the way Klipper does synchronously."""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("SET_GCODE_VARIABLE"):
            continue
        lex = shlex.shlex(stripped, posix=True)
        lex.whitespace_split = True
        lex.commenters = "#;"
        params = {}
        for tok in lex:
            if "=" in tok:
                key, value = tok.split("=", 1)
                params[key.upper()] = value
        if params.get("MACRO") == "_KCHAMBER":
            macro[params["VARIABLE"]] = ast.literal_eval(params["VALUE"])


def optional_jinja_checks(cfg_sections, mod):
    try:
        import jinja2
    except ImportError:
        print("skip Jinja2 template render (jinja2 not installed)")
        return
    env = jinja2.Environment(
        block_start_string="{%", block_end_string="%}",
        variable_start_string="{", variable_end_string="}",
        extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"],
        autoescape=False)

    class Obj(dict):
        def __getattr__(self, key):
            return self[key]

    _default, aliases, profiles = mod.load_profiles_file(PROFILES)
    profile_table = {}
    for name, prof in profiles.items():
        profile_table[name] = {
            "chamber_target_c": float(prof["chamber_target_c"]),
            "chamber_max_c": float(prof["chamber_max_c"]),
            "fan_policy": str(prof["fan_policy"]),
            "fan_target_c": float(prof["fan_target_c"]),
            "soak_target_c": float(prof["soak_target_c"]),
            "soak_timeout_min": float(prof["soak_timeout_min"]),
        }
    base = {
        "enabled": False, "available": False, "fan_ok": False, "profile": "PLA",
        "sensor_name": "temperature_sensor chamber_temp", "fan_name": "chamber_fan",
        "chamber_target_c": 30.0, "chamber_max_c": 40.0,
        "fan_policy": "exhaust", "fan_target_c": 30.0,
        "soak_target_c": 0.0, "soak_max_c": 40.0, "soak_timeout_s": 0.0,
        "profiles": profile_table, "aliases": aliases,
    }
    abs_vars = dict(base, enabled=True, available=True, fan_ok=True, profile="ABS",
                    chamber_target_c=45.0, chamber_max_c=55.0, fan_policy="hold",
                    fan_target_c=48.0, soak_target_c=40.0, soak_max_c=55.0,
                    soak_timeout_s=600.0)

    def render(name, macro, params=None):
        calls = []
        responds = []
        def remote(method, **kwargs):
            calls.append((method, kwargs))
            return ""
        def respond(msg):
            responds.append(msg)
            return ""
        def raise_error(msg):
            raise RuntimeError(msg)
        printer = Obj({
            "gcode_macro _KCHAMBER": Obj(macro),
            "temperature_sensor chamber_temp": Obj(temperature=41.5),
        })
        text = env.from_string(gcode_body(cfg_sections["gcode_macro " + name])).render(
            params=params or {}, printer=printer,
            action_call_remote_method=remote, action_respond_info=respond,
            action_raise_error=raise_error)
        return text, calls, responds

    text, calls, _ = render("_KCHAMBER_START", base)
    check("jinja: start hook is empty when disabled",
          (text.strip(), calls), ("", []))
    text, calls, _ = render("_KCHAMBER_START", abs_vars)
    check_true("jinja: start hook sets fan policy when enabled",
               "SET_TEMPERATURE_FAN_TARGET TEMPERATURE_FAN=chamber_fan TARGET=48.0" in text)
    # The print-start order: _KCHAMBER_START selects the material profile in
    # Klipper's macro variables (SET_GCODE_VARIABLE executes synchronously),
    # then _KCHAMBER_BEFORE_PRINT in the same START_PRINT sees the new soak.
    pla_on = dict(base, enabled=True, available=True, fan_ok=True, profile="PLA")
    text, calls, responds = render("_KCHAMBER_START", pla_on, {"MATERIAL": "abs"})
    check("jinja: start hook with MATERIAL applies fan locally and records via Moonraker",
          calls, [("k1os_chamber_print_start", {"material": "ABS", "applied": 1})])
    check_true("jinja: MATERIAL path selects ABS profile and fan target synchronously",
               "SET_GCODE_VARIABLE MACRO=_KCHAMBER VARIABLE=profile VALUE=\"'ABS'\"" in text and
               "SET_GCODE_VARIABLE MACRO=_KCHAMBER VARIABLE=soak_target_c VALUE=40.0" in text and
               "SET_GCODE_VARIABLE MACRO=_KCHAMBER VARIABLE=soak_timeout_s VALUE=600.0" in text and
               "SET_TEMPERATURE_FAN_TARGET TEMPERATURE_FAN=chamber_fan TARGET=48.0" in text)
    selected = dict(pla_on)
    apply_gcode_vars(text, selected)
    check("jinja: after start hook macro vars are ABS", (selected["profile"],
          selected["soak_target_c"], selected["soak_timeout_s"], selected["fan_target_c"]),
          ("ABS", 40.0, 600.0, 48.0))
    before_text, before_calls, _ = render("_KCHAMBER_BEFORE_PRINT", selected)
    check("jinja: same START_PRINT before-print hook sees ABS soak",
          before_text.strip(), "CHAMBER_HEAT_SOAK")
    soak_text, _calls, _ = render("CHAMBER_HEAT_SOAK", selected)
    check_true("jinja: ABS soak after MATERIAL uses 40 C / 600 s in the same start",
               "_KCHAMBER_SOAK_BEGIN TARGET=40.0 TIMEOUT=600.0" in soak_text and
               'MINIMUM=40.0' in soak_text)
    text, calls, _ = render("_KCHAMBER_START", pla_on, {"MATERIAL": "nylon"})
    alias_sel = dict(pla_on)
    apply_gcode_vars(text, alias_sel)
    check("jinja: MATERIAL alias selects PA locally", (alias_sel["profile"],
          alias_sel["fan_target_c"], alias_sel["soak_timeout_s"]), ("PA", 50.0, 720.0))
    text, calls, _ = render("_KCHAMBER_START", pla_on, {"MATERIAL": "bogus"})
    check("jinja: unknown MATERIAL leaves local profile and warns via Moonraker",
          (calls, "SET_GCODE_VARIABLE" in text),
          ([("k1os_chamber_print_start", {"material": "BOGUS"})], False))
    text, calls, _ = render("_KCHAMBER_START", base, {"MATERIAL": "ABS"})
    check("jinja: MATERIAL is ignored while chamber feature is off", calls, [])
    text, calls, _ = render("_KCHAMBER_BEFORE_PRINT", base)
    check("jinja: before-print hook is empty when disabled",
          (text.strip(), calls), ("", []))
    text, calls, _ = render("_KCHAMBER_BEFORE_PRINT", abs_vars)
    check("jinja: ABS before-print runs the soak", text.strip(), "CHAMBER_HEAT_SOAK")
    pla_vars = dict(base, enabled=True, available=True, fan_ok=True, profile="PLA")
    text, calls, _ = render("_KCHAMBER_BEFORE_PRINT", pla_vars)
    check("jinja: PLA before-print does nothing", text.strip(), "")
    text, calls, responds = render("CHAMBER_HEAT_SOAK", base)
    check("jinja: soak macro does nothing when disabled",
          (text.strip(), calls, len(responds)), ("", [], 1))
    text, calls, _ = render("CHAMBER_HEAT_SOAK", abs_vars)
    check_true("jinja: ABS soak waits on the full sensor config name with ALLOW_CANCEL",
               'TEMPERATURE_WAIT SENSOR="temperature_sensor chamber_temp" '
               "MINIMUM=40.0 ALLOW_CANCEL=1" in text)
    check_true("jinja: soak end reads the chamber sensor by full config name",
               "printer[c.sensor_name]" in
               gcode_body(cfg_sections["gcode_macro _KCHAMBER_SOAK_END"]))
    check_true("jinja: ABS soak begins and ends around the wait",
               "_KCHAMBER_SOAK_BEGIN TARGET=40.0 TIMEOUT=600.0" in text and
               text.find("_KCHAMBER_SOAK_BEGIN") < text.find("TEMPERATURE_WAIT")
               < text.find("_KCHAMBER_SOAK_END"))
    check_true("jinja: ABS soak arms and clears the Klipper hard-timeout timer",
               "UPDATE_DELAYED_GCODE ID=_KCHAMBER_SOAK_TIMER DURATION=600.0" in text and
               "UPDATE_DELAYED_GCODE ID=_KCHAMBER_SOAK_TIMER DURATION=0" in text and
               text.find("UPDATE_DELAYED_GCODE ID=_KCHAMBER_SOAK_TIMER DURATION=600.0")
               < text.find("TEMPERATURE_WAIT")
               < text.find("UPDATE_DELAYED_GCODE ID=_KCHAMBER_SOAK_TIMER DURATION=0"))
    _text, begin_calls, _ = render("_KCHAMBER_SOAK_BEGIN", abs_vars,
                                   {"TARGET": "40.0", "TIMEOUT": "600.0"})
    check("jinja: soak begin calls Moonraker with target and timeout", begin_calls,
          [("k1os_chamber_soak_begin", {"target": 40.0, "timeout_s": 600.0})])
    text, calls, responds = render("CHAMBER_HEAT_SOAK", dict(pla_vars, soak_target_c=0.0))
    check("jinja: PLA soak without TARGET says no soak needed",
          (calls, "no heat soak" in responds[0]), ([], True))
    try:
        render("CHAMBER_HEAT_SOAK", pla_vars, {"TARGET": "35"})
        check("jinja: PLA manual soak without TIMEOUT raises", "no error", "error")
    except RuntimeError as exc:
        check_true("jinja: PLA manual soak without TIMEOUT raises", "TIMEOUT" in str(exc))
    text, calls, _ = render("CHAMBER_HEAT_SOAK", pla_vars, {"TARGET": "35", "TIMEOUT": "5"})
    check_true("jinja: PLA manual soak with TARGET and TIMEOUT waits",
               "TEMPERATURE_WAIT SENSOR=\"temperature_sensor chamber_temp\" MINIMUM=35.0 ALLOW_CANCEL=1"
               in text and "_KCHAMBER_SOAK_BEGIN TARGET=35.0 TIMEOUT=300.0" in text)
    try:
        render("CHAMBER_HEAT_SOAK", abs_vars, {"TARGET": "60"})
        check("jinja: soak target above limit raises", "no error", "error")
    except RuntimeError as exc:
        check_true("jinja: soak target above limit raises", "limit" in str(exc))
    try:
        render("CHAMBER_PROFILE", abs_vars, {"NAME": "bogus"})
        check("jinja: bad profile name raises before Moonraker", "no error", "error")
    except RuntimeError as exc:
        check_true("jinja: bad profile name raises before Moonraker",
                   "unknown profile" in str(exc))
    text, calls, _ = render("CHAMBER_PROFILE", abs_vars, {"MATERIAL": "nylon"})
    check("jinja: MATERIAL alias is normalised", calls,
          [("k1os_chamber_profile", {"name": "PA"})])
    text, calls, _ = render("CHAMBER_ENABLE", abs_vars, {"PROFILE": "pc-blend"})
    check("jinja: enable with alias sends canonical profile", calls,
          [("k1os_chamber_enable", {"profile": "PC"})])
    text, calls, _ = render("CHAMBER_VENT", abs_vars, {"TARGET": "26"})
    check("jinja: vent with target passes it", calls,
          [("k1os_chamber_vent", {"target": "26"})])
    text, calls, _ = render("CHAMBER_VENT", abs_vars)
    check("jinja: vent without target passes None", calls,
          [("k1os_chamber_vent", {"target": None})])
    text, calls, _ = render("_KCHAMBER_SOAK_END", abs_vars)
    check("jinja: soak end reports temperature", calls,
          [("k1os_chamber_soak_end", {"temperature": 41.5})])
    try:
        render("_KCHAMBER_SOAK_END", abs_vars)
    except RuntimeError:
        pass


def static_checks(mod):
    check_true("profiles file JSON loads", os.path.exists(PROFILES))
    default, aliases, profiles = mod.load_profiles_file(PROFILES)
    check("default profile", default, "PLA")
    check_true("all required profiles present",
               all(name in profiles for name in REQUIRED_PROFILES))
    check("profile list", sorted(profiles), sorted(REQUIRED_PROFILES))
    check("alias NYLON -> PA", aliases.get("NYLON"), "PA")
    for name in REQUIRED_PROFILES:
        p = profiles[name]
        check_true(f"{name}: has fields",
                   all(k in p for k in ("label", "notes", "chamber_target_c", "chamber_min_c",
                                        "chamber_max_c", "soak_target_c", "soak_timeout_min",
                                        "fan_policy", "fan_target_c", "bed_temp_range_c",
                                        "nozzle_temp_range_c")))
        check_true(f"{name}: nozzle range within K1C 300 C",
                   p["nozzle_temp_range_c"][1] <= 300)
    check_true("PLA/PETG/TPU need no soak",
               all(profiles[n]["soak_target_c"] == 0 for n in ("PLA", "PETG", "TPU")))
    check_true("ABS/ASA/PA/PC have bounded soak",
               all(profiles[n]["soak_target_c"] > 0 and profiles[n]["soak_timeout_min"] > 0
                   for n in ("ABS", "ASA", "PA", "PC")))
    check_true("hold profiles keep fan off above soak target",
               all(profiles[n]["fan_policy"] == "hold" and
                   profiles[n]["fan_target_c"] > profiles[n]["soak_target_c"]
                   for n in ("ABS", "ASA", "PA", "PC")))
    check_true("exhaust profiles cool at <= 30 C",
               all(profiles[n]["fan_policy"] == "exhaust" and
                   profiles[n]["fan_target_c"] <= 30 for n in ("PLA", "PETG", "TPU")))

    raw = json.load(open(PROFILES, encoding="utf-8"))
    bad = json.loads(json.dumps(raw))
    bad["profiles"]["PLA"]["soak_target_c"] = 50
    try:
        mod.validate_profiles(bad)
        check("bad soak target rejected", "no error", "ValueError")
    except ValueError:
        check("bad soak target rejected", True, True)
    bad = json.loads(json.dumps(raw))
    bad["profiles"]["ABS"]["fan_target_c"] = 30
    try:
        mod.validate_profiles(bad)
        check("hold fan below soak target rejected", "no error", "ValueError")
    except ValueError:
        check("hold fan below soak target rejected", True, True)
    bad = json.loads(json.dumps(raw))
    bad["aliases"]["X"] = "NOPE"
    try:
        mod.validate_profiles(bad)
        check("alias to unknown profile rejected", "no error", "ValueError")
    except ValueError:
        check("alias to unknown profile rejected", True, True)

    cfg_text = open(CFG, encoding="utf-8").read()
    sections, order = parse_cfg_sections(cfg_text)
    for name in REQUIRED_MACROS:
        check_true(f"cfg has [gcode_macro {name}]", f"gcode_macro {name}" in sections)
    for sec in order:
        m = re.match(r"^gcode_macro\s+(.+)$", sec)
        if not m:
            continue
        macro = m.group(1).strip()
        check_true(f"macro name valid: {macro}",
                   bool(re.match(r"^[A-Z_][A-Z0-9_]*$", macro)) and
                   not macro[0].isdigit() and not macro[1:2].isdigit())
    base_vars = {}
    for line in sections["gcode_macro _KCHAMBER"]:
        m = re.match(r"^\s*variable_([a-z0-9_]+):\s*(.+?)\s*$", line)
        if m:
            base_vars[m.group(1)] = ast.literal_eval(m.group(2))
    check("cfg default enabled is False", base_vars.get("enabled"), False)
    check("cfg default available is False", base_vars.get("available"), False)
    check("cfg default profile is PLA", base_vars.get("profile"), "PLA")
    check("cfg has all synced variables", sorted(base_vars), sorted(SYNCED_VARS))
    lower = cfg_text.lower()
    for banned in ("gcode_shell_command", "save_variables", "shell_command",
                   "output_pin", "set_pin", "m106", "fan1"):
        check_true(f"cfg does not use {banned}", banned not in lower)
    check_true("cfg uses SET_TEMPERATURE_FAN_TARGET",
               "SET_TEMPERATURE_FAN_TARGET" in cfg_text)
    check_true("cfg uses TEMPERATURE_WAIT with ALLOW_CANCEL",
               "TEMPERATURE_WAIT" in cfg_text and "ALLOW_CANCEL=1" in cfg_text)
    # Klipper splits commands at digits: every invoked macro name must have
    # no digits after the leading underscore (_K1OS_* would parse as "_K1").
    for name in REQUIRED_MACROS:
        check_true(f"{name}: no digits in macro command name",
                   not any(c.isdigit() for c in name))
    for name in REQUIRED_MACROS:
        body = "\n".join(sections[f"gcode_macro {name}"])
        check_true(f"{name}: balanced Jinja blocks",
                   body.count("{%") == body.count("%}") and "{{" not in body)
        check_true(f"{name}: no Python template lines",
                   not any(l.lstrip().startswith("!") for l in body.splitlines()))
    start_body = "\n".join(sections["gcode_macro _KCHAMBER_START"])
    check_true("start hook selects the material profile locally in Klipper",
               "{% if c.enabled %}" in start_body and
               "SET_GCODE_VARIABLE MACRO=_KCHAMBER VARIABLE=profile" in start_body and
               "SET_GCODE_VARIABLE MACRO=_KCHAMBER VARIABLE=soak_target_c" in start_body and
               "c.profiles[ns.name]" in start_body)
    check_true("start hook applies the selected fan target locally and records it",
               "SET_TEMPERATURE_FAN_TARGET TEMPERATURE_FAN={c.fan_name} TARGET={ns.p.fan_target_c|float}" in start_body and
               'action_call_remote_method("k1os_chamber_print_start", material=ns.name, applied=1)' in start_body)
    check_true("start hook keeps fallback fan policy gated by enabled/available/fan_ok",
               "{% elif c.available and c.fan_ok %}" in start_body and
               start_body.count("SET_TEMPERATURE_FAN_TARGET") == 2)
    timer_body = "\n".join(sections["delayed_gcode _KCHAMBER_SOAK_TIMER"])
    check_true("soak timer is a Klipper-side HEATER_INTERRUPT",
               "HEATER_INTERRUPT" in timer_body)
    before_body = "\n".join(sections["gcode_macro _KCHAMBER_BEFORE_PRINT"])
    check_true("before-print hook gated by enabled, available and soak target",
               "{% if c.enabled and c.available and c.soak_target_c|float > 0 %}" in before_body)
    check_true("macro commands all use action_call_remote_method",
               "action_call_remote_method" in cfg_text and
               len(re.findall(r"action_call_remote_method\(\"k1os_chamber_", cfg_text)) >= 8)
    optional_jinja_checks(sections, mod)

    conf = open(CONF, encoding="utf-8").read()
    check_true("moonraker fragment has [k1os_chamber] and enabled: false",
               "[k1os_chamber]" in conf and "enabled: false" in conf)
    wrapper = open(WRAPPER, encoding="utf-8").read()
    check_true("CLI wrapper execs libexec chamber-cli",
               'exec python3 /usr/libexec/k1os/chamber-cli "$@"' in wrapper)
    sh = shutil.which("sh")
    if sh:
        proc = subprocess.run([sh, "-n", WRAPPER], capture_output=True, text=True)
        check("sh -n k1os-chamber", proc.returncode, 0)
    else:
        print("skip sh -n k1os-chamber (no sh on this host)")


# --------------------------------------------------------------------------
# Component tests
# --------------------------------------------------------------------------

async def component_tests(mod):
    # --- default off: zero writes, no fan changes, status allowed ---------
    with tempfile.TemporaryDirectory() as tmp:
        k = FakeKlippy()
        comp, srv, env_file = make_component(mod, tmp, k)
        check("disabled: no env file created", os.path.exists(env_file), False)
        await klippy_ready(srv)
        check("disabled: enabled False", comp.enabled, False)
        check("disabled: no G-code at startup", k.gcode, [])
        check("disabled: fan target untouched", k.fan_target, 35.0)
        check("disabled: macro variables untouched", k.macro_vars, {})
        check("disabled: endpoints registered", sorted(srv.endpoints), sorted([
            "/server/k1os/chamber/status", "/server/k1os/chamber/profiles",
            "/server/k1os/chamber/enable", "/server/k1os/chamber/disable",
            "/server/k1os/chamber/profile", "/server/k1os/chamber/vent"]))
        # correct path spelling (the list above is checked again explicitly)
        check_true("disabled: /server/k1os/chamber/status registered",
                   "/server/k1os/chamber/status" in srv.endpoints)
        check("disabled: remote methods registered", sorted(srv.methods), sorted([
            "k1os_chamber_status", "k1os_chamber_enable", "k1os_chamber_disable",
            "k1os_chamber_profile", "k1os_chamber_vent", "k1os_chamber_prepare",
            "k1os_chamber_print_start", "k1os_chamber_soak_begin", "k1os_chamber_soak_end"]))
        st = await srv.endpoints["/server/k1os/chamber/status"][1](FakeRequest())
        check("disabled: status enabled False", (st["enabled"], st["profile"]), (False, "PLA"))
        check_true("disabled: status line says off", "off" in " ".join(st["lines"]).lower())
        await srv.methods["k1os_chamber_status"]()
        check_true("disabled: CHAMBER_STATUS reports off",
                   any("Chamber: off" in r for r in k.responses))
        check("disabled: status still changed no fan target", k.fan_target, 35.0)
        check("disabled: status only sent RESPOND, no fan/variable G-code",
              [g for g in k.gcode if not g.startswith("RESPOND")], [])
        # soak request while disabled is rejected and guarded by HEATER_INTERRUPT
        await srv.methods["k1os_chamber_soak_begin"](target=40, timeout_s=5)
        await asyncio.sleep(0.35)
        check("disabled: soak request stays inactive",
              comp._soak is None, True)
        check_true("disabled: rejected soak schedules HEATER_INTERRUPT",
                   k.interrupts >= 1)
        check_true("disabled: rejected soak reports why",
                   any("heat soak not started" in r for r in k.responses))
        # vent while disabled is refused
        err = await expect_http_error(
            srv.endpoints["/server/k1os/chamber/vent"][1](FakeRequest({})), 409)
        check_true("disabled: vent refused with 409", err is not None)
        st = await srv.endpoints["/server/k1os/chamber/profiles"][1](FakeRequest())
        check("profiles endpoint lists profiles", sorted(st["profiles"]),
              sorted(REQUIRED_PROFILES))

    # --- enable, profile, vent, disable, env persistence ------------------
    with tempfile.TemporaryDirectory() as tmp:
        k = FakeKlippy()
        comp, srv, env_file = make_component(mod, tmp, k)
        await klippy_ready(srv)
        st = await call(srv, "/server/k1os/chamber/enable", {})
        check("enable: enabled on default profile",
              (st["enabled"], st["profile"]), (True, "PLA"))
        env = read_env_simple(env_file)
        check("enable: env file written",
              (env.get("enabled"), env.get("profile")), ("1", "PLA"))
        check("enable: baseline captured and applied saved",
              (env.get("fan_baseline"), env.get("fan_applied")), ("35", "30"))
        check("enable: PLA exhaust target applied", k.fan_target, 30.0)
        check_true("enable: fan command uses temperature_fan",
                   any(g == "SET_TEMPERATURE_FAN_TARGET TEMPERATURE_FAN=chamber_fan TARGET=30"
                       for g in k.gcode))
        mv = k.macro_vars.get("_KCHAMBER", {})
        check("enable: macro vars synced",
              (mv.get("enabled"), mv.get("available"), mv.get("fan_ok"), mv.get("profile"),
               mv.get("sensor_name"), mv.get("fan_name"),
               mv.get("fan_policy"), mv.get("fan_target_c"), mv.get("soak_target_c")),
              (True, True, True, "PLA", "temperature_sensor chamber_temp",
               "chamber_fan", "exhaust", 30.0, 0.0))
        check_true("enable: string macro variable survives Klipper shlex parsing",
                   "VARIABLE=profile VALUE=\"'PLA'\"" in "\n".join(k.gcode))
        check("enable: profile table synced to Klipper",
              (sorted(mv.get("profiles", {})), mv.get("profiles", {}).get("ABS", {}).get("soak_target_c"),
               mv.get("aliases")),
              (sorted(REQUIRED_PROFILES), 40.0, {"NYLON": "PA", "PLA+": "PLA", "PC-BLEND": "PC"}))

        st = await call(srv, "/server/k1os/chamber/profile", {"name": "ABS"})
        check("profile ABS: selected", st["profile"], "ABS")
        env = read_env_simple(env_file)
        check("profile ABS: env profile",
              (env.get("enabled"), env.get("profile")), ("1", "ABS"))
        check("profile ABS: hold fan target applied", k.fan_target, 48.0)
        check("profile ABS: baseline kept", env.get("fan_baseline"), "35")
        check("profile ABS: applied saved", env.get("fan_applied"), "48")
        mv = k.macro_vars["_KCHAMBER"]
        check("profile ABS: soak vars synced",
              (mv.get("profile"), mv.get("fan_policy"), mv.get("fan_target_c"),
               mv.get("soak_target_c"), mv.get("soak_max_c"), mv.get("soak_timeout_s"),
               mv.get("chamber_target_c")),
              ("ABS", "hold", 48.0, 40.0, 55.0, 600.0, 45.0))

        st = await call(srv, "/server/k1os/chamber/profile", {"material": "nylon"})
        check("profile alias nylon -> PA", st["profile"], "PA")
        check("profile PA: hold fan target 50", k.fan_target, 50.0)
        check("profile PA: baseline still 35", comp._baseline, 35.0)
        st = await call(srv, "/server/k1os/chamber/profile", {"name": "ABS"})
        check("profile back to ABS", (st["profile"], k.fan_target), ("ABS", 48.0))

        # vent, then the start macro sets the profile target directly in
        # Klipper: a later profile change must still keep baseline 35
        await call(srv, "/server/k1os/chamber/vent", {"target": 25})
        k.fan_target = 48.0  # what _KCHAMBER_START does in Klipper
        st = await call(srv, "/server/k1os/chamber/profile", {"name": "PLA"})
        check("profile after start-macro target: baseline stays 35",
              (comp._baseline, comp.profile, k.fan_target), (35.0, "PLA", 30.0))
        st = await call(srv, "/server/k1os/chamber/profile", {"name": "ABS"})
        check("profile back to ABS again", (st["profile"], k.fan_target), ("ABS", 48.0))

        # START_PRINT MATERIAL= selects the profile automatically.
        await srv.methods["k1os_chamber_print_start"](material="petg")
        check("print start material: PETG selected and fan target applied",
              (comp.profile, k.fan_target, k.macro_vars["_KCHAMBER"].get("profile")),
              ("PETG", 30.0, "PETG"))
        await srv.methods["k1os_chamber_print_start"](material="bogus")
        check_true("print start material: unknown material keeps current profile",
                   comp.profile == "PETG" and k.fan_target == 30.0 and
                   "not recognised" in (comp.last_error or ""))
        check("print start material: profile persisted",
              read_env_simple(env_file).get("profile"), "PETG")
        # The macro selected ABS locally and applied 48 C; Moonraker only
        # records it and must not queue commands behind START_PRINT.
        await call(srv, "/server/k1os/chamber/profile", {"name": "PETG"})
        k.fan_target = 48.0
        gcode_before = len(k.gcode)
        await srv.methods["k1os_chamber_print_start"](material="ABS", applied=1)
        check("print start applied: profile and applied recorded without G-code",
              (comp.profile, comp._applied, k.fan_target, len(k.gcode)),
              ("ABS", 48.0, 48.0, gcode_before))
        check("print start applied: profile persisted",
              read_env_simple(env_file).get("profile"), "ABS")
        st = await call(srv, "/server/k1os/chamber/profile", {"name": "ABS"})
        check("profile back to ABS after material test", (st["profile"], k.fan_target), ("ABS", 48.0))

        err = await expect_http_error(
            srv.endpoints["/server/k1os/chamber/profile"][1](FakeRequest({"name": "BOGUS"})), 400)
        check_true("invalid profile rejected with 400", err is not None)
        err = await expect_http_error(
            srv.endpoints["/server/k1os/chamber/profile"][1](
                FakeRequest({"name": 'ABS"; M112 ;'})), 400)
        check_true("G-code injection profile name rejected with 400", err is not None)
        check("invalid profile: state unchanged",
              (comp.profile, k.fan_target, read_env_simple(env_file).get("profile")),
              ("ABS", 48.0, "ABS"))
        await srv.methods["k1os_chamber_profile"](name="NOPE")
        check_true("remote invalid profile reports and keeps state",
                   any("profile not changed" in r for r in k.responses) and
                   comp.profile == "ABS" and k.fan_target == 48.0)

        st = await call(srv, "/server/k1os/chamber/vent", {})
        check("vent default target 30", (st["fan"]["target"], k.fan_target), (30.0, 30.0))
        check("vent: baseline stays 35", comp._baseline, 35.0)
        st = await call(srv, "/server/k1os/chamber/vent", {"target": 25})
        check("vent explicit target 25", (st["fan"]["target"], k.fan_target), (25.0, 25.0))
        err = await expect_http_error(
            srv.endpoints["/server/k1os/chamber/vent"][1](FakeRequest({"target": "100"})), 400)
        check_true("vent target above maximum rejected with 400", err is not None)
        err = await expect_http_error(
            srv.endpoints["/server/k1os/chamber/vent"][1](
                FakeRequest({"target": "25; M112"})), 400)
        check_true("vent G-code injection rejected with 400", err is not None)
        check("vent invalid: target unchanged", k.fan_target, 25.0)

        gcode_before = len(k.gcode)
        st = await call(srv, "/server/k1os/chamber/disable", {})
        check("disable: enabled False", st["enabled"], False)
        env = read_env_simple(env_file)
        check("disable: env enabled 0 profile kept",
              (env.get("enabled"), env.get("profile")), ("0", "ABS"))
        check("disable: baseline/applied keys cleared",
              ("fan_baseline" in env, "fan_applied" in env), (False, False))
        check("disable: chamber fan target restored to 35", k.fan_target, 35.0)
        check_true("disable: restore sent SET_TEMPERATURE_FAN_TARGET TARGET=35",
                   any(g == "SET_TEMPERATURE_FAN_TARGET TEMPERATURE_FAN=chamber_fan TARGET=35"
                       for g in k.gcode[gcode_before:]))
        mv = k.macro_vars["_KCHAMBER"]
        check("disable: macro vars enabled False", mv.get("enabled"), False)
        check_true("disable: macro vars profile kept", mv.get("profile") == "ABS")
        check_true("disable: status line says off",
                   "off" in " ".join(st["lines"]).lower())

        gcode_before = len(k.gcode)
        st = await call(srv, "/server/k1os/chamber/disable", {})
        check("disable twice: idempotent, no new G-code", len(k.gcode), gcode_before)
        check("disable twice: target stays 35", k.fan_target, 35.0)

        # changing profile while disabled touches nothing on the fan
        gcode_before = len(k.gcode)
        st = await call(srv, "/server/k1os/chamber/profile", {"name": "PETG"})
        check("profile while disabled: saved",
              (st["profile"], read_env_simple(env_file).get("profile")), ("PETG", "PETG"))
        check("profile while disabled: no G-code", len(k.gcode), gcode_before)
        check("profile while disabled: fan target untouched", k.fan_target, 35.0)

        # re-enable without a profile uses the saved one and re-captures baseline
        st = await call(srv, "/server/k1os/chamber/enable", {})
        check("re-enable: uses saved PETG profile",
              (st["enabled"], st["profile"], k.fan_target), (True, "PETG", 30.0))
        check("re-enable: baseline 35 captured again", comp._baseline, 35.0)

    # --- persistence across reboot, Moonraker restart, custom baseline ----
    with tempfile.TemporaryDirectory() as tmp:
        env_file = os.path.join(tmp, "chamber.env")
        k = FakeKlippy()
        comp, srv, _ = make_component(mod, tmp, k, env_file=env_file)
        await klippy_ready(srv)
        await call(srv, "/server/k1os/chamber/enable", {"profile": "ABS"})
        check("persist: ABS applied 48 from baseline 35",
              (k.fan_target, comp._baseline, comp._applied), (48.0, 35.0, 48.0))
        env = read_env_simple(env_file)
        check("persist: env content",
              (env.get("enabled"), env.get("profile"),
               env.get("fan_baseline"), env.get("fan_applied")),
              ("1", "ABS", "35", "48"))

        # reboot: new Klipper (target back to stock 35) and new component
        k2 = FakeKlippy(fan_target=35.0)
        comp2, srv2, _ = make_component(mod, tmp, k2, env_file=env_file)
        check("reboot: state loaded before Klipper ready",
              (comp2.enabled, comp2.profile), (True, "ABS"))
        await klippy_ready(srv2)
        check("reboot: ABS fan target re-applied", k2.fan_target, 48.0)
        check("reboot: baseline restored from env", comp2._baseline, 35.0)
        mv = k2.macro_vars.get("_KCHAMBER", {})
        check("reboot: macro vars synced on ready",
              (mv.get("enabled"), mv.get("profile"), mv.get("soak_target_c")),
              (True, "ABS", 40.0))
        check_true("reboot: sync uses SET_GCODE_VARIABLE",
                   "SET_GCODE_VARIABLE MACRO=_KCHAMBER VARIABLE=enabled VALUE=True"
                   in "\n".join(k2.gcode))

        # Moonraker restart while Klipper keeps running with target 48
        comp3, srv3, _ = make_component(mod, tmp, k2, env_file=env_file)
        await klippy_ready(srv3)
        check("moonraker restart: baseline stays 35, target 48",
              (comp3._baseline, comp3._applied, k2.fan_target), (35.0, 48.0, 48.0))
        st = await call(srv3, "/server/k1os/chamber/disable", {})
        check("moonraker restart: disable restores 35", k2.fan_target, 35.0)
        env = read_env_simple(env_file)
        check("moonraker restart: disable clears pending keys",
              ("fan_baseline" in env, "fan_applied" in env), (False, False))

        # user changed the chamber fan target in printer config: use it as baseline
        k3 = FakeKlippy(fan_target=35.0)
        comp4, srv4, _ = make_component(mod, tmp, k3, env_file=env_file)
        await klippy_ready(srv4)
        await call(srv4, "/server/k1os/chamber/enable", {"profile": "ABS"})
        k3.fan_target = 48.0
        # simulate printer.cfg now says 40 on a fresh boot
        open(env_file, "w", encoding="utf-8").write(
            "enabled=1\nprofile=ABS\nfan_baseline=35\nfan_applied=48\n")
        k4 = FakeKlippy(fan_target=40.0)
        comp5, srv5, _ = make_component(mod, tmp, k4, env_file=env_file)
        await klippy_ready(srv5)
        check("custom config: new baseline 40 adopted, profile target 48 applied",
              (comp5._baseline, comp5._applied, k4.fan_target), (40.0, 48.0, 48.0))
        await call(srv5, "/server/k1os/chamber/disable", {})
        check("custom config: disable restores custom baseline 40", k4.fan_target, 40.0)

        # CLI-style offline disable left pending keys: component restores on start
        open(env_file, "w", encoding="utf-8").write(
            "enabled=0\nprofile=ABS\nfan_baseline=35\nfan_applied=48\n")
        k5 = FakeKlippy(fan_target=48.0)
        comp6, srv6, _ = make_component(mod, tmp, k5, env_file=env_file)
        await klippy_ready(srv6)
        check("pending restore: target restored to 35 while disabled",
              (k5.fan_target, comp6.enabled), (35.0, False))
        check_true("pending restore: no macro variable sync while disabled",
                   not any("SET_GCODE_VARIABLE" in g for g in k5.gcode))
        env = read_env_simple(env_file)
        check("pending restore: keys cleared",
              ("fan_baseline" in env, "fan_applied" in env), (False, False))
        # fresh Klipper already at 35: just clear the pending keys
        open(env_file, "w", encoding="utf-8").write(
            "enabled=0\nprofile=ABS\nfan_baseline=35\nfan_applied=48\n")
        k6 = FakeKlippy(fan_target=35.0)
        comp7, srv7, _ = make_component(mod, tmp, k6, env_file=env_file)
        await klippy_ready(srv7)
        check("pending restore after reboot: no fan command needed",
              (k6.fan_target, k6.gcode), (35.0, []))
        env = read_env_simple(env_file)
        check("pending restore after reboot: keys cleared",
              ("fan_baseline" in env, "fan_applied" in env), (False, False))

    # --- K1SE-like printer without chamber fan or sensor ------------------
    with tempfile.TemporaryDirectory() as tmp:
        k = FakeKlippy(objects=["heater_bed"])
        comp, srv, env_file = make_component(mod, tmp, k)
        await klippy_ready(srv)
        check("unavailable: not available, disabled, no G-code",
              (comp.available, comp.enabled, k.gcode), (False, False, []))
        st = await call(srv, "/server/k1os/chamber/enable", {"profile": "ABS"})
        check("unavailable: enable succeeds without fan",
              (st["enabled"], st["available"]), (True, False))
        check_true("unavailable: no fan command issued",
                   not any("SET_TEMPERATURE_FAN_TARGET" in g for g in k.gcode))
        check_true("unavailable: status explains missing objects",
                   any("not available" in l for l in st["lines"]))
        err = await expect_http_error(
            srv.endpoints["/server/k1os/chamber/vent"][1](FakeRequest({})), 409)
        check_true("unavailable: vent refused with 409", err is not None)
        await srv.methods["k1os_chamber_soak_begin"](target=40, timeout_s=5)
        await asyncio.sleep(0.35)
        check_true("unavailable: soak rejected and guarded",
                   comp._soak is None and k.interrupts >= 1)
        st = await call(srv, "/server/k1os/chamber/disable", {})
        check("unavailable: disable works", (st["enabled"], comp._baseline),
              (False, None))

    # --- fan target rejected by Klipper: reported, disable is clean -------
    with tempfile.TemporaryDirectory() as tmp:
        k = FakeKlippy()
        k.reject_targets.add(48.0)
        comp, srv, env_file = make_component(mod, tmp, k)
        await klippy_ready(srv)
        st = await call(srv, "/server/k1os/chamber/enable", {"profile": "ABS"})
        check("fan error: feature still enabled", st["enabled"], True)
        check_true("fan error: status carries the error",
                   "chamber fan policy failed" in (st.get("last_error") or ""))
        check("fan error: target unchanged", k.fan_target, 35.0)
        check("fan error: macro start hook is gated off (fan_ok False)",
              k.macro_vars.get("_KCHAMBER", {}).get("fan_ok"), False)
        await srv.methods["k1os_chamber_status"]()
        check_true("fan error: console warning shown",
                   any("Chamber warning:" in r for r in k.responses))
        gcode_before = len(k.gcode)
        st = await call(srv, "/server/k1os/chamber/disable", {})
        check("fan error: disable leaves no pending baseline",
              ("fan_baseline" in read_env_simple(env_file),
               "fan_applied" in read_env_simple(env_file)), (False, False))
        check("fan error: disable sends no restore command",
              any("SET_TEMPERATURE_FAN_TARGET" in g for g in k.gcode[gcode_before:]),
              False)

    # --- soak monitor: timeout, reached, over-limit, disable, bad target --
    with tempfile.TemporaryDirectory() as tmp:
        old_poll = mod.SOAK_POLL_S
        mod.SOAK_POLL_S = 0.05
        try:
            k = FakeKlippy()
            comp, srv, env_file = make_component(mod, tmp, k)
            await klippy_ready(srv)
            await call(srv, "/server/k1os/chamber/enable", {"profile": "ABS"})

            def set_temp(value):
                k.chamber_temp = value
                comp._on_status({"temperature_sensor chamber_temp": {"temperature": value}})

            # timeout
            set_temp(35.0)
            k.interrupts = 0
            await srv.methods["k1os_chamber_soak_begin"](target=40, timeout_s=0.12)
            check("soak timeout: active", (comp._soak["active"], comp._soak["target"],
                                           comp._soak["max_c"]), (True, 40.0, 55.0))
            await asyncio.sleep(0.3)
            check("soak timeout: monitor marks timeout",
                  comp._soak["reason"], "timeout")
            check_true("soak timeout: HEATER_INTERRUPT sent", k.interrupts >= 1)
            await srv.methods["k1os_chamber_soak_end"](temperature=35.0)
            check("soak timeout: inactive after end",
                  (comp._soak["active"], comp._soak["reason"]), (False, "timeout"))
            check_true("soak timeout: console explains timeout",
                       any("timed out" in r for r in k.responses))
            check("soak timeout: fan target stays ABS policy", k.fan_target, 48.0)

            # reached
            set_temp(41.0)
            k.interrupts = 0
            await srv.methods["k1os_chamber_soak_begin"](target=40, timeout_s=5)
            await asyncio.sleep(0.3)
            check("soak reached: monitor marks reached",
                  (comp._soak["reason"], comp._soak["last_temp"]), ("reached", 41.0))
            check("soak reached: no interrupt needed", k.interrupts, 0)
            await srv.methods["k1os_chamber_soak_end"](temperature=41.0)
            check_true("soak reached: console reports reached",
                       any("reached 41 C" in r for r in k.responses))
            check("soak reached: inactive", comp._soak["active"], False)

            # natural wait end (macro reports after wait before monitor tick)
            set_temp(39.0)
            await srv.methods["k1os_chamber_soak_begin"](target=40, timeout_s=5)
            await srv.methods["k1os_chamber_soak_end"](temperature=40.5)
            check("soak end: wait completion without monitor tick counts as reached",
                  comp._soak["reason"], "reached")

            # over limit
            set_temp(56.0)
            k.interrupts = 0
            await srv.methods["k1os_chamber_soak_begin"](target=40, timeout_s=5)
            await asyncio.sleep(0.3)
            check("soak over-limit: monitor marks over_max",
                  comp._soak["reason"], "over_max")
            check_true("soak over-limit: HEATER_INTERRUPT sent", k.interrupts >= 1)
            await srv.methods["k1os_chamber_soak_end"](temperature=56.0)
            check_true("soak over-limit: console names the limit",
                       any("above the 55 C limit" in r for r in k.responses))
            check("soak over-limit: inactive", comp._soak["active"], False)

            # disable during soak interrupts and restores the fan target
            set_temp(35.0)
            k.interrupts = 0
            await srv.methods["k1os_chamber_soak_begin"](target=40, timeout_s=5)
            check("soak disable: active before disable", comp._soak["active"], True)
            st = await call(srv, "/server/k1os/chamber/disable", {})
            check("soak disable: cancelled and target restored",
                  (comp._soak["active"], comp._soak["reason"], k.fan_target),
                  (False, "disabled", 35.0))
            check_true("soak disable: HEATER_INTERRUPT sent", k.interrupts >= 1)
            await srv.methods["k1os_chamber_soak_end"](temperature=35.0)
            check_true("soak disable: end reports cancelled",
                       any("cancelled" in r for r in k.responses))

            # re-enable, then bad target (above limit) rejected and guarded
            await call(srv, "/server/k1os/chamber/enable", {"profile": "ABS"})
            k.interrupts = 0
            await srv.methods["k1os_chamber_soak_begin"](target=60, timeout_s=5)
            await asyncio.sleep(0.4)
            check("soak bad target: no active soak",
                  bool(comp._soak and comp._soak.get("active")), False)
            check_true("soak bad target: guarded with HEATER_INTERRUPT",
                       k.interrupts >= 1)
            check_true("soak bad target: console reports why",
                       any("heat soak not started" in r for r in k.responses))
            check_true("soak bad target: status carries last error",
                       "above the 55 C" in (comp.status().get("last_error") or ""))
            check("soak bad target: fan policy kept", k.fan_target, 48.0)

            # macros for other profiles: PLA has no soak target -> rejected
            await call(srv, "/server/k1os/chamber/profile", {"name": "PLA"})
            k.interrupts = 0
            await srv.methods["k1os_chamber_soak_begin"](target=None, timeout_s=None)
            await asyncio.sleep(0.35)
            check("soak PLA without target: rejected",
                  "needs no chamber" in (comp.status().get("last_error") or ""), True)
        finally:
            mod.SOAK_POLL_S = old_poll

    # --- console output is one-line safe ----------------------------------
    with tempfile.TemporaryDirectory() as tmp:
        k = FakeKlippy()
        comp, srv, _ = make_component(mod, tmp, k)
        await klippy_ready(srv)
        await call(srv, "/server/k1os/chamber/enable", {"profile": "PC"})
        await srv.methods["k1os_chamber_status"]()
        check_true("status console lines are RESPOND messages with safe quotes",
                   all(r.startswith('RESPOND TYPE=echo MSG="') and r.count('"') == 2
                       for r in k.responses))
        check_true("status console mentions PC profile",
                   any("profile PC" in r for r in k.responses))


# --------------------------------------------------------------------------
# CLI tests
# --------------------------------------------------------------------------

def run_cli(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = mod.main(argv)
        except SystemExit as exc:
            code = int(exc.code or 0)
    return code, out.getvalue(), err.getvalue()


def cli_tests(mod):
    # fallback (Moonraker unreachable)
    with tempfile.TemporaryDirectory() as tmp:
        env_file = os.path.join(tmp, "data", "chamber.env")
        base = ["--api-url", "http://127.0.0.1:1", "--env-file", env_file,
                "--profiles-file", PROFILES]
        code, out, _err = run_cli(mod, base + ["status"])
        check("cli fallback status: exit 0 and says off", (code, "off" in out.lower()),
              (0, True))
        code, out, err = run_cli(mod, base + ["enable", "ABS"])
        check("cli fallback enable: exit 0", code, 0)
        env = read_env_simple(env_file)
        check("cli fallback enable: env written",
              (env.get("enabled"), env.get("profile")), ("1", "ABS"))
        code, out, _err = run_cli(mod, base + ["status"])
        check_true("cli fallback status: saved on and ABS",
                   code == 0 and "ABS" in out and "saved settings" in out)
        code, _out, err = run_cli(mod, base + ["profile", "BOGUS"])
        check("cli fallback invalid profile: exit 2", code, 2)
        check("cli fallback invalid profile: env unchanged",
              read_env_simple(env_file).get("profile"), "ABS")
        code, out, _err = run_cli(mod, base + ["profile", "nylon"])
        check("cli fallback profile alias: exit 0", code, 0)
        check("cli fallback profile alias: env PA",
              read_env_simple(env_file).get("profile"), "PA")
        code, out, _err = run_cli(mod, base + ["profiles"])
        check_true("cli profiles lists all profiles",
                   code == 0 and all(n in out for n in REQUIRED_PROFILES))
        code, out, err = run_cli(mod, base + ["vent"])
        check("cli fallback vent: exit 1 (needs component)", code, 1)
        code, out, _err = run_cli(mod, base + ["disable"])
        check("cli fallback disable: exit 0", code, 0)
        env = read_env_simple(env_file)
        check("cli fallback disable: enabled=0 profile kept",
              (env.get("enabled"), env.get("profile")), ("0", "PA"))
        code, _out, err = run_cli(mod, base + ["vent", "abc"])
        check("cli vent non-numeric: exit 2", code, 2)

    # HTTP mode against a tiny fake Moonraker endpoint
    requests = []
    state = {"enabled": False, "profile": "PLA", "lines": ["Chamber: off"]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, payload):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            requests.append(("GET", self.path, None))
            if self.path == "/server/k1os/chamber/status":
                self._send(200, state)
            elif self.path == "/server/k1os/chamber/profiles":
                data = json.load(open(PROFILES, encoding="utf-8"))
                self._send(200, data)
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8") if length else ""
            body = json.loads(raw) if raw else {}
            requests.append(("POST", self.path, body))
            if self.path == "/server/k1os/chamber/enable":
                if body.get("profile") == "BOGUS":
                    self._send(400, {"error": "unknown profile: 'BOGUS'"})
                    return
                state["enabled"] = True
                if body.get("profile"):
                    state["profile"] = body["profile"]
                self._send(200, dict(state, lines=["Chamber: on", "profile " + state["profile"]]))
            elif self.path == "/server/k1os/chamber/profile":
                if body.get("name") in ("BOGUS", "PC"):
                    self._send(400, {"error": "unknown profile: %r" % body.get("name")})
                    return
                state["profile"] = body.get("name", state["profile"])
                self._send(200, dict(state, lines=["Chamber: profile " + state["profile"]]))
            elif self.path == "/server/k1os/chamber/disable":
                state["enabled"] = False
                self._send(200, dict(state, lines=["Chamber: off"]))
            elif self.path == "/server/k1os/chamber/vent":
                self._send(200, dict(state, lines=["Chamber: vent " + str(body.get("target"))]))
            else:
                self._send(404, {"error": "not found"})

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    url = "http://127.0.0.1:%d" % httpd.server_address[1]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = os.path.join(tmp, "chamber.env")
            base = ["--api-url", url, "--env-file", env_file, "--profiles-file", PROFILES]
            code, out, _err = run_cli(mod, base + ["enable", "ABS"])
            check("cli http enable: exit 0 and prints lines",
                  (code, "profile ABS" in out), (0, True))
            check("cli http enable: request body",
                  requests[-1], ("POST", "/server/k1os/chamber/enable", {"profile": "ABS"}))
            check("cli http enable: no local env fallback written",
                  os.path.exists(env_file), False)
            code, out, _err = run_cli(mod, base + ["profile", "tpu"])
            check("cli http profile alias: normalised and posted",
                  (code, requests[-1]), (0, ("POST", "/server/k1os/chamber/profile", {"name": "TPU"})))
            code, out, err = run_cli(mod, base + ["profile", "BOGUS"])
            check("cli http profile invalid: exit 2 locally, not sent",
                  (code, "unknown profile" in err), (2, True))
            code, out, err = run_cli(mod, base + ["disable"])
            check("cli http disable: posted and exit 0",
                  (code, requests[-1][0], requests[-1][1], requests[-1][2]),
                  (0, "POST", "/server/k1os/chamber/disable", {}))
            code, out, _err = run_cli(mod, base + ["vent", "28"])
            check("cli http vent: numeric target posted",
                  (code, requests[-1]), (0, ("POST", "/server/k1os/chamber/vent", {"target": 28.0})))
            code, out, _err = run_cli(mod, base + ["status"])
            check_true("cli http status: exit 0 and prints server lines",
                       code == 0 and "Chamber:" in out)
            code, out, _err = run_cli(mod, base + ["--json", "status"])
            check("cli http status --json: valid JSON with lines",
                  (code, json.loads(out).get("lines")), (0, ["Chamber: off"]))
            # server-side HTTP error is reported, no fallback write
            # (use a fresh env path to prove nothing is written on errors)
            err_env = os.path.join(tmp, "err.env")
            base_err = ["--api-url", url, "--env-file", err_env, "--profiles-file", PROFILES]
            code, out, err = run_cli(mod, base_err + ["profile", "PC"])
            check("cli http server error: exit 1 and message", (code, "unknown profile" in err),
                  (1, True))
            check("cli http server error: no fallback env file", os.path.exists(err_env), False)
            code, out, err = run_cli(mod, base_err + ["vent", "999"])
            check("cli vent out-of-range: exit 2 locally", code, 2)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def main() -> int:
    global PROFILES, CFG, CONF, WRAPPER
    base = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(__file__))
    PROFILES = os.path.join(base, "k1os-chamber-profiles.json")
    CFG = os.path.join(base, "k1os_chamber.cfg")
    CONF = os.path.join(base, "k1os-chamber-moonraker.conf")
    WRAPPER = os.path.join(base, "k1os-chamber")
    component_path = os.path.join(base, "k1os_chamber.py")
    cli_path = os.path.join(base, "k1os_chamber_cli.py")
    comp_mod = load_module("k1os_chamber", component_path)
    cli_mod = load_module("k1os_chamber_cli", cli_path)
    static_checks(comp_mod)
    asyncio.run(component_tests(comp_mod))
    cli_tests(cli_mod)
    if FAILS:
        print("k1os_chamber: %d FAILED" % FAILS)
        return 1
    print("k1os_chamber: all tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
