#!/usr/bin/env python3
"""k1os-chamber: opt-in chamber/heat-soak profiles for Datel OS (CLI).

Talks to Moonraker's k1os_chamber component on the local printer
(http://127.0.0.1:7125 by default). If Moonraker is not reachable, enable,
disable and profile changes are saved to the env file for the next start;
fan targets cannot be changed without the component.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Tuple

DEFAULT_API_URL = "http://127.0.0.1:7125"
DEFAULT_ENV_FILE = "/usr/data/k1os/chamber.env"
DEFAULT_PROFILES_FILE = "/usr/share/k1os/chamber-profiles.json"
API_PREFIX = "/server/k1os/chamber"
VALID_PROFILES = ["PLA", "PETG", "TPU", "ABS", "ASA", "PA", "PC"]


class ApiError(Exception):
    def __init__(self, message: str, code: int = 0, http_error: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_error = http_error


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _fmt_num(value: Any) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "?"
    if not math.isfinite(num):
        return "?"
    if abs(num - round(num)) < 1e-6:
        return str(int(round(num)))
    return ("%.1f" % num).rstrip("0").rstrip(".")


def read_env(path: str) -> Dict[str, str]:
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
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        env[key] = val
    return env


def write_env(path: str, updates: Dict[str, Optional[str]]) -> None:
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
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
    os.replace(tmp, path)


def load_profiles(path: str) -> Tuple[str, Dict[str, str], Dict[str, Dict[str, Any]]]:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("profiles file is not a JSON object")
    raw_profiles = data.get("profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        raise ValueError("profiles file has no profiles")
    profiles: Dict[str, Dict[str, Any]] = {}
    for raw_name, raw in raw_profiles.items():
        if isinstance(raw_name, str) and isinstance(raw, dict):
            profiles[raw_name.strip().upper()] = raw
    if not profiles:
        raise ValueError("profiles file has no usable profiles")
    aliases: Dict[str, str] = {}
    raw_aliases = data.get("aliases") or {}
    if isinstance(raw_aliases, dict):
        for raw_alias, raw_target in raw_aliases.items():
            if isinstance(raw_alias, str) and isinstance(raw_target, str):
                aliases[raw_alias.strip().upper()] = raw_target.strip().upper()
    default = str(data.get("default") or next(iter(profiles))).strip().upper()
    if default not in profiles:
        default = next(iter(profiles))
    return default, aliases, profiles


def resolve_name(name: str, profiles: Dict[str, Any], aliases: Dict[str, str]) -> str:
    key = str(name).strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9+_-]{0,23}", key or ""):
        raise ValueError(f"unknown profile: {name!r}")
    key = aliases.get(key, key)
    if key not in profiles:
        raise ValueError(
            f"unknown profile: {name!r} (use {', '.join(sorted(profiles))})")
    return key


def profile_brief(name: str, profile: Dict[str, Any]) -> str:
    soak_target = profile.get("soak_target_c", 0) or 0
    if soak_target:
        soak = (f"soak >={_fmt_num(soak_target)} C up to "
                f"{_fmt_num(profile.get('soak_timeout_min', 0))} min "
                f"(limit {_fmt_num(profile.get('chamber_max_c'))} C)")
    else:
        soak = "no soak"
    bed = profile.get("bed_temp_range_c") or [0, 0]
    nozzle = profile.get("nozzle_temp_range_c") or [0, 0]
    policy = profile.get("fan_policy", "exhaust")
    policy_text = ("hold (off below target, exhaust above)"
                   if policy == "hold" else "exhaust (runs above target)")
    return (
        f"{name}: chamber ~{_fmt_num(profile.get('chamber_target_c'))} C; {soak}; "
        f"fan {policy_text} at {_fmt_num(profile.get('fan_target_c'))} C; "
        f"bed {_fmt_num(bed[0])}-{_fmt_num(bed[1])} C; "
        f"nozzle {_fmt_num(nozzle[0])}-{_fmt_num(nozzle[1])} C")


def profile_lines(name: str, profile: Dict[str, Any]) -> List[str]:
    lines = [profile_brief(name, profile)]
    notes = str(profile.get("notes") or "").strip()
    if notes:
        lines.append(f"  {notes}")
    return lines


def fallback_lines(api_url: str, env_file: str, profiles_file: str) -> List[str]:
    env = read_env(env_file)
    try:
        default, aliases, profiles = load_profiles(profiles_file)
    except (OSError, ValueError) as exc:
        return [f"Chamber: Moonraker not reachable at {api_url}; saved settings: "
                f"{env_file} (profiles unavailable: {exc})"]
    enabled = _truthy(env.get("enabled", "0"))
    name = env.get("profile", "") or default
    try:
        name = resolve_name(name, profiles, aliases)
    except ValueError:
        name = default
    header = (f"Chamber: saved settings only (Moonraker not reachable at {api_url}; "
              f"{env_file})")
    if not enabled:
        return [
            header,
            f"Chamber: off (opt-in, default off). Selected profile: {name}. "
            "Enable with 'k1os-chamber enable' or CHAMBER_ENABLE.",
        ]
    profile = profiles[name]
    lines = [header, profile_brief(name, profile)]
    lines.append("Chamber: on (saved); live fan targets and heat-soak waits "
                 "need the Moonraker component")
    return lines


def _extract_error(payload: Any, fallback: str) -> str:
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)
        if err:
            return str(err)
        if payload.get("message"):
            return str(payload["message"])
    return fallback


def api_request(api_url: str, method: str, path: str,
                body: Optional[Dict[str, Any]] = None,
                timeout: float = 5.0) -> Any:
    url = api_url.rstrip("/") + API_PREFIX + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {}
        message = _extract_error(payload, exc.reason or f"HTTP {exc.code}")
        raise ApiError(message, exc.code, http_error=True) from None
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ApiError(f"Moonraker not reachable at {api_url}: {reason}",
                       0, http_error=False) from None
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except ValueError:
        raise ApiError("Moonraker returned a response that is not JSON",
                       0, http_error=True) from None
    if isinstance(payload, dict) and set(payload.keys()) == {"result"}:
        payload = payload["result"]
    return payload


def _print_payload(payload: Any, json_output: bool) -> None:
    if json_output:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return
    if isinstance(payload, dict) and payload.get("lines"):
        for line in payload["lines"]:
            print(line)
    elif isinstance(payload, str):
        print(payload)
    else:
        print(json.dumps(payload, indent=2, sort_keys=True))


def _saved_message(env_file: str) -> str:
    return (f"Chamber: saved to {env_file}; Moonraker is not reachable, so the "
            "change takes effect when Moonraker starts (or is applied by the component)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="k1os-chamber",
        description="Datel OS opt-in material-aware chamber and heat-soak profiles "
                    "(off by default).")
    parser.add_argument("--api-url", default=os.environ.get("K1OS_CHAMBER_API")
                        or os.environ.get("K1OS_MOONRAKER_URL") or DEFAULT_API_URL,
                        help=f"Moonraker URL (default {DEFAULT_API_URL})")
    parser.add_argument("--env-file", default=os.environ.get("K1OS_CHAMBER_ENV")
                        or DEFAULT_ENV_FILE,
                        help=f"settings file (default {DEFAULT_ENV_FILE})")
    parser.add_argument("--profiles-file", default=os.environ.get("K1OS_CHAMBER_PROFILES")
                        or DEFAULT_PROFILES_FILE,
                        help=f"profiles file (default {DEFAULT_PROFILES_FILE})")
    parser.add_argument("--json", action="store_true", dest="json_output",
                        help="print raw JSON where the command has a response")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    sub.add_parser("status", help="show state, profile and live chamber temperatures")
    sub.add_parser("profiles", help="list the material profiles")

    p_profile = sub.add_parser("profile", help="show or select the material profile")
    p_profile.add_argument("name", nargs="?", help="PLA, PETG, TPU, ABS, ASA, PA or PC")

    p_enable = sub.add_parser("enable", help="enable chamber profiles (persists)")
    p_enable.add_argument("profile", nargs="?", help="optional material profile to select")

    sub.add_parser("disable", help="disable chamber profiles and restore the fan target")

    p_vent = sub.add_parser("vent", help="run the chamber/exhaust fan to cool the chamber")
    p_vent.add_argument("target", nargs="?", help="fan target in C (default 30)")

    sub.add_parser("help", help="show this help")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or "status"
    if command == "help":
        parser.print_help()
        return 0
    api_url, env_file, profiles_file = args.api_url, args.env_file, args.profiles_file
    json_output = bool(args.json_output)

    if command == "status":
        try:
            payload = api_request(api_url, "GET", "/status")
            _print_payload(payload, json_output)
            return 0
        except ApiError as exc:
            if exc.http_error:
                print(f"k1os-chamber: {exc.message}", file=sys.stderr)
                return 1
            for line in fallback_lines(api_url, env_file, profiles_file):
                print(line)
            return 0

    if command == "profiles":
        try:
            default, aliases, profiles = load_profiles(profiles_file)
        except (OSError, ValueError) as exc:
            try:
                payload = api_request(api_url, "GET", "/profiles")
            except ApiError as api_exc:
                print(f"k1os-chamber: cannot read {profiles_file}: {exc}", file=sys.stderr)
                return 1
            _print_payload(payload, json_output)
            return 0
        if json_output:
            print(json.dumps({"default": default, "aliases": aliases, "profiles": profiles},
                             indent=2, sort_keys=True))
            return 0
        print(f"Profiles (default {default}): {', '.join(sorted(profiles))}")
        for name in sorted(profiles):
            for line in profile_lines(name, profiles[name]):
                print(line)
        alias_text = ", ".join(f"{k}->{v}" for k, v in sorted(aliases.items()))
        if alias_text:
            print(f"Aliases: {alias_text}")
        return 0

    if command == "profile":
        if args.name is None:
            try:
                payload = api_request(api_url, "GET", "/status")
                _print_payload(payload, json_output)
                return 0
            except ApiError as exc:
                if exc.http_error:
                    print(f"k1os-chamber: {exc.message}", file=sys.stderr)
                    return 1
                for line in fallback_lines(api_url, env_file, profiles_file):
                    print(line)
                return 0
        try:
            default, aliases, profiles = load_profiles(profiles_file)
            name = resolve_name(args.name, profiles, aliases)
        except (OSError, ValueError) as exc:
            print(f"k1os-chamber: {exc}", file=sys.stderr)
            return 2
        try:
            payload = api_request(api_url, "POST", "/profile", {"name": name})
            _print_payload(payload, json_output)
            return 0
        except ApiError as exc:
            if exc.http_error:
                print(f"k1os-chamber: {exc.message}", file=sys.stderr)
                return 1
            try:
                write_env(env_file, {"profile": name})
            except OSError as io_exc:
                print(f"k1os-chamber: cannot write {env_file}: {io_exc}", file=sys.stderr)
                return 1
            print(_saved_message(env_file))
            for line in fallback_lines(api_url, env_file, profiles_file):
                print(line)
            return 0

    if command == "enable":
        name: Optional[str] = None
        if args.profile is not None:
            try:
                default, aliases, profiles = load_profiles(profiles_file)
                name = resolve_name(args.profile, profiles, aliases)
            except (OSError, ValueError) as exc:
                print(f"k1os-chamber: {exc}", file=sys.stderr)
                return 2
        body: Dict[str, Any] = {}
        if name is not None:
            body["profile"] = name
        try:
            payload = api_request(api_url, "POST", "/enable", body)
            _print_payload(payload, json_output)
            return 0
        except ApiError as exc:
            if exc.http_error:
                print(f"k1os-chamber: {exc.message}", file=sys.stderr)
                return 1
            updates: Dict[str, Optional[str]] = {"enabled": "1"}
            if name is not None:
                updates["profile"] = name
            try:
                write_env(env_file, updates)
            except OSError as io_exc:
                print(f"k1os-chamber: cannot write {env_file}: {io_exc}", file=sys.stderr)
                return 1
            print(_saved_message(env_file))
            for line in fallback_lines(api_url, env_file, profiles_file):
                print(line)
            return 0

    if command == "disable":
        try:
            payload = api_request(api_url, "POST", "/disable", {})
            _print_payload(payload, json_output)
            return 0
        except ApiError as exc:
            if exc.http_error:
                print(f"k1os-chamber: {exc.message}", file=sys.stderr)
                return 1
            try:
                # Leave fan_baseline/fan_applied in place: the component
                # restores the chamber fan target on its next start.
                write_env(env_file, {"enabled": "0"})
            except OSError as io_exc:
                print(f"k1os-chamber: cannot write {env_file}: {io_exc}", file=sys.stderr)
                return 1
            print(_saved_message(env_file))
            for line in fallback_lines(api_url, env_file, profiles_file):
                print(line)
            return 0

    if command == "vent":
        body: Dict[str, Any] = {}
        if args.target is not None:
            try:
                target = float(args.target)
            except ValueError:
                print("k1os-chamber: target must be a number in degrees C", file=sys.stderr)
                return 2
            if not math.isfinite(target) or target < 0 or target > 120:
                print("k1os-chamber: target must be between 0 and 120 C", file=sys.stderr)
                return 2
            body["target"] = target
        try:
            payload = api_request(api_url, "POST", "/vent", body)
            _print_payload(payload, json_output)
            return 0
        except ApiError as exc:
            print(f"k1os-chamber: {exc.message}", file=sys.stderr)
            return 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
