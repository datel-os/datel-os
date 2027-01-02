# k1os_powerloss: power-loss checkpoint and resume for Datel OS.
#
# Runs inside Moonraker. While a print is active it saves a small JSON
# checkpoint to /usr/data/k1os/powerloss every checkpoint_interval seconds
# (only when something changed, plus on state transitions), and marks it done
# when the print completes or is cancelled. After a power loss the next boot
# finds the incomplete checkpoint, announces it in the console / log / buzzer
# and stays idle until the user asks for POWERLOSS_RESUME (or the CLI/HTTP
# endpoint). Resuming builds a new G-code file in the G-code directory from
# the original at the next complete layer and starts it with
# SDCARD_PRINT_FILE; the original file is never modified.
#
# Design notes:
#  - Everything here is stdlib + Moonraker APIs (no Klipper Python extras).
#    Pure logic (checkpoint store, G-code scanner, resume generator) is kept
#    free of Moonraker imports so the host tests can load this file directly.
#  - The checkpoint is written atomically (tmp + fsync + rename + directory
#    fsync) from a worker thread so a slow eMMC write cannot stall Moonraker.
#  - The resume generator streams the original file line by line: memory use
#    is proportional to the layer count, not the file size.
#  - Nothing is written outside checkpoint_dir and the G-code directory.
#
# MIT License, part of Datel OS.

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import tempfile
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from ..common import WebRequest
    from ..confighelper import ConfigHelper
    from .klippy_apis import KlippyAPI

LOG_PREFIX = "k1os_powerloss"
SCHEMA_VERSION = 1
CHECKPOINT_FILE = "checkpoint.json"
RESUME_META_FILE = "resume_meta.json"
RESUME_PREFIX = "k1os_powerloss_resume_"
DEFAULT_CHECKPOINT_DIR = "/usr/data/k1os/powerloss"
DEFAULT_GCODES_DIR = "/usr/data/k1os/printer_data/gcodes"
DEFAULT_BEEP_CMD = "/usr/bin/k1os-beep"
MAX_CHECKPOINT_BYTES = 256 * 1024

DEFAULT_RESUME_OPTIONS: Dict[str, float] = {
    "prime_mm": 3.0,
    "retract_mm": 1.0,
    "purge_x": 10.0,
    "purge_y": 10.0,
    "travel_feedrate": 6000.0,
    "z_feedrate": 600.0,
    "safe_lift_mm": 10.0,
    "probe_margin_mm": 3.0,
}
# Klipper macro called by the resume G-code after G28. It loads the saved
# "default" bed mesh when one exists (bed_mesh does not auto-load it unless
# bed_mesh_default is configured). Must contain letters/underscores only:
# Klipper ends a command name at the first digit.
DEFAULT_MESH_MACRO = "POWERLOSS_RESUME_PREPARE"

# Print-head footprint around the nozzle on the K1 family (Cura's
# machine_head_with_fans_polygon: X -26..32 mm, Y -32..34 mm).  A probe spot
# must keep this rectangle, plus probe_margin_mm, clear of the printed area
# and the start macro's purge line.
PROBE_HEAD_HALF_X_MM = 32.0
PROBE_HEAD_HALF_Y_MM = 34.0
# CX_PRINT_DRAW_ONE_LINE draws its purge from (5, 5) to (105, 5), ~0.5 mm wide.
PURGE_LINE_RECT = (5.0, 4.75, 105.5, 5.25)
DEFAULT_PROBE_AREA = (5.0, 5.0, 215.0, 215.0)

# Fields requested from Klipper. Subscriptions are filtered against the
# object list reported by Klippy, so an optional object that does not exist
# never breaks the subscription.
SUBSCRIPTIONS: Dict[str, List[str]] = {
    "print_stats": [
        "state", "filename", "info",
        "print_duration", "total_duration", "filament_used",
    ],
    "virtual_sdcard": [
        "file_path", "file_position", "file_size", "progress", "is_active",
    ],
    "toolhead": ["position", "homed_axes", "axis_maximum"],
    "gcode_move": ["gcode_position", "speed_factor", "extrude_factor", "speed"],
    "extruder": ["temperature", "target"],
    "heater_bed": ["temperature", "target"],
    "fan": ["value", "speed"],
    "display_status": ["progress", "message"],
    "gcode_macro PAUSE": ["hotend_temp"],
    "gcode_macro PRINTER_PARAM": ["hotend_temp"],
}


# ---------------------------------------------------------------------------
# Errors and small helpers
# ---------------------------------------------------------------------------

class PowerLossError(Exception):
    """Expected, user-visible error (bad checkpoint, busy printer, ...)."""


class ResumeError(PowerLossError):
    """The resume file cannot be generated safely."""


def _finite(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(out):
        return default
    return out


def _clamp(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _iso_time(timestamp: float) -> str:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(timestamp)))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _age_text(seconds: Any) -> str:
    value = _finite(seconds, -1.0)
    if value is None or value < 0:
        return ""
    if value < 90:
        return f"{int(value)}s"
    if value < 5400:
        return f"{int(value // 60)}m"
    if value < 172800:
        return f"{value / 3600:.1f}h"
    return f"{value / 86400:.1f}d"


def _gcode_str(text: str) -> str:
    """A string that is safe inside RESPOND MSG="..."."""
    return re.sub(r'[\r\n"\\]', " ", text).strip()


def _comment_safe(text: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(text)).strip()


def _fmt_num(value: float, decimals: int = 3) -> str:
    text = f"{float(value):.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("", "-0"):
        text = "0"
    return text


# ---------------------------------------------------------------------------
# Atomic file helpers and checkpoint store
# ---------------------------------------------------------------------------

def fsync_directory(path: str) -> None:
    """Best-effort fsync of a directory (makes a rename durable)."""
    if os.name == "nt":
        return
    try:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_bytes(path: str, data: bytes, mode: int = 0o644) -> None:
    """Write data to path atomically and durably (unique tmp + fsync + rename)."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    # mkstemp guarantees a unique temporary file even when two worker threads
    # (for example a cancelled checkpoint save and a completion save) overlap.
    fd, tmp = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.", suffix=".tmp", dir=directory)
    try:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        fsync_directory(directory)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path: str, data: Dict[str, Any]) -> None:
    payload = json.dumps(data, indent=1, sort_keys=True, allow_nan=False).encode("utf-8") + b"\n"
    atomic_write_bytes(path, payload)


def normalize_rel_filename(name: Any) -> str:
    """Validate a G-code filename relative to the G-code directory."""
    if not isinstance(name, str):
        raise ResumeError("filename is not a string")
    name = name.strip()
    if not name or len(name) > 1024:
        raise ResumeError("empty or overlong filename")
    if any(ord(ch) < 32 for ch in name) or "\x7f" in name:
        raise ResumeError(f"filename contains control characters: {name!r}")
    if name.startswith("/") or "\\" in name or ":" in name:
        raise ResumeError(f"unsafe filename: {name!r}")
    parts = name.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise ResumeError(f"unsafe filename: {name!r}")
    return name


def resolve_under(base_dir: str, name: Any) -> str:
    """Resolve a relative filename below base_dir, rejecting escapes/symlinks out."""
    rel = normalize_rel_filename(name)
    base = os.path.realpath(base_dir)
    full = os.path.realpath(os.path.join(base, *rel.split("/")))
    if full == base or not full.startswith(base + os.sep):
        raise ResumeError(f"path escapes the G-code directory: {name!r}")
    return full


def make_resume_filename(original: Any) -> str:
    """Deterministic, ASCII-only resume file name for an original file."""
    rel = normalize_rel_filename(original)
    base = rel.rsplit("/", 1)[-1]
    stem = os.path.splitext(base)[0]
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")[:40] or "print"
    digest = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:8]
    return f"{RESUME_PREFIX}{safe}_{digest}.gcode"


def is_resume_filename(name: Any) -> bool:
    return (
        isinstance(name, str)
        and name.startswith(RESUME_PREFIX)
        and name.endswith(".gcode")
        and "/" not in name
        and "\\" not in name
        and ".." not in name
    )


def validate_checkpoint(data: Any) -> Dict[str, Any]:
    """Validate and normalise a checkpoint record. Raises PowerLossError."""
    if not isinstance(data, dict):
        raise PowerLossError("checkpoint is not a JSON object")
    schema = data.get("schema")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema < 1 or schema > SCHEMA_VERSION:
        raise PowerLossError(f"unsupported checkpoint schema {schema!r}")
    if not isinstance(data.get("complete"), bool):
        raise PowerLossError("checkpoint has no boolean 'complete' flag")
    filename = normalize_rel_filename(data.get("filename"))

    out: Dict[str, Any] = dict(data)
    out["schema"] = schema
    out["complete"] = data["complete"]
    out["completion"] = str(data.get("completion") or "")
    out["filename"] = filename
    active_filename = data.get("active_filename") or filename
    out["active_filename"] = str(active_filename)
    out["source"] = "resume" if data.get("source") == "resume" else "original"
    out["state"] = str(data.get("state") or "")
    out["file_position"] = max(0, int(_finite(data.get("file_position"), 0.0) or 0.0))
    out["file_size"] = max(0, int(_finite(data.get("file_size"), 0.0) or 0.0))
    out["progress"] = _clamp(_finite(data.get("progress"), 0.0) or 0.0, 0.0, 1.0)
    for key in ("current_layer", "total_layer"):
        out[key] = _as_int(data.get(key))
    layer_source = data.get("layer_source")
    out["layer_source"] = layer_source if layer_source in ("stats", "file") else None
    out["updated_at"] = max(0.0, _finite(data.get("updated_at"), 0.0) or 0.0)
    out["updated_iso"] = str(data.get("updated_iso") or _iso_time(out["updated_at"]))
    out["resume_count"] = max(0, _as_int(data.get("resume_count")) or 0)
    out["homed_axes"] = str(data.get("homed_axes") or "")

    pos = data.get("position")
    if isinstance(pos, dict):
        clean_pos = {}
        for axis in ("x", "y", "z", "e"):
            val = _finite(pos.get(axis))
            if val is not None:
                clean_pos[axis] = val
        out["position"] = clean_pos if "x" in clean_pos and "y" in clean_pos else None
    else:
        out["position"] = None

    for key in ("extruder", "heater_bed"):
        raw = data.get(key)
        item = {"temperature": 0.0, "target": 0.0}
        if isinstance(raw, dict):
            item["temperature"] = _finite(raw.get("temperature"), 0.0) or 0.0
            item["target"] = _finite(raw.get("target"), 0.0) or 0.0
        out[key] = item

    out["fan"] = _clamp(_finite(data.get("fan"), 0.0) or 0.0, 0.0, 1.0)
    out["speed_factor"] = _finite(data.get("speed_factor"), 1.0) or 1.0
    out["extrude_factor"] = _finite(data.get("extrude_factor"), 1.0) or 1.0
    ctx = data.get("resume_context")
    if isinstance(ctx, dict):
        clean_ctx = {}
        for key in ("resume_filename", "cut_offset", "body_start_offset"):
            if key in ctx:
                clean_ctx[key] = ctx[key]
        out["resume_context"] = clean_ctx
    else:
        out.pop("resume_context", None)
    return out


def load_checkpoint_file(path: str) -> Optional[Dict[str, Any]]:
    """Read checkpoint.json. None if missing; raises PowerLossError if bad."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_CHECKPOINT_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PowerLossError(f"cannot read checkpoint: {exc}")
    if len(raw) > MAX_CHECKPOINT_BYTES:
        raise PowerLossError("checkpoint file is unreasonably large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PowerLossError(f"checkpoint is not valid JSON: {exc}")
    return validate_checkpoint(data)


class CheckpointStore:
    """Files under checkpoint_dir: checkpoint.json and resume_meta.json."""

    def __init__(self, directory: str) -> None:
        self.dir = directory
        self.path = os.path.join(directory, CHECKPOINT_FILE)
        self.meta_path = os.path.join(directory, RESUME_META_FILE)

    def ensure_dir(self) -> None:
        os.makedirs(self.dir, exist_ok=True)

    def load(self) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Returns (checkpoint or None, error or None). Bad files are quarantined."""
        try:
            return load_checkpoint_file(self.path), None
        except PowerLossError as exc:
            dest = self.quarantine(self.path)
            note = f"; moved aside to {os.path.basename(dest)}" if dest else ""
            return None, f"{exc}{note}"

    def save(self, data: Dict[str, Any]) -> None:
        record = dict(data)
        record.setdefault("schema", SCHEMA_VERSION)
        self.ensure_dir()
        atomic_write_json(self.path, record)

    def quarantine(self, path: str) -> Optional[str]:
        try:
            stat = os.stat(path)
        except OSError:
            return None
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(stat.st_mtime))
        dest = os.path.join(self.dir, f"checkpoint.corrupt-{stamp}.json")
        counter = 1
        while os.path.exists(dest):
            dest = os.path.join(self.dir, f"checkpoint.corrupt-{stamp}-{counter}.json")
            counter += 1
        try:
            os.replace(path, dest)
            fsync_directory(self.dir)
            return dest
        except OSError:
            return None

    def remove(self) -> None:
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            return
        fsync_directory(self.dir)

    def load_resume_meta(self) -> Optional[Dict[str, Any]]:
        try:
            with open(self.meta_path, "rb") as handle:
                raw = handle.read(64 * 1024)
            data = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        name = data.get("resume_filename")
        original = data.get("original_filename")
        if not is_resume_filename(name):
            return None
        try:
            original = normalize_rel_filename(original)
        except PowerLossError:
            return None
        cut = _as_int(data.get("cut_offset"))
        body = _as_int(data.get("body_start_offset"))
        if cut is None or body is None or cut < 0 or body < 0:
            return None
        meta = dict(data)
        meta["resume_filename"] = name
        meta["original_filename"] = original
        meta["cut_offset"] = cut
        meta["body_start_offset"] = body
        meta["original_size"] = max(0, _as_int(data.get("original_size")) or 0)
        return meta

    def save_resume_meta(self, meta: Dict[str, Any]) -> None:
        self.ensure_dir()
        atomic_write_json(self.meta_path, meta)

    def clear_resume_meta(self) -> None:
        try:
            os.unlink(self.meta_path)
            fsync_directory(self.dir)
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------------------
# G-code scanner: layers, byte offsets, relative/absolute E, temperatures
# ---------------------------------------------------------------------------

_CMD_RE = re.compile(r"^([GM])(\d+)")
_PARAM_RE = re.compile(r"([A-Za-z])\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[Ee][-+]?\d+)?)")
_KV_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[Ee][-+]?\d+)?)")
_LAYER_RE = re.compile(r"^\s*;\s*LAYER\s*:\s*(\d+)\b", re.I)
_LAYER_CHANGE_RE = re.compile(r"^\s*;\s*LAYER_CHANGE\b", re.I)
_Z_COMMENT_RE = re.compile(r"^\s*;\s*Z\s*:\s*([-+]?(?:\d+\.?\d*|\.\d+))", re.I)
_LAYER_COUNT_RE = re.compile(r"^\s*;\s*LAYER_COUNT\s*:\s*(\d+)\b", re.I)
_LAYER_INSERT_LIMIT = 200000

_STATE_KEYS = (
    "x", "y", "z", "e", "abs_xyz", "abs_e", "f",
    "ext_target", "bed_target", "fan",
)


def _snapshot(state: Dict[str, Any]) -> Dict[str, Any]:
    return {key: state[key] for key in _STATE_KEYS}


def _parse_gcode_line(text: str) -> Optional[Tuple[str, int, Dict[str, float]]]:
    """Parse one G-code line. Returns ("G"|"M"|"STATS", number, params)."""
    comment = text.find(";")
    if comment >= 0:
        text = text[:comment]
    stripped = text.strip()
    if not stripped:
        return None
    upper = stripped.upper()
    if upper.startswith("SET_PRINT_STATS_INFO"):
        params: Dict[str, float] = {}
        for match in _KV_RE.finditer(upper[len("SET_PRINT_STATS_INFO"):]):
            params[match.group(1)] = float(match.group(2))
        return "STATS", 0, params
    if upper[0] == "N":
        match = re.match(r"^N\d+\s*", upper)
        if match:
            upper = upper[match.end():]
            if not upper:
                return None
    match = _CMD_RE.match(upper)
    if not match:
        return None
    letter = match.group(1)
    number = int(match.group(2))
    params = {}
    for pmatch in _PARAM_RE.finditer(upper[match.end():]):
        params[pmatch.group(1)] = float(pmatch.group(2))
    return letter, number, params


def scan_gcode(path: str, probe_offset: int = 0) -> Dict[str, Any]:
    """Stream a G-code file and index its layers and interpreter state.

    Tracks absolute/relative XYZ and E, G92 resets, the current E/Z/feedrate,
    last M104/M109/M140/M190 targets and layer markers:
      ;LAYER:<n>                    (Cura / Creality Print)
      ;LAYER_CHANGE                 (PrusaSlicer / OrcaSlicer)
      SET_PRINT_STATS_INFO CURRENT_LAYER=<n> TOTAL_LAYER=<t>
      ;LAYER_COUNT:<n>, ;Z:<height> (PrusaSlicer / OrcaSlicer)
    Each layer keeps a snapshot of the state at its start. probe_offset is the
    checkpoint's file_position; the state at the first line starting at or
    after it is returned as at_probe (used for files without layer markers).
    """
    file_size = os.path.getsize(path)
    layers: List[Dict[str, Any]] = []
    total_hint: Optional[int] = None
    state: Dict[str, Any] = {
        "x": 0.0, "y": 0.0, "z": 0.0, "e": 0.0,
        "abs_xyz": True, "abs_e": True, "f": None,
        "ext_target": None, "bed_target": None, "fan": None,
    }
    current: Optional[Dict[str, Any]] = None
    at_probe: Optional[Dict[str, Any]] = None
    probe_line_offset: Optional[int] = None
    probe_first_xy: Optional[Tuple[float, float]] = None
    last_motion_offset: Optional[int] = None
    last_extrude_offset: Optional[int] = None
    bbox = [None, None, None, None]  # min_x, max_x, min_y, max_y of extrusion
    offset = 0
    line_no = 0
    first_line = True

    def open_layer(marker: str, explicit: Optional[int], line: int) -> Dict[str, Any]:
        return {
            "index": len(layers), "marker": marker, "explicit": explicit,
            "stats_label": None, "label": None, "start": offset, "end": None,
            "line": line, "layer_z": None, "z_comment": None, "first_xy": None,
            "z_move_seen": False, "seen_command": False,
            "snapshot": _snapshot(state),
        }

    with open(path, "rb") as handle:
        for raw in handle:
            line_no += 1
            if at_probe is None and offset >= probe_offset:
                at_probe = _snapshot(state)
                probe_line_offset = offset
            stripped = raw.lstrip(b" \t\r\n")
            if not stripped or stripped.startswith(b";"):
                # Comment-only line: look at the first bytes only so big
                # thumbnail comments are never decoded or parsed.
                if stripped.startswith(b";"):
                    head = raw[:96].decode("latin-1", "ignore")
                    if _LAYER_CHANGE_RE.match(head):
                        current = open_layer("change", None, line_no)
                        layers.append(current)
                    else:
                        match = _LAYER_RE.match(head)
                        if match:
                            number = int(match.group(1))
                            if (current is not None and current["marker"] == "change"
                                    and current["explicit"] is None
                                    and not current["seen_command"]):
                                # ;LAYER_CHANGE immediately followed by ;LAYER:n
                                current["explicit"] = number
                                current["marker"] = "layer"
                            else:
                                current = open_layer("layer", number, line_no)
                                layers.append(current)
                        else:
                            match = _LAYER_COUNT_RE.match(head)
                            if match:
                                total_hint = int(match.group(1))
                            else:
                                match = _Z_COMMENT_RE.match(head)
                                if (match and current is not None
                                        and current["layer_z"] is None
                                        and current["z_comment"] is None
                                        and not current["z_move_seen"]):
                                    current["z_comment"] = float(match.group(1))
                offset += len(raw)
                continue

            if first_line and raw.startswith(b"\xef\xbb\xbf"):
                text = raw[3:].decode("latin-1")
            else:
                text = raw.decode("latin-1")
            first_line = False
            parsed = _parse_gcode_line(text)
            if parsed is None:
                offset += len(raw)
                continue
            kind, number, params = parsed
            if kind == "STATS":
                if "TOTAL_LAYER" in params:
                    total_hint = int(params["TOTAL_LAYER"])
                if "CURRENT_LAYER" in params and current is not None:
                    current["stats_label"] = int(params["CURRENT_LAYER"])
                offset += len(raw)
                continue
            if current is not None:
                current["seen_command"] = True

            if kind == "G":
                if number == 90:
                    state["abs_xyz"] = True
                    state["abs_e"] = True
                elif number == 91:
                    state["abs_xyz"] = False
                    state["abs_e"] = False
                elif number == 92:
                    axes = [axis for axis in ("X", "Y", "Z", "E") if axis in params]
                    if not axes:
                        state["x"] = state["y"] = state["z"] = state["e"] = 0.0
                        if current is not None and not current["z_move_seen"] and current["layer_z"] is None:
                            current["z_move_seen"] = True
                            current["layer_z"] = 0.0
                    else:
                        for axis in axes:
                            state[axis.lower()] = params[axis]
                        if "Z" in params and current is not None:
                            current["z_move_seen"] = True
                            if current["layer_z"] is None:
                                current["layer_z"] = params["Z"]
                elif number == 28:
                    # Homing: Klipper ends at the axis minimum; start block
                    # moves after G28 set the real coordinates again.
                    state["x"] = 0.0
                    state["y"] = 0.0
                    state["z"] = 0.0
                elif number in (0, 1, 2, 3):
                    moved = False
                    old_x, old_y = state["x"], state["y"]
                    if "X" in params:
                        state["x"] = params["X"] if state["abs_xyz"] else state["x"] + params["X"]
                        moved = True
                    if "Y" in params:
                        state["y"] = params["Y"] if state["abs_xyz"] else state["y"] + params["Y"]
                        moved = True
                    if "Z" in params:
                        new_z = params["Z"] if state["abs_xyz"] else state["z"] + params["Z"]
                        state["z"] = new_z
                        moved = True
                        if current is not None:
                            current["z_move_seen"] = True
                            if current["layer_z"] is None:
                                current["layer_z"] = new_z
                    extruding = False
                    if "E" in params:
                        old_e = state["e"]
                        state["e"] = params["E"] if state["abs_e"] else state["e"] + params["E"]
                        moved = True
                        if state["e"] > old_e + 1e-9:
                            extruding = True
                            last_extrude_offset = offset
                    if extruding:
                        pts = [(old_x, old_y), (state["x"], state["y"])]
                        if number in (2, 3) and ("I" in params or "J" in params):
                            cx = old_x + params.get("I", 0.0)
                            cy = old_y + params.get("J", 0.0)
                            rr = math.hypot(old_x - cx, old_y - cy)
                            pts.extend([(cx - rr, cy - rr), (cx + rr, cy + rr)])
                        for px, py in pts:
                            if bbox[0] is None or px < bbox[0]:
                                bbox[0] = px
                            if bbox[1] is None or px > bbox[1]:
                                bbox[1] = px
                            if bbox[2] is None or py < bbox[2]:
                                bbox[2] = py
                            if bbox[3] is None or py > bbox[3]:
                                bbox[3] = py
                    if "F" in params and params["F"] > 0:
                        state["f"] = params["F"]
                    if "X" in params or "Y" in params:
                        if current is not None and current["first_xy"] is None:
                            current["first_xy"] = (state["x"], state["y"])
                        if at_probe is not None and probe_first_xy is None:
                            probe_first_xy = (state["x"], state["y"])
                    if moved:
                        last_motion_offset = offset
            elif kind == "M":
                if number == 82:
                    state["abs_e"] = True
                elif number == 83:
                    state["abs_e"] = False
                elif number in (104, 109):
                    if "S" in params:
                        state["ext_target"] = params["S"]
                elif number in (140, 190):
                    if "S" in params:
                        state["bed_target"] = params["S"]
                elif number == 106:
                    speed = params.get("S")
                    state["fan"] = 1.0 if speed is None else _clamp(speed / 255.0, 0.0, 1.0)
                elif number == 107:
                    state["fan"] = 0.0
            offset += len(raw)

    file_end = offset
    if current is not None:
        current["end"] = file_end
    if at_probe is None and probe_offset >= file_end:
        at_probe = _snapshot(state)
        probe_line_offset = file_end

    for index, layer in enumerate(layers):
        if layer["stats_label"] is not None:
            layer["label"] = layer["stats_label"]
        elif layer["explicit"] is not None:
            layer["label"] = layer["explicit"]
        else:
            # ;LAYER_CHANGE without numbers: number them 1..N for display
            layer["label"] = index + 1
        if layer["layer_z"] is None:
            layer["layer_z"] = (layer["z_comment"] if layer["z_comment"] is not None
                                else layer["snapshot"]["z"])
        layer["end"] = layers[index + 1]["start"] if index + 1 < len(layers) else file_end

    labels = [layer["label"] for layer in layers]
    if total_hint is not None and total_hint > 0:
        total_layers = max(total_hint, max(labels) if labels else 0)
    elif labels:
        total_layers = max(labels) if min(labels) >= 1 else max(labels) + 1
    else:
        total_layers = 0

    return {
        "file_size": file_size,
        "lines": line_no,
        "layers": layers,
        "total_layers": total_layers,
        "at_probe": at_probe,
        "probe_offset": probe_offset,
        "probe_line_offset": probe_line_offset,
        "probe_first_xy": probe_first_xy,
        "last_motion_offset": last_motion_offset,
        "last_extrude_offset": last_extrude_offset,
        "printed_bounds": (
            {"min_x": bbox[0], "max_x": bbox[1],
             "min_y": bbox[2], "max_y": bbox[3]}
            if bbox[0] is not None else None),
    }


def index_gcode(path: str) -> Dict[str, Any]:
    """Light layer index used while a print runs (offsets and labels only).

    Only comment markers and SET_PRINT_STATS_INFO lines are inspected; all
    other lines are skipped without parsing so indexing a large file in the
    background costs a fraction of a full scan. Labels and totals match
    scan_gcode().
    """
    layers: List[Dict[str, Any]] = []
    total_hint: Optional[int] = None
    current: Optional[Dict[str, Any]] = None
    offset = 0
    first_line = True
    with open(path, "rb") as handle:
        for raw in handle:
            stripped = raw.lstrip(b" \t\r\n")
            if first_line:
                first_line = False
                if raw.startswith(b"\xef\xbb\xbf"):
                    stripped = raw[3:].lstrip(b" \t\r\n")
            if not stripped:
                offset += len(raw)
                continue
            if stripped.startswith(b";"):
                head = raw[:96].decode("latin-1", "ignore")
                if _LAYER_CHANGE_RE.match(head):
                    current = {"marker": "change", "explicit": None,
                               "stats_label": None, "start": offset, "seen_command": False}
                    layers.append(current)
                else:
                    match = _LAYER_RE.match(head)
                    if match:
                        number = int(match.group(1))
                        if (current is not None and current["marker"] == "change"
                                and current["explicit"] is None and not current["seen_command"]):
                            current["explicit"] = number
                            current["marker"] = "layer"
                        else:
                            current = {"marker": "layer", "explicit": number,
                                       "stats_label": None, "start": offset, "seen_command": False}
                            layers.append(current)
                    else:
                        match = _LAYER_COUNT_RE.match(head)
                        if match:
                            total_hint = int(match.group(1))
                offset += len(raw)
                continue
            lead = stripped[:24].upper()
            if lead.startswith(b"SET_PRINT_STATS_INFO"):
                parsed = _parse_gcode_line(raw[:256].decode("latin-1", "ignore"))
                if parsed is not None and parsed[0] == "STATS":
                    params = parsed[2]
                    if "TOTAL_LAYER" in params:
                        total_hint = int(params["TOTAL_LAYER"])
                    if "CURRENT_LAYER" in params and current is not None:
                        current["stats_label"] = int(params["CURRENT_LAYER"])
            elif current is not None and not current["seen_command"] and lead[:1] in (b"G", b"M", b"N"):
                current["seen_command"] = True
            offset += len(raw)
    labels: List[int] = []
    for index, layer in enumerate(layers):
        if layer["stats_label"] is not None:
            labels.append(layer["stats_label"])
        elif layer["explicit"] is not None:
            labels.append(layer["explicit"])
        else:
            labels.append(index + 1)
    if total_hint is not None and total_hint > 0:
        total_layers = max(total_hint, max(labels) if labels else 0)
    elif labels:
        total_layers = max(labels) if min(labels) >= 1 else max(labels) + 1
    else:
        total_layers = 0
    return {
        "starts": [layer["start"] for layer in layers],
        "labels": labels,
        "total_layers": total_layers,
        "file_size": offset,
    }


def lookup_index_layer(index: Dict[str, Any], position: int) -> Tuple[Optional[int], Optional[int]]:
    """Layer label of the layer containing byte position (None before layer 0)."""
    starts = index.get("starts") or []
    total = _as_int(index.get("total_layers"))
    if not starts or position < starts[0]:
        return None, total
    low, high, found = 0, len(starts) - 1, 0
    while low <= high:
        mid = (low + high) // 2
        if starts[mid] <= position:
            found = mid
            low = mid + 1
        else:
            high = mid - 1
    labels = index.get("labels") or []
    return (labels[found] if found < len(labels) else None), total


# ---------------------------------------------------------------------------
# Resume planning and generation
# ---------------------------------------------------------------------------

def choose_cut(scan: Dict[str, Any], checkpoint: Dict[str, Any]) -> Dict[str, Any]:
    """Pick the resume point.

    If the checkpoint's layer came from Klipper's print_stats (layer_source
    "stats"), it is the layer that was executing, so resume at the start of the
    next complete layer (the last layer is restarted if there is no next one).
    Otherwise the layer containing the checkpoint's file position is restarted
    from its beginning: file_position is read slightly ahead of execution, so
    this can only reprint part of a layer, never skip one. Files without any
    layer markers resume at the next line boundary at or after file_position.
    """
    layers = scan["layers"]
    file_size = scan["file_size"]
    position = int(_clamp(_finite(checkpoint.get("file_position"), 0.0) or 0.0, 0.0, float(file_size)))
    current_layer = checkpoint.get("current_layer")
    if isinstance(current_layer, bool) or not isinstance(current_layer, int):
        current_layer = None
    layer_source = checkpoint.get("layer_source")
    trusted_stats = current_layer is not None and layer_source in ("stats", None)

    if layers:
        cut_index: Optional[int] = None
        last_fallback = False
        containing: Optional[int] = None
        for i, layer in enumerate(layers):
            if layer["start"] <= position:
                containing = i
            else:
                break
        if trusted_stats:
            # The executing layer is Klipper's current_layer. file_position is
            # dispatched slightly ahead of execution, so pick the matching
            # layer closest to (not after) the layer containing the position.
            # This also keeps files with repeated layer numbers sane.
            limit = containing if containing is not None else -1
            match: Optional[int] = None
            first_match: Optional[int] = None
            for i, layer in enumerate(layers):
                if layer["label"] == current_layer:
                    if first_match is None:
                        first_match = i
                    if i <= limit:
                        match = i
            if match is None:
                match = first_match
            if match is not None:
                cut_index = match + 1
                if cut_index >= len(layers):
                    cut_index = len(layers) - 1
                    last_fallback = True
        if cut_index is None:
            cut_index = 0 if containing is None else containing
        layer = layers[cut_index]
        snapshot = layer["snapshot"]
        layer_z = layer["layer_z"]
        if layer_z is None:
            layer_z = (snapshot.get("z") or 0.0) + 0.2
        return {
            "strategy": "layer",
            "cut_offset": layer["start"],
            "cut_line": layer["line"],
            "cut_layer_index": cut_index,
            "cut_layer_label": layer["label"],
            "layer_count": len(layers),
            "total_layer": scan["total_layers"],
            "last_layer_fallback": last_fallback,
            "layer_z": float(layer_z),
            "snapshot": snapshot,
            "first_xy": layer["first_xy"],
            "layer_inserts": [(l["start"], l["label"]) for l in layers[cut_index:]],
        }

    # No layer markers at all: resume at the next line boundary.
    if position <= 0 or scan["at_probe"] is None:
        raise ResumeError("no layer markers in this G-code and the checkpoint has no saved position")
    cut_offset = scan["probe_line_offset"]
    if cut_offset is None or cut_offset >= file_size:
        raise ResumeError("the saved position is at the end of the file; nothing to resume")
    if scan["last_motion_offset"] is None or cut_offset > scan["last_motion_offset"]:
        raise ResumeError("no motion commands remain after the saved position; nothing to resume")
    snapshot = scan["at_probe"]
    layer_z = snapshot.get("z") or 0.0
    if layer_z <= 0:
        layer_z = 0.2
    return {
        "strategy": "offset",
        "cut_offset": cut_offset,
        "cut_line": None,
        "cut_layer_index": None,
        "cut_layer_label": None,
        "layer_count": 0,
        "total_layer": 0,
        "last_layer_fallback": False,
        "layer_z": float(layer_z),
        "snapshot": snapshot,
        "first_xy": scan["probe_first_xy"],
        "layer_inserts": [],
    }


def _valid_xy(position: Any) -> Optional[Tuple[float, float]]:
    if not isinstance(position, dict):
        return None
    x = _finite(position.get("x"))
    y = _finite(position.get("y"))
    if x is None or y is None:
        return None
    if not (-1.0 <= x <= 1000.0 and -1.0 <= y <= 1000.0):
        return None
    return x, y


def _rect_distance(a: Tuple[float, float, float, float],
                  b: Tuple[float, float, float, float]) -> float:
    """Euclidean gap between two axis-aligned rectangles (0 if overlapping)."""
    dx = max(b[0] - a[2], a[0] - b[2], 0.0)
    dy = max(b[1] - a[3], a[1] - b[3], 0.0)
    return math.hypot(dx, dy)


def _mesh_grid(profile: Optional[Dict[str, Any]]
               ) -> Optional[Tuple[List[Tuple[float, float, float]], Tuple[float, float, float, float]]]:
    if not isinstance(profile, dict):
        return None
    try:
        x_count = int(profile["x_count"])
        y_count = int(profile["y_count"])
        min_x = float(profile["min_x"])
        max_x = float(profile["max_x"])
        min_y = float(profile["min_y"])
        max_y = float(profile["max_y"])
        points = profile["points"]
        if (x_count < 2 or y_count < 2 or len(points) != y_count
                or any(len(row) != x_count for row in points)):
            return None
        nodes: List[Tuple[float, float, float]] = []
        for iy in range(y_count):
            y = min_y + (max_y - min_y) * iy / (y_count - 1)
            for ix in range(x_count):
                x = min_x + (max_x - min_x) * ix / (x_count - 1)
                nodes.append((round(x, 3), round(y, 3), float(points[iy][ix])))
        return nodes, (min_x, min_y, max_x, max_y)
    except (KeyError, TypeError, ValueError):
        return None


def mesh_height_at(x: float, y: float, profile: Optional[Dict[str, Any]]) -> float:
    """Bed mesh height at (x, y) from the print's saved mesh profile."""
    if not isinstance(profile, dict):
        return 0.0
    try:
        x_count = int(profile["x_count"])
        y_count = int(profile["y_count"])
        min_x = float(profile["min_x"])
        max_x = float(profile["max_x"])
        min_y = float(profile["min_y"])
        max_y = float(profile["max_y"])
        points = profile["points"]
        if (x_count < 2 or y_count < 2 or len(points) != y_count
                or any(len(row) != x_count for row in points)):
            return 0.0
        if max_x == min_x or max_y == min_y:
            return 0.0
        fx = (x - min_x) / (max_x - min_x) * (x_count - 1)
        fy = (y - min_y) / (max_y - min_y) * (y_count - 1)
        fx = _clamp(fx, 0.0, x_count - 1.0)
        fy = _clamp(fy, 0.0, y_count - 1.0)
        ix = min(int(math.floor(fx)), x_count - 2)
        iy = min(int(math.floor(fy)), y_count - 2)
        tx = fx - ix
        ty = fy - iy
        z00 = float(points[iy][ix])
        z10 = float(points[iy][ix + 1])
        z01 = float(points[iy + 1][ix])
        z11 = float(points[iy + 1][ix + 1])
        return (z00 * (1.0 - tx) * (1.0 - ty)
                + z10 * tx * (1.0 - ty)
                + z01 * (1.0 - tx) * ty
                + z11 * tx * ty)
    except (KeyError, TypeError, ValueError, IndexError):
        return 0.0


def choose_probe_xy(scan: Dict[str, Any], margin: float = 3.0,
                    area: Tuple[float, float, float, float] = DEFAULT_PROBE_AREA,
                    mesh_info: Optional[Dict[str, Any]] = None,
                    head_half_x: float = PROBE_HEAD_HALF_X_MM,
                    head_half_y: float = PROBE_HEAD_HALF_Y_MM
                    ) -> Optional[Tuple[float, float]]:
    """Pick a bed point whose print head is clear of printed plastic.

    Candidates are the bed-mesh grid nodes when the saved mesh profile is
    known (so the mesh height at the chosen point is exact), otherwise a 5 mm
    grid inside ``area``.  ``area`` comes from [bed_mesh] mesh_min/mesh_max.
    The print-head rectangle around the nozzle, plus ``margin`` mm, must stay
    clear of the file's extruded XY bounds (and its arcs), the start macro's
    purge line, and the bed-mesh region must be respected.  Returns None when
    no point qualifies; the caller refuses the resume in that case.
    """
    min_x, min_y, max_x, max_y = area
    if mesh_info:
        a = mesh_info.get("area")
        if isinstance(a, (list, tuple)) and len(a) == 4:
            min_x, min_y, max_x, max_y = (float(v) for v in a)
    margin = max(0.0, float(margin))
    profile = mesh_info.get("profile") if isinstance(mesh_info, dict) else None
    grid = _mesh_grid(profile)
    if grid is not None:
        candidates = [(x, y) for x, y, _z in grid[0]]
    else:
        candidates = []
        nx = int(round((max_x - min_x) / 5.0))
        ny = int(round((max_y - min_y) / 5.0))
        for iy in range(ny + 1):
            y = min_y + (max_y - min_y) * iy / ny if ny else min_y
            for ix in range(nx + 1):
                x = min_x + (max_x - min_x) * ix / nx if nx else min_x
                candidates.append((round(x, 3), round(y, 3)))
    obstacles: List[Tuple[float, float, float, float]] = [PURGE_LINE_RECT]
    bounds = scan.get("printed_bounds")
    if isinstance(bounds, dict):
        obstacles.append((float(bounds["min_x"]), float(bounds["min_y"]),
                          float(bounds["max_x"]), float(bounds["max_y"])))
    best: Optional[Tuple[float, float]] = None
    best_clear = -1.0
    for x, y in candidates:
        if not (min_x <= x <= max_x and min_y <= y <= max_y):
            continue
        head = (x - head_half_x, y - head_half_y,
                x + head_half_x, y + head_half_y)
        clear = min((_rect_distance(head, obs) for obs in obstacles),
                    default=1000.0)
        if clear > best_clear + 1e-9:
            best_clear = clear
            best = (round(x, 3), round(y, 3))
    if best is None or best_clear < max(margin, 1e-6):
        return None
    return best

def build_resume_preamble(plan: Dict[str, Any], checkpoint: Dict[str, Any],
                          options: Dict[str, float],
                          probe_xy: Optional[Tuple[float, float]] = None,
                          mesh_z: float = 0.0
                          ) -> Tuple[List[str], Dict[str, Any]]:
    """G-code preamble: heat, home, prime at a safe height, restore state.

    The original start block is not replayed (no START_PRINT macro call). The
    body's extrusion mode, XYZ mode, E coordinate and feedrate are restored so
    the copied lines continue where the original left off.
    """
    snapshot = plan["snapshot"]
    ck_ext = _finite((checkpoint.get("extruder") or {}).get("target"), 0.0) or 0.0
    ck_bed = _finite((checkpoint.get("heater_bed") or {}).get("target"), 0.0) or 0.0
    scan_ext = _finite(snapshot.get("ext_target"), 0.0) or 0.0
    scan_bed = _finite(snapshot.get("bed_target"), 0.0) or 0.0
    # Live targets from the checkpoint first; the last M104/M109/M140/M190
    # before the cut as a fallback (e.g. heaters off at the time of the loss).
    ext_target = _clamp(ck_ext if ck_ext > 0 else scan_ext, 0.0, 350.0)
    bed_target = _clamp(ck_bed if ck_bed > 0 else scan_bed, 0.0, 150.0)
    layer_z = _clamp(_finite(plan.get("layer_z"), 0.2) or 0.2, 0.1, 1000.0)
    mesh_macro = str(options.get("mesh_macro") or "").strip()
    if mesh_macro and not re.match(r"^[A-Z_]+$", mesh_macro):
        mesh_macro = ""
    # Park 3 mm above the layer being resumed (never above Z=249 unless the
    # layer itself is that high, so the move stays inside the K1's Z travel).
    z_park = min(max(layer_z + 3.0, 5.0), max(layer_z, 249.0))

    pos = checkpoint.get("position")
    saved_z = _finite(pos.get("z")) if isinstance(pos, dict) else None
    if saved_z is None:
        saved_z = layer_z
    saved_z = _clamp(saved_z, 0.1, 249.0)
    safe_lift = _clamp(_finite(options.get("safe_lift_mm"), 10.0) or 10.0, 0.0, 100.0)

    xy = _valid_xy(checkpoint.get("position"))
    if plan.get("strategy") == "layer" and plan.get("cut_layer_index") == 0:
        # Resuming at the very first layer: the saved toolhead position is
        # still in the start block; start from the layer's own first XY.
        xy = plan.get("first_xy") or xy
    else:
        xy = xy or plan.get("first_xy")

    prime = _finite(options.get("prime_mm"), 3.0) or 0.0
    retract = _finite(options.get("retract_mm"), 1.0) or 0.0
    travel_f = _finite(options.get("travel_feedrate"), 6000.0) or 6000.0
    z_f = _finite(options.get("z_feedrate"), 600.0) or 600.0
    purge_x = _finite(options.get("purge_x"), 10.0) or 0.0
    purge_y = _finite(options.get("purge_y"), 10.0) or 0.0

    lines: List[str] = [
        "; k1os-powerloss preamble: heat, safe XY home, prime above the print, restore state",
        "M117 Resuming print...",
    ]
    if bed_target > 0:
        lines.append(f"M140 S{_fmt_num(bed_target, 1)}")
    if ext_target > 0:
        # Heat only to 140 C or less while homing, as the stock start does, so
        # the nozzle does not ooze onto the print.
        lines.append(f"M104 S{_fmt_num(min(ext_target, 140.0), 1)}")
    # Do not home Z at the bed centre: the part may still be there.  Lift Z,
    # home X/Y only, then measure Z with the load-cell probe at a spot known
    # to be free (outside the G-code's printed bounds).  The saved Z is used
    # only for the lift and the safe travel height, not as the Z reference.
    home = f"POWERLOSS_RESUME_HOME Z={_fmt_num(saved_z, 3)} LIFT={_fmt_num(safe_lift, 1)}"
    if probe_xy is not None:
        home += (f" PROBE_X={_fmt_num(probe_xy[0], 3)}"
                 f" PROBE_Y={_fmt_num(probe_xy[1], 3)}"
                 f" MESH_Z={_fmt_num(mesh_z, 5)}")
    lines.append(home)
    if mesh_macro:
        # Load the saved "default" mesh if there is one (no probing here).
        lines.append(mesh_macro)
    lines.extend(["G90", "M83"])
    if bed_target > 0:
        lines.append(f"M190 S{_fmt_num(bed_target, 1)}")
    if ext_target > 0:
        lines.append(f"M109 S{_fmt_num(ext_target, 1)}")
    fan = _finite(checkpoint.get("fan"))
    if fan is not None and fan > 0.02:
        speed = int(round(_clamp(fan, 0.0, 1.0) * 255.0))
        if speed > 0:
            lines.append(f"M106 S{speed}")

    # Prime in the air at the lifted safe height above the print, then retract
    # and travel to the saved XY before lowering one layer.
    if plan["strategy"] == "layer" or xy:
        lines.append(f"G1 X{_fmt_num(purge_x, 3)} Y{_fmt_num(purge_y, 3)} F{_fmt_num(travel_f, 0)}")
        if prime > 0:
            lines.append(f"G1 E{_fmt_num(prime, 3)} F300")
            if retract > 0:
                lines.append(f"G1 E-{_fmt_num(retract, 3)} F1800")
    if xy:
        lines.append(f"G1 X{_fmt_num(xy[0], 3)} Y{_fmt_num(xy[1], 3)} F{_fmt_num(travel_f, 0)}")
    lines.append(f"G1 Z{_fmt_num(layer_z, 3)} F{_fmt_num(z_f, 0)}")

    # Restore the interpreter state the copied body expects.
    lines.append("G90" if snapshot.get("abs_xyz", True) else "G91")
    lines.append("M82" if snapshot.get("abs_e", True) else "M83")
    if snapshot.get("abs_e", True):
        e_value = _finite(snapshot.get("e"), 0.0) or 0.0
        lines.append(f"G92 E{_fmt_num(e_value, 5)}")
    else:
        lines.append("G92 E0")
    feed = _finite(snapshot.get("f"))
    if feed and feed > 0:
        lines.append(f"G1 F{_fmt_num(feed, 0)}")
    for key, command in (("speed_factor", "M220"), ("extrude_factor", "M221")):
        factor = _finite(checkpoint.get(key))
        if factor is not None and 0.1 <= factor <= 10.0 and abs(factor - 1.0) > 0.01:
            lines.append(f"{command} S{_fmt_num(factor * 100.0, 1)}")
    lines.append("; k1os-powerloss end of preamble, original G-code follows")

    info = {
        "extruder_target": ext_target,
        "bed_target": bed_target,
        "fan": fan if fan is not None else 0.0,
        "layer_z": layer_z,
        "saved_z": saved_z,
        "safe_lift": safe_lift,
        "home_macro": "POWERLOSS_RESUME_HOME",
        "probe_xy": [probe_xy[0], probe_xy[1]] if probe_xy else None,
        "probe_mesh_z": mesh_z,
        "xy": [xy[0], xy[1]] if xy else None,
        "mesh_macro": mesh_macro,
    }
    return lines, info


_PREAMBLE_CMD_RE = re.compile(r"^(?:[GMT]\d+|SET_PRINT_STATS_INFO|[A-Z_]+)(?:\s|$)")


def validate_preamble_lines(lines: List[str]) -> None:
    """Sanity check the generated preamble before it is written to disk."""
    for line in lines:
        if not line or line.startswith(";"):
            continue
        if not _PREAMBLE_CMD_RE.match(line):
            raise ResumeError(f"generated preamble contains an unexpected line: {line!r}")
        if any(ord(ch) < 32 or ord(ch) > 126 for ch in line):
            raise ResumeError(f"generated preamble contains non-ASCII characters: {line!r}")


def generate_resume_file(original_path: str, original_filename: str, resume_path: str,
                         checkpoint: Dict[str, Any],
                         options: Optional[Dict[str, float]] = None,
                         mesh_info: Optional[Dict[str, Any]] = None,
                         probe_available: bool = True) -> Dict[str, Any]:
    """Build the resume G-code file atomically and return its metadata.

    Blocking (file I/O and scanning); the Moonraker component runs it in a
    worker thread. Raises ResumeError without leaving a partial resume file.
    """
    opts: Dict[str, Any] = dict(DEFAULT_RESUME_OPTIONS)
    if options:
        for key in DEFAULT_RESUME_OPTIONS:
            value = _finite(options.get(key))
            if value is not None:
                opts[key] = value
    mesh_macro = DEFAULT_MESH_MACRO
    if options and "mesh_macro" in options:
        mesh_macro = options.get("mesh_macro")
    opts["mesh_macro"] = "" if mesh_macro is None else str(mesh_macro)
    if not os.path.isfile(original_path):
        raise ResumeError(f"original G-code file not found: {original_filename}")
    try:
        file_size = os.path.getsize(original_path)
    except OSError as exc:
        raise ResumeError(f"cannot read {original_filename}: {exc}")
    if file_size <= 0:
        raise ResumeError(f"original G-code file is empty: {original_filename}")

    if not probe_available:
        raise ResumeError(
            "resume needs a probe object to measure Z at a free spot; "
            "this printer has no probe configured")
    scan = scan_gcode(original_path, int(_finite(checkpoint.get("file_position"), 0.0) or 0.0))
    plan = choose_cut(scan, checkpoint)
    if len(plan["layer_inserts"]) > _LAYER_INSERT_LIMIT:
        raise ResumeError("too many layers to build a resume file")
    probe_margin = _clamp(_finite(opts.get("probe_margin_mm"), 3.0) or 3.0, 0.0, 100.0)
    area: Tuple[float, float, float, float] = DEFAULT_PROBE_AREA
    profile: Optional[Dict[str, Any]] = None
    if isinstance(mesh_info, dict):
        a = mesh_info.get("area")
        if isinstance(a, (list, tuple)) and len(a) == 4:
            vals = [_finite(v) for v in a]
            if all(v is not None for v in vals):
                area = (float(vals[0]), float(vals[1]), float(vals[2]), float(vals[3]))
        if isinstance(mesh_info.get("profile"), dict):
            profile = mesh_info["profile"]
    probe_xy = choose_probe_xy(scan, probe_margin, area, mesh_info)
    if probe_xy is None:
        raise ResumeError(
            "no free probe spot with the print head clear of the printed area "
            "and purge line inside the bed mesh; move the part or discard the "
            "print instead of resuming")
    mesh_z = mesh_height_at(probe_xy[0], probe_xy[1], profile)
    preamble, info = build_resume_preamble(plan, checkpoint, opts, probe_xy, mesh_z)
    validate_preamble_lines(preamble)
    total_layer = plan["total_layer"]
    now = time.time()
    layer_label = plan["cut_layer_label"]
    layer_text = f"{layer_label}/{total_layer or '?'}" if layer_label is not None else "n/a"
    header = [
        "; k1os-powerloss resume file (schema 1)",
        f"; original: {_comment_safe(original_filename)}",
        f"; original size: {file_size} bytes; resume from byte {plan['cut_offset']}"
        + (f" (line {plan['cut_line']})" if plan.get("cut_line") is not None else ""),
        f"; restart layer: {layer_text}; strategy: {plan['strategy']}"
        + ("; last layer restarted" if plan["last_layer_fallback"] else ""),
        f"; checkpoint: state={_comment_safe(checkpoint.get('state') or '?')} "
        f"progress={(_finite(checkpoint.get('progress'), 0.0) or 0.0) * 100.0:.1f}% "
        f"updated={_comment_safe(checkpoint.get('updated_iso') or '?')}",
        f"; generated: {_iso_time(now)} by k1os-powerloss",
        "",
    ]
    header_bytes = ("\n".join(header) + "\n").encode("utf-8")
    preamble_bytes = ("\n".join(preamble) + "\n").encode("utf-8")

    inserts: List[Tuple[int, bytes]] = []
    for layer_offset, label in plan["layer_inserts"]:
        # Repeat TOTAL_LAYER on every line: Klipper remembers it, but this also
        # works with a host that treats each SET_PRINT_STATS_INFO on its own,
        # and it keeps the total visible in the console.
        if total_layer > 0:
            line = f"SET_PRINT_STATS_INFO TOTAL_LAYER={int(total_layer)} CURRENT_LAYER={int(label)}\n"
        else:
            line = f"SET_PRINT_STATS_INFO CURRENT_LAYER={int(label)}\n"
        inserts.append((int(layer_offset), line.encode("ascii")))

    resume_dir = os.path.dirname(os.path.abspath(resume_path))
    os.makedirs(resume_dir, exist_ok=True)
    tmp = f"{resume_path}.tmp.{os.getpid()}"
    insert_index = 0
    wrote_body = False
    last_byte = b"\n"
    try:
        with open(tmp, "wb") as out:
            out.write(header_bytes)
            out.write(preamble_bytes)
            body_start_offset = out.tell()
            with open(original_path, "rb") as src:
                src.seek(plan["cut_offset"])
                offset = plan["cut_offset"]
                for line in src:
                    while insert_index < len(inserts) and inserts[insert_index][0] <= offset:
                        if inserts[insert_index][0] == offset:
                            out.write(inserts[insert_index][1])
                        insert_index += 1
                    out.write(line)
                    wrote_body = True
                    last_byte = line[-1:]
                    offset += len(line)
            if not wrote_body:
                raise ResumeError("nothing to copy after the resume point")
            if insert_index != len(inserts):
                raise ResumeError("internal error: layer statistics were not placed")
            if last_byte not in (b"\n", b"\r"):
                out.write(b"\n")
            out.flush()
            os.fsync(out.fileno())
            resume_size = out.tell()
        # Verify the generated file before it becomes visible to Klipper.
        if resume_size <= body_start_offset or os.path.getsize(tmp) != resume_size:
            raise ResumeError("generated resume file failed its size check")
        with open(tmp, "rb") as check:
            head = check.read(len(header_bytes) + len(preamble_bytes))
        if head != header_bytes + preamble_bytes:
            raise ResumeError("generated resume file failed its header check")
        os.replace(tmp, resume_path)
        fsync_directory(resume_dir)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

    meta: Dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "resume_filename": os.path.basename(resume_path),
        "original_filename": normalize_rel_filename(original_filename),
        "original_size": file_size,
        "cut_offset": plan["cut_offset"],
        "cut_line": plan["cut_line"],
        "body_start_offset": body_start_offset,
        "resume_size": resume_size,
        "strategy": plan["strategy"],
        "resume_layer": layer_label,
        "resume_layer_index": plan["cut_layer_index"],
        "total_layer": total_layer or None,
        "layer_count": plan["layer_count"],
        "last_layer_fallback": bool(plan["last_layer_fallback"]),
        "resume_count": (_as_int(checkpoint.get("resume_count")) or 0) + 1,
        "created_at": now,
        "created_iso": _iso_time(now),
        "checkpoint_updated_at": _finite(checkpoint.get("updated_at"), 0.0) or 0.0,
        "preamble": info,
    }
    return meta


# ---------------------------------------------------------------------------
# Moonraker component
# ---------------------------------------------------------------------------

class K1osPowerLoss:
    """Moonraker component: checkpointing, notifications, resume control."""

    def __init__(self, config: "ConfigHelper") -> None:
        self.server = config.get_server()
        self.enabled_cfg = bool(config.getboolean("enabled", False))
        self.enabled = self.enabled_cfg
        self.checkpoint_dir = str(config.get("checkpoint_dir", DEFAULT_CHECKPOINT_DIR) or DEFAULT_CHECKPOINT_DIR)
        self.gcodes_dir_cfg = str(config.get("gcodes_dir", "") or "")
        self.interval = max(2.0, _finite(self._cfg_float(config, "checkpoint_interval", 10.0), 10.0) or 10.0)
        self.auto_resume = bool(config.getboolean("auto_resume", False))
        self.auto_resume_delay = _clamp(
            _finite(self._cfg_float(config, "auto_resume_delay", 30.0), 30.0) or 30.0, 0.0, 3600.0)
        self.buzzer = bool(config.getboolean("buzzer", True))
        self.index_layers = bool(config.getboolean("index_layers", True))
        self.beep_cmd = str(config.get("beep_cmd", DEFAULT_BEEP_CMD) or "")
        self.resume_options = dict(DEFAULT_RESUME_OPTIONS)
        for key, option in (("prime_mm", "resume_prime_mm"), ("retract_mm", "resume_retract_mm"),
                            ("purge_x", "resume_purge_x"), ("purge_y", "resume_purge_y"),
                            ("safe_lift_mm", "resume_safe_lift_mm"),
                            ("probe_margin_mm", "resume_probe_margin_mm")):
            value = _finite(self._cfg_float(config, option, self.resume_options[key]))
            if value is not None:
                self.resume_options[key] = value
        mesh_macro = config.get("resume_mesh_macro", DEFAULT_MESH_MACRO)
        self.resume_options["mesh_macro"] = "" if mesh_macro is None else str(mesh_macro)
        self.resume_confirm_timeout = max(
            0.0, _finite(self._cfg_float(config, "resume_confirm_timeout", 4.0), 4.0) or 0.0)

        self.store = CheckpointStore(self.checkpoint_dir)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock = asyncio.Lock()
        self._resume_lock = asyncio.Lock()
        self._task: Optional[asyncio.Task] = None
        self._tasks: set = set()
        self._save_futures: set = set()
        self._status: Dict[str, Dict[str, Any]] = {}
        self._klippy_ready = False
        self._job_state: Optional[str] = None
        self._active: Optional[Dict[str, Any]] = None
        self._checkpoint: Optional[Dict[str, Any]] = None
        self._resume_meta: Optional[Dict[str, Any]] = None
        self._load_error: Optional[str] = None
        self._last_error: Optional[str] = None
        self._last_notified_sig: Optional[Tuple[Any, ...]] = None
        self._resume_busy = False
        self._throttle_log: Dict[str, float] = {}

        self.server.register_remote_method("k1os_powerloss_status", self.remote_status)
        self.server.register_remote_method("k1os_powerloss_resume", self.remote_resume)
        self.server.register_remote_method("k1os_powerloss_discard", self.remote_discard)
        self.server.register_remote_method("k1os_powerloss_enable", self.remote_enable)
        self.server.register_remote_method("k1os_powerloss_disable", self.remote_disable)
        self.server.register_remote_method("k1os_powerloss_checkpoint", self.remote_checkpoint)
        self.server.register_endpoint("/server/k1os/powerloss", ["GET"], self._handle_status)
        self.server.register_endpoint("/server/k1os/powerloss/resume", ["POST"], self._handle_resume)
        self.server.register_endpoint("/server/k1os/powerloss/discard", ["POST"], self._handle_discard)
        self.server.register_endpoint("/server/k1os/powerloss/enable", ["POST"], self._handle_enable)
        self.server.register_endpoint("/server/k1os/powerloss/disable", ["POST"], self._handle_disable)
        self.server.register_endpoint("/server/k1os/powerloss/checkpoint", ["POST"], self._handle_checkpoint)
        self.server.register_event_handler("server:klippy_ready", self._on_klippy_ready)
        self.server.register_event_handler("server:klippy_disconnect", self._on_klippy_disconnect)

    @staticmethod
    def _cfg_float(config: Any, option: str, default: float) -> float:
        try:
            return float(config.getfloat(option, default))
        except Exception:
            return float(default)

    # -- lifecycle ---------------------------------------------------------

    async def component_init(self) -> None:
        self._loop = asyncio.get_running_loop()
        try:
            await asyncio.to_thread(self.store.ensure_dir)
        except Exception as exc:
            self._load_error = f"cannot create checkpoint directory {self.checkpoint_dir}: {exc}"
            logging.warning(f"{LOG_PREFIX}: {self._load_error}")
        cp, err = await asyncio.to_thread(self.store.load)
        if err:
            self._load_error = err
            logging.warning(f"{LOG_PREFIX}: {err}")
        self._checkpoint = cp
        if cp and not cp.get("complete"):
            logging.warning(f"{LOG_PREFIX}: incomplete print checkpoint found on disk: "
                            f"{cp.get('filename')} at byte {cp.get('file_position')}; "
                            "waiting for Klipper to announce it")
        try:
            self._resume_meta = await asyncio.to_thread(self.store.load_resume_meta)
        except Exception:
            self._resume_meta = None
        self._task = self._loop.create_task(self._checkpoint_loop())

    async def on_exit(self) -> None:
        try:
            if self._active is not None and self._active.get("track") and self.enabled:
                await self._checkpoint_now("shutdown")
        except Exception as exc:
            logging.debug(f"{LOG_PREFIX}: final checkpoint on exit failed: {exc}")

    async def close(self) -> None:
        tasks = list(self._tasks)
        if self._task is not None:
            tasks.append(self._task)
            self._task = None
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        # A cancelled task does not stop a worker-thread checkpoint write.
        # Wait for any save already running so callers can delete/move files.
        pending = list(self._save_futures)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._save_futures.clear()

    async def _save_record(self, record: Dict[str, Any]) -> None:
        loop = self._loop or asyncio.get_running_loop()
        fut = loop.run_in_executor(None, self.store.save, record)
        self._save_futures.add(fut)

        def _done(_finished: Any) -> None:
            self._save_futures.discard(fut)

        fut.add_done_callback(_done)
        # Shield the worker future: cancelling the caller must not cancel or
        # hide a save that is still writing to eMMC; close() waits for it.
        await asyncio.shield(fut)

    def _spawn(self, coro: Any) -> Optional[asyncio.Task]:
        try:
            loop = self._loop or asyncio.get_running_loop()
        except RuntimeError:
            close = getattr(coro, "close", None)
            if close:
                close()
            return None
        task = loop.create_task(coro)
        self._tasks.add(task)

        def _done(finished: asyncio.Task) -> None:
            self._tasks.discard(finished)
            if finished.cancelled():
                return
            exc = finished.exception()
            if exc is not None:
                logging.warning(f"{LOG_PREFIX}: background task failed: {exc}")

        task.add_done_callback(_done)
        return task

    def _log_throttled(self, key: str, level: str, message: str, interval: float = 300.0) -> None:
        now = time.monotonic()
        last = self._throttle_log.get(key)
        if last is not None and now - last < interval:
            return
        self._throttle_log[key] = now
        getattr(logging, level, logging.info)(message)

    def _gcodes_dir(self) -> str:
        if self.gcodes_dir_cfg:
            return self.gcodes_dir_cfg
        try:
            file_manager = self.server.lookup_component("file_manager")
            directory = file_manager.get_directory("gcodes")
            if directory:
                return directory
        except Exception:
            pass
        return DEFAULT_GCODES_DIR

    # -- Klipper connection / subscriptions --------------------------------

    async def _on_klippy_disconnect(self) -> None:
        self._klippy_ready = False
        self._status = {}
        self._job_state = None
        self._active = None

    async def _on_klippy_ready(self) -> None:
        self._klippy_ready = False
        self._status = {}
        self._job_state = None
        self._last_error = None
        try:
            kapis = self.server.lookup_component("klippy_apis")
        except Exception as exc:
            logging.warning(f"{LOG_PREFIX}: klippy_apis unavailable: {exc}")
            return
        try:
            objects = await kapis.get_object_list()
        except Exception:
            objects = None
        wanted: Dict[str, Optional[List[str]]] = {}
        for obj, fields in SUBSCRIPTIONS.items():
            if objects is None or obj in objects:
                wanted[obj] = fields
        if "print_stats" not in wanted:
            wanted["print_stats"] = None
        if "virtual_sdcard" not in wanted:
            wanted["virtual_sdcard"] = None
        try:
            initial = await kapis.subscribe_objects(wanted, self._on_status)
        except Exception as exc:
            try:
                initial = await kapis.subscribe_objects(
                    {"print_stats": None, "virtual_sdcard": None}, self._on_status)
            except Exception as exc2:
                self._log_throttled("subscribe_fail", "warning",
                                    f"{LOG_PREFIX}: cannot subscribe to Klipper: {exc2} (first error: {exc})")
                return
        self._klippy_ready = True
        if isinstance(initial, dict) and initial:
            self._apply_status(initial)
        await self._check_pending_on_ready()

    def _on_status(self, status: Any, eventtime: float = 0.0) -> None:
        self._apply_status(status)

    def _apply_status(self, status: Any) -> None:
        if not isinstance(status, dict):
            return
        for obj, values in status.items():
            if isinstance(values, dict):
                self._status.setdefault(obj, {}).update(values)
        try:
            self._handle_state_change()
        except Exception:
            logging.exception(f"{LOG_PREFIX}: error processing status update")

    # -- job state machine -------------------------------------------------

    def _handle_state_change(self) -> None:
        ps = self._status.get("print_stats") or {}
        state = ps.get("state")
        filename = ps.get("filename") or ""
        prev = self._job_state
        self._job_state = state

        if state in ("printing", "paused"):
            if not filename:
                return
            active = self._active
            if active is None or active.get("active_filename") != filename:
                self._begin_job(filename, state)
            elif prev != state:
                if self.enabled:
                    self._spawn(self._checkpoint_now(f"state:{state}"))
        elif state in ("complete", "cancelled"):
            active = self._active
            self._active = None
            cp = self._checkpoint
            cp_incomplete = isinstance(cp, dict) and not cp.get("complete")
            cp_match = bool(cp_incomplete and filename
                            and filename in (cp.get("active_filename"), cp.get("filename")))
            if active is not None:
                self._spawn(self._finish_job(active, state))
            elif (prev in ("printing", "paused") and cp_incomplete) or cp_match:
                # Also catch a print that finished while Moonraker was not
                # connected: the checkpoint names the finished file.
                self._spawn(self._finish_job(None, state))
        elif state == "error":
            if self._active is not None:
                logging.warning(f"{LOG_PREFIX}: print entered error state; keeping checkpoint for resume")
                self._active = None
        elif state in ("standby", None):
            if prev in ("printing", "paused"):
                # No completion event (unusual); keep the last checkpoint.
                self._active = None

    def _begin_job(self, active_filename: str, state: str) -> None:
        now = time.time()
        source = "original"
        original = active_filename
        meta: Optional[Dict[str, Any]] = None
        if is_resume_filename(active_filename):
            meta = self._resume_meta
            if not meta or meta.get("resume_filename") != active_filename:
                self._log_throttled("resume_meta_missing", "warning",
                                    f"{LOG_PREFIX}: {active_filename} has no resume metadata; not checkpointing it")
                self._active = {
                    "active_filename": active_filename, "filename": active_filename,
                    "source": "resume", "resume_meta": None, "index": None,
                    "started_at": now, "last_sig": None, "track": False, "index_task": None,
                }
                return
            source = "resume"
            original = meta["original_filename"]
        else:
            try:
                original = normalize_rel_filename(active_filename)
            except PowerLossError as exc:
                self._log_throttled("bad_filename", "warning",
                                    f"{LOG_PREFIX}: not checkpointing {active_filename!r}: {exc}")
                self._active = {
                    "active_filename": active_filename, "filename": active_filename,
                    "source": source, "resume_meta": None, "index": None,
                    "started_at": now, "last_sig": None, "track": False, "index_task": None,
                }
                return
        active = {
            "active_filename": active_filename, "filename": original, "source": source,
            "resume_meta": meta, "index": None, "started_at": now, "last_sig": None,
            "track": True, "index_task": None,
        }
        self._active = active
        logging.info(f"{LOG_PREFIX}: tracking print {active_filename!r}"
                     + (f" (resume of {original!r})" if source == "resume" else ""))
        if source == "original" and self.index_layers:
            path = None
            try:
                path = resolve_under(self._gcodes_dir(), original)
            except PowerLossError:
                path = None
            if path and os.path.isfile(path):
                active["index_task"] = self._spawn(self._index_job(active, path))
        if self.enabled:
            self._spawn(self._checkpoint_now("start"))

    async def _index_job(self, active: Dict[str, Any], path: str) -> None:
        try:
            index = await asyncio.to_thread(index_gcode, path)
        except Exception as exc:
            self._log_throttled("index_fail", "debug", f"{LOG_PREFIX}: cannot index {path}: {exc}")
            return
        if self._active is active:
            active["index"] = index

    async def _finish_job(self, active: Optional[Dict[str, Any]], result: str) -> None:
        async with self._lock:
            if active is not None and self._active is not None and self._active is not active:
                return
            if active is None and self._active is not None:
                return
            cp = self._checkpoint
            if active is not None:
                filename = active.get("filename")
                source = active.get("source", "original")
            elif isinstance(cp, dict):
                filename = cp.get("filename")
                source = cp.get("source", "original")
            else:
                return
            if not filename:
                return
            resume_count = _as_int(cp.get("resume_count")) if isinstance(cp, dict) else 0
            now = time.time()
            record = {
                "schema": SCHEMA_VERSION,
                "complete": True,
                "completion": result,
                "filename": filename,
                "active_filename": (active or {}).get("active_filename", filename),
                "source": source,
                "state": result,
                "updated_at": now,
                "updated_iso": _iso_time(now),
                "resume_count": resume_count or 0,
                "progress": 1.0 if result == "complete" else 0.0,
            }
            try:
                await self._save_record(record)
                self._checkpoint = record
                self._load_error = None
            except Exception as exc:
                self._last_error = f"cannot save completion: {exc}"
                self._log_throttled("save_complete", "warning", f"{LOG_PREFIX}: {self._last_error}")
            logging.info(f"{LOG_PREFIX}: print {filename!r} ended: {result}; checkpoint marked done")
            await self._cleanup_resume_files_async()

    async def _cleanup_resume_files_async(self) -> None:
        meta = self._resume_meta
        self._resume_meta = None
        try:
            gcodes_dir = self._gcodes_dir()
        except Exception:
            gcodes_dir = DEFAULT_GCODES_DIR
        try:
            await asyncio.to_thread(self._cleanup_meta_files, meta, gcodes_dir)
        except Exception as exc:
            logging.debug(f"{LOG_PREFIX}: resume file cleanup failed: {exc}")

    def _cleanup_meta_files(self, meta: Optional[Dict[str, Any]], gcodes_dir: str) -> None:
        if meta:
            try:
                name = meta.get("resume_filename")
                if is_resume_filename(name):
                    path = resolve_under(gcodes_dir, name)
                    if os.path.isfile(path):
                        os.unlink(path)
                        fsync_directory(os.path.dirname(path))
            except Exception as exc:
                logging.debug(f"{LOG_PREFIX}: cannot remove resume file: {exc}")
        try:
            self.store.clear_resume_meta()
        except Exception:
            pass

    # -- checkpoint loop and persistence -----------------------------------

    async def _checkpoint_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self.interval)
            except asyncio.CancelledError:
                raise
            try:
                await self._checkpoint_tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.exception(f"{LOG_PREFIX}: checkpoint tick failed")

    async def _checkpoint_tick(self) -> bool:
        if not self.enabled or not self._klippy_ready or self._active is None:
            return False
        async with self._lock:
            return await self._checkpoint_tick_locked("periodic")

    async def _checkpoint_now(self, reason: str) -> bool:
        async with self._lock:
            return await self._checkpoint_tick_locked(reason)

    async def _checkpoint_tick_locked(self, reason: str) -> bool:
        if not self.enabled:
            return False
        active = self._active
        if active is None or not active.get("track"):
            return False
        record = self._build_checkpoint_record(active)
        if record is None:
            return False
        signature = (
            record["state"], record["filename"], record["active_filename"],
            record["file_position"], record["current_layer"], record["total_layer"],
            record["layer_source"], record["extruder"]["target"],
            record["heater_bed"]["target"], record["fan"],
            record["speed_factor"], record["extrude_factor"],
        )
        if reason == "periodic" and signature == active.get("last_sig"):
            return False
        try:
            await self._save_record(record)
        except Exception as exc:
            self._last_error = f"cannot write checkpoint: {exc}"
            self._log_throttled("save_fail", "warning", f"{LOG_PREFIX}: {self._last_error}")
            return False
        active["last_sig"] = signature
        self._checkpoint = record
        self._load_error = None
        self._last_error = None
        logging.debug(f"{LOG_PREFIX}: checkpoint saved ({reason}): {record['filename']} "
                      f"pos={record['file_position']} layer={record['current_layer']}")
        return True

    def _build_checkpoint_record(self, active: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        status = self._status
        ps = status.get("print_stats") or {}
        vs = status.get("virtual_sdcard") or {}
        state = ps.get("state")
        if state not in ("printing", "paused"):
            return None
        ps_filename = ps.get("filename") or ""
        if ps_filename and ps_filename != active["active_filename"]:
            return None
        raw_position = max(0, int(_finite(vs.get("file_position"), 0.0) or 0.0))
        gcodes_dir = self._gcodes_dir()
        source = active["source"]
        resume_context = None
        resume_count = 0
        if source == "resume":
            meta = active.get("resume_meta") or self._resume_meta
            if not meta or meta.get("resume_filename") != active["active_filename"]:
                return None
            cut = int(meta["cut_offset"])
            body = int(meta["body_start_offset"])
            file_size = int(meta.get("original_size") or 0)
            file_position = cut + max(0, raw_position - body) if raw_position > body else cut
            if file_size > 0:
                file_position = min(file_position, file_size)
            resume_context = {
                "resume_filename": meta["resume_filename"],
                "cut_offset": cut,
                "body_start_offset": body,
            }
            resume_count = _as_int(meta.get("resume_count")) or 0
        else:
            file_position = raw_position
            try:
                file_size = os.path.getsize(resolve_under(gcodes_dir, active["filename"]))
            except (OSError, PowerLossError):
                file_size = int(_finite(vs.get("file_size"), 0.0) or 0.0)
            if isinstance(self._checkpoint, dict):
                resume_count = _as_int(self._checkpoint.get("resume_count")) or 0

        info = ps.get("info")
        if not isinstance(info, dict):
            info = {}
        stats_layer = _as_int(info.get("current_layer"))
        stats_total = _as_int(info.get("total_layer"))
        current_layer: Optional[int] = None
        total_layer: Optional[int] = None
        layer_source: Optional[str] = None
        if stats_layer is not None:
            current_layer = stats_layer
            total_layer = stats_total
            layer_source = "stats"
        elif source == "resume":
            meta = active.get("resume_meta") or self._resume_meta or {}
            current_layer = _as_int(meta.get("resume_layer"))
            total_layer = _as_int(meta.get("total_layer"))
            layer_source = "file"
        else:
            index = active.get("index")
            if index:
                current_layer, total_layer = lookup_index_layer(index, file_position)
                layer_source = "file"

        gcode_move = status.get("gcode_move") or {}
        toolhead = status.get("toolhead") or {}
        raw_pos = gcode_move.get("gcode_position")
        if not (isinstance(raw_pos, (list, tuple)) and len(raw_pos) >= 3):
            raw_pos = toolhead.get("position")
        position = None
        if isinstance(raw_pos, (list, tuple)) and len(raw_pos) >= 3:
            coords = [_finite(raw_pos[i]) for i in range(3)]
            if all(value is not None for value in coords):
                position = {"x": coords[0], "y": coords[1], "z": coords[2]}

        extruder = status.get("extruder") or {}
        heater_bed = status.get("heater_bed") or {}
        fan = status.get("fan") or {}
        ext_target = _finite(extruder.get("target"), 0.0) or 0.0
        if state == "paused":
            # PAUSE lowers the nozzle to 140 C but remembers the print's
            # temperature; that remembered value is the target to resume at.
            for macro in ("gcode_macro PAUSE", "gcode_macro PRINTER_PARAM"):
                pause_obj = status.get(macro) or {}
                pause_hot = _finite(pause_obj.get("hotend_temp"))
                if pause_hot is not None:
                    ext_target = pause_hot
                    break
        fan_value = _finite(fan.get("value"))
        if fan_value is None:
            fan_value = _finite(fan.get("speed"), 0.0)
        progress = _finite(vs.get("progress"), 0.0) or 0.0
        if source == "resume" and file_size > 0:
            progress = file_position / file_size
        now = time.time()
        record: Dict[str, Any] = {
            "schema": SCHEMA_VERSION,
            "complete": False,
            "completion": "",
            "filename": active["filename"],
            "active_filename": active["active_filename"],
            "source": source,
            "state": state,
            "updated_at": now,
            "updated_iso": _iso_time(now),
            "file_position": file_position,
            "file_size": file_size,
            "progress": round(_clamp(progress, 0.0, 1.0), 5),
            "current_layer": current_layer,
            "total_layer": total_layer,
            "layer_source": layer_source,
            "position": position,
            "homed_axes": str(toolhead.get("homed_axes") or ""),
            "extruder": {
                "temperature": _finite(extruder.get("temperature"), 0.0) or 0.0,
                "target": ext_target,
            },
            "heater_bed": {
                "temperature": _finite(heater_bed.get("temperature"), 0.0) or 0.0,
                "target": _finite(heater_bed.get("target"), 0.0) or 0.0,
            },
            "fan": _clamp(_finite(fan_value, 0.0) or 0.0, 0.0, 1.0),
            "speed_factor": _finite(gcode_move.get("speed_factor"), 1.0) or 1.0,
            "extrude_factor": _finite(gcode_move.get("extrude_factor"), 1.0) or 1.0,
            "resume_count": resume_count,
        }
        if resume_context:
            record["resume_context"] = resume_context
        return record

    # -- notifications -----------------------------------------------------

    async def _console(self, message: str) -> None:
        text = _gcode_str(message)
        try:
            kapis = self.server.lookup_component("klippy_apis")
            await kapis.run_gcode(f'RESPOND TYPE=echo MSG="{text}"', None)
        except Exception:
            logging.info(f"{LOG_PREFIX}: {text}")

    async def _beep(self, pattern: str = "attention") -> None:
        if not self.buzzer or not self.beep_cmd:
            return
        try:
            if not os.path.exists(self.beep_cmd):
                return
            proc = await asyncio.create_subprocess_exec(
                self.beep_cmd, pattern,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            try:
                await asyncio.wait_for(proc.wait(), 10.0)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
        except Exception as exc:
            logging.debug(f"{LOG_PREFIX}: beep failed: {exc}")

    @staticmethod
    def _layer_text(cp: Dict[str, Any]) -> str:
        current = cp.get("current_layer")
        total = cp.get("total_layer")
        if current is not None and total:
            return f"layer {current}/{total}"
        if current is not None:
            return f"layer {current}"
        return "layer unknown"

    @staticmethod
    def _pct_text(cp: Dict[str, Any]) -> str:
        progress = _finite(cp.get("progress"), 0.0) or 0.0
        return f"{progress * 100.0:.0f}%"

    def _pending_message(self, cp: Dict[str, Any]) -> str:
        filename = cp.get("filename") or "?"
        detail = f"{self._layer_text(cp)}, {self._pct_text(cp)}"
        age = _age_text(cp.get("age_seconds"))
        message = f"Datel OS: interrupted print found: {filename} ({detail})"
        if age:
            message += f", saved {age}"
        if not self._original_exists(cp):
            return message + ". Original G-code file is missing; POWERLOSS_DISCARD to clear"
        return message + ". POWERLOSS_RESUME to continue, POWERLOSS_DISCARD to drop"

    def _original_exists(self, cp: Dict[str, Any]) -> bool:
        try:
            return os.path.isfile(resolve_under(self._gcodes_dir(), cp.get("filename")))
        except PowerLossError:
            return False

    async def _check_pending_on_ready(self) -> None:
        ps = self._status.get("print_stats") or {}
        if ps.get("state") in ("printing", "paused"):
            return  # a job is already running; tracking handles it
        cp = self._checkpoint
        if cp is None:
            cp, err = await asyncio.to_thread(self.store.load)
            if err:
                self._load_error = err
                logging.warning(f"{LOG_PREFIX}: {err}")
                return
            self._checkpoint = cp
        if not cp or cp.get("complete"):
            return
        signature = (cp.get("filename"), cp.get("updated_at"), cp.get("file_position"),
                     cp.get("current_layer"), cp.get("complete"))
        if signature == self._last_notified_sig:
            return
        self._last_notified_sig = signature
        now = time.time()
        summary = dict(cp)
        summary["age_seconds"] = max(0.0, now - (cp.get("updated_at") or now))
        message = self._pending_message(summary)
        logging.warning(f"{LOG_PREFIX}: {message}")
        await self._console(message)
        if self.buzzer:
            self._spawn(self._beep("attention"))
        if self.auto_resume and self.enabled:
            self._spawn(self._auto_resume_worker(cp.get("filename"), cp.get("updated_at")))

    async def _auto_resume_worker(self, filename: Any, updated_at: Any) -> None:
        try:
            await asyncio.sleep(self.auto_resume_delay)
            cp, err = await asyncio.to_thread(self.store.load)
            if err or not cp or cp.get("complete"):
                return
            if cp.get("filename") != filename or cp.get("updated_at") != updated_at:
                return
            if not self.enabled:
                return
            await self._console("Datel OS: auto-resume is starting")
            result = await self.resume()
            await self._console(f"Datel OS: auto-resume: {result['message']}")
        except Exception as exc:
            logging.warning(f"{LOG_PREFIX}: auto-resume failed: {exc}")
            await self._console(f"Datel OS: auto-resume failed: {exc}")

    # -- status / control --------------------------------------------------

    async def status(self) -> Dict[str, Any]:
        cp = self._checkpoint
        load_error = self._load_error
        try:
            disk_cp, disk_err = await asyncio.to_thread(self.store.load)
            if disk_err:
                load_error = disk_err
                self._load_error = disk_err
                cp = None
            elif disk_cp is not None:
                cp = disk_cp
                load_error = None
                self._load_error = None
                self._checkpoint = disk_cp
            else:
                cp = None
                if self._active is None:
                    self._checkpoint = None
        except Exception as exc:
            load_error = str(exc)
        ps = self._status.get("print_stats") or {}
        printer_state = ps.get("state")
        now = time.time()
        summary = None
        if cp:
            updated = _finite(cp.get("updated_at"), 0.0) or 0.0
            summary = {
                "available": True,
                "complete": bool(cp.get("complete")),
                "completion": cp.get("completion") or "",
                "filename": cp.get("filename"),
                "active_filename": cp.get("active_filename"),
                "source": cp.get("source"),
                "state": cp.get("state"),
                "updated_at": updated,
                "updated_iso": cp.get("updated_iso") or _iso_time(updated),
                "age_seconds": round(max(0.0, now - updated), 1) if updated else None,
                "progress": cp.get("progress"),
                "file_position": cp.get("file_position"),
                "file_size": cp.get("file_size"),
                "current_layer": cp.get("current_layer"),
                "total_layer": cp.get("total_layer"),
                "position": cp.get("position"),
                "extruder": cp.get("extruder"),
                "heater_bed": cp.get("heater_bed"),
                "fan": cp.get("fan"),
                "resume_count": cp.get("resume_count") or 0,
            }
            if not cp.get("complete") and summary["filename"]:
                summary["original_exists"] = self._original_exists(cp)
        incomplete = bool(cp and not cp.get("complete"))
        resume_file = None
        if isinstance(self._resume_meta, dict):
            resume_file = self._resume_meta.get("resume_filename")
        return {
            "enabled": self.enabled,
            "configured_enabled": self.enabled_cfg,
            "auto_resume": self.auto_resume,
            "checkpoint_interval": self.interval,
            "klippy_ready": self._klippy_ready,
            "printer_state": printer_state,
            "printer_filename": ps.get("filename"),
            "printing": printer_state in ("printing", "paused"),
            "checkpoint_dir": self.checkpoint_dir,
            "gcodes_dir": self._gcodes_dir(),
            "checkpoint": summary,
            "checkpoint_incomplete": incomplete,
            "resume_file": resume_file,
            "resume_busy": self._resume_busy,
            "last_error": self._last_error or load_error,
        }

    def describe_status(self, st: Dict[str, Any]) -> str:
        enabled_text = "on" if st.get("enabled") else "off"
        cp = st.get("checkpoint")
        if not cp:
            message = f"Datel OS: power-loss recovery {enabled_text}; no saved print"
            if st.get("last_error"):
                message += f" (checkpoint unreadable: {st['last_error']})"
            return message
        if cp.get("complete"):
            what = cp.get("completion") or "done"
            return (f"Datel OS: power-loss recovery {enabled_text}; last print "
                    f"{cp.get('filename')} is {what}, nothing to resume")
        age = _age_text(cp.get("age_seconds"))
        detail = f"{self._layer_text(cp)}, {self._pct_text(cp)}"
        if age:
            detail += f", saved {age}"
        if st.get("printer_state") in ("printing", "paused"):
            return (f"Datel OS: power-loss recovery {enabled_text}; print in progress: "
                    f"{cp.get('filename')} ({detail}), checkpointing {enabled_text}")
        if cp.get("original_exists") is False:
            return (f"Datel OS: power-loss recovery {enabled_text}; interrupted print "
                    f"{cp.get('filename')} ({detail}); original G-code file is missing, "
                    "POWERLOSS_DISCARD to clear")
        return (f"Datel OS: power-loss recovery {enabled_text}; interrupted print "
                f"{cp.get('filename')} ({detail}). POWERLOSS_RESUME to continue, "
                "POWERLOSS_DISCARD to drop")

    async def set_enabled(self, value: bool) -> Dict[str, Any]:
        self.enabled = bool(value)
        logging.info(f"{LOG_PREFIX}: checkpointing {'enabled' if self.enabled else 'disabled'} at runtime")
        return {"enabled": self.enabled}

    async def checkpoint_now(self) -> Dict[str, Any]:
        if not self.enabled:
            raise PowerLossError("power-loss checkpointing is disabled")
        if self._active is None or not self._active.get("track"):
            raise PowerLossError("no print is being tracked")
        if not await self._checkpoint_now("manual"):
            raise PowerLossError("checkpoint could not be written (printer not printing or disk error)")
        cp = self._checkpoint or {}
        return {
            "saved": True,
            "filename": cp.get("filename"),
            "file_position": cp.get("file_position"),
            "current_layer": cp.get("current_layer"),
        }

    async def discard(self) -> Dict[str, Any]:
        if self._resume_lock.locked():
            raise PowerLossError("a resume is already in progress")
        async with self._resume_lock:
            ps = self._status.get("print_stats") or {}
            if self._active is not None and ps.get("state") in ("printing", "paused"):
                raise PowerLossError("a print is active; cancel or finish it before discarding the checkpoint")
            cp, _err = await asyncio.to_thread(self.store.load)
            filename = cp.get("filename") if cp else None
            await asyncio.to_thread(self._discard_files)
            self._checkpoint = None
            self._load_error = None
            self._last_error = None
            self._last_notified_sig = None
            logging.info(f"{LOG_PREFIX}: checkpoint discarded ({filename or 'none'})")
            return {"discarded": True, "filename": filename}

    def _discard_files(self) -> None:
        meta = self._resume_meta
        try:
            gcodes_dir = self._gcodes_dir()
        except Exception:
            gcodes_dir = DEFAULT_GCODES_DIR
        self._cleanup_meta_files(meta, gcodes_dir)
        self._resume_meta = None
        try:
            self.store.remove()
        except OSError:
            pass

    # -- resume ------------------------------------------------------------

    @staticmethod
    def _parse_pair(value: Any) -> Optional[Tuple[float, float]]:
        if isinstance(value, str):
            parts = value.replace(" ", "").split(",")
            if len(parts) == 2:
                x, y = _finite(parts[0]), _finite(parts[1])
                if x is not None and y is not None:
                    return x, y
            return None
        if isinstance(value, (list, tuple)) and len(value) == 2:
            x, y = _finite(value[0]), _finite(value[1])
            if x is not None and y is not None:
                return x, y
        return None

    async def _query_mesh_context(self, kapis: Any) -> Dict[str, Any]:
        """Read mesh bounds and the saved default profile for Z correction."""
        result: Any = None
        try:
            result = await kapis.query_objects({
                "bed_mesh": ["profiles", "profile_name", "mesh_min", "mesh_max"],
                "configfile": ["settings"],
            })
        except Exception as exc:
            logging.info(f"{LOG_PREFIX}: bed mesh query unavailable: {exc}")
        area: Optional[Tuple[float, float, float, float]] = None
        profile_out: Optional[Dict[str, Any]] = None
        if isinstance(result, dict):
            bm = result.get("bed_mesh") if isinstance(result.get("bed_mesh"), dict) else {}
            profiles = bm.get("profiles") if isinstance(bm.get("profiles"), dict) else {}
            default = profiles.get("default") if isinstance(profiles.get("default"), dict) else None
            if isinstance(default, dict):
                params = default.get("mesh_params") if isinstance(default.get("mesh_params"), dict) else {}
                try:
                    profile_out = {
                        "min_x": float(params["min_x"]),
                        "max_x": float(params["max_x"]),
                        "min_y": float(params["min_y"]),
                        "max_y": float(params["max_y"]),
                        "x_count": int(params["x_count"]),
                        "y_count": int(params["y_count"]),
                        "points": default.get("points"),
                    }
                    area = (profile_out["min_x"], profile_out["min_y"],
                            profile_out["max_x"], profile_out["max_y"])
                except (KeyError, TypeError, ValueError):
                    profile_out = None
            if area is None:
                cf = result.get("configfile") if isinstance(result.get("configfile"), dict) else {}
                settings = cf.get("settings") if isinstance(cf.get("settings"), dict) else {}
                bed_cfg = settings.get("bed_mesh") if isinstance(settings.get("bed_mesh"), dict) else {}
                lo = self._parse_pair(bed_cfg.get("mesh_min"))
                hi = self._parse_pair(bed_cfg.get("mesh_max"))
                if lo is not None and hi is not None and hi[0] > lo[0] and hi[1] > lo[1]:
                    area = (lo[0], lo[1], hi[0], hi[1])
        if area is None:
            bm_min = None
            if isinstance(result, dict) and isinstance(result.get("bed_mesh"), dict):
                bm_min = self._parse_pair(result["bed_mesh"].get("mesh_min"))
                bm_max = self._parse_pair(result["bed_mesh"].get("mesh_max"))
                if bm_min and bm_max and bm_max[0] > bm_min[0]:
                    area = (bm_min[0], bm_min[1], bm_max[0], bm_max[1])
        if area is None:
            area = DEFAULT_PROBE_AREA
        info: Dict[str, Any] = {"area": area}
        if profile_out is not None:
            info["profile"] = profile_out
        return info

    async def _query_state(self, kapis: Any) -> Dict[str, Any]:
        try:
            result = await kapis.query_objects({
                "print_stats": ["state", "filename"],
                "virtual_sdcard": ["is_active"],
            })
        except Exception as exc:
            raise PowerLossError(f"Klipper is not reachable: {exc}")
        if not isinstance(result, dict):
            raise PowerLossError("Klipper returned no status")
        ps = result.get("print_stats") or {}
        vs = result.get("virtual_sdcard") or {}
        return {
            "state": ps.get("state") or "",
            "filename": ps.get("filename") or "",
            "active": bool(vs.get("is_active")),
        }

    async def _wait_for_start(self, kapis: Any, resume_name: str,
                              timeout: Optional[float] = None) -> Tuple[bool, Dict[str, Any]]:
        limit = self.resume_confirm_timeout if timeout is None else timeout
        deadline = time.monotonic() + limit
        last: Dict[str, Any] = {"state": "", "filename": "", "active": False}
        while True:
            try:
                last = await self._query_state(kapis)
            except PowerLossError:
                pass
            if last.get("state") in ("printing", "paused") and last.get("filename") == resume_name:
                return True, last
            if time.monotonic() >= deadline:
                return False, last
            await asyncio.sleep(0.2)

    async def resume(self) -> Dict[str, Any]:
        if self._resume_lock.locked():
            raise PowerLossError("a resume or discard is already in progress")
        async with self._resume_lock:
            self._resume_busy = True
            self._last_error = None
            try:
                return await self._resume_locked()
            except PowerLossError as exc:
                self._last_error = str(exc)
                raise
            except Exception as exc:
                logging.exception(f"{LOG_PREFIX}: resume failed")
                self._last_error = f"resume failed: {exc}"
                raise PowerLossError(f"resume failed: {exc}")
            finally:
                self._resume_busy = False

    async def _resume_locked(self) -> Dict[str, Any]:
        try:
            kapis = self.server.lookup_component("klippy_apis")
        except Exception as exc:
            raise PowerLossError(f"klippy_apis unavailable: {exc}")
        if not self._klippy_ready:
            raise PowerLossError("Klipper is not ready")
        cp, err = await asyncio.to_thread(self.store.load)
        if err:
            self._load_error = err
            raise PowerLossError(f"checkpoint is unreadable: {err}")
        if cp is None:
            raise PowerLossError("no power-loss checkpoint found")
        self._checkpoint = cp
        if cp.get("complete"):
            raise PowerLossError("the saved checkpoint belongs to a finished print; nothing to resume")
        current = await self._query_state(kapis)
        state = current.get("state") or ""
        if state in ("printing", "paused") or current.get("active"):
            raise PowerLossError(f"printer is busy ({state or 'printing'}); cancel or finish the current print first")
        if state not in ("standby", "complete", "cancelled"):
            raise PowerLossError(f"printer is not ready to resume (state: {state or 'unknown'})")

        gcodes_dir = self._gcodes_dir()
        original = cp["filename"]
        original_path = resolve_under(gcodes_dir, original)
        if not os.path.isfile(original_path):
            raise PowerLossError(f"original G-code file not found: {original}")
        resume_name = make_resume_filename(original)
        resume_path = resolve_under(gcodes_dir, resume_name)
        # A resume file left from an earlier resume of a different file is
        # stale: remove it so only the current one sits in the G-code folder.
        previous_meta = self._resume_meta
        if isinstance(previous_meta, dict) and previous_meta.get("resume_filename") != resume_name:
            old_name = previous_meta.get("resume_filename")
            if is_resume_filename(old_name):
                try:
                    old_path = resolve_under(gcodes_dir, old_name)
                    if os.path.isfile(old_path):
                        os.unlink(old_path)
                        fsync_directory(os.path.dirname(old_path))
                except Exception:
                    pass
            self._resume_meta = None
            try:
                self.store.clear_resume_meta()
            except Exception:
                pass
        klipper_objects: set = set()
        try:
            listed = await kapis.get_object_list()
            klipper_objects = {str(o) for o in listed}
        except Exception as exc:
            raise PowerLossError(f"cannot list Klipper objects: {exc}")
        probe_available = "probe" in klipper_objects
        if not probe_available:
            raise PowerLossError(
                "resume needs a probe object to measure Z at a free spot; "
                "this printer has no probe configured")
        mesh_info = await self._query_mesh_context(kapis)
        meta = await asyncio.to_thread(
            generate_resume_file, original_path, original, resume_path, cp,
            self.resume_options, mesh_info, probe_available)
        meta["resume_filename"] = resume_name
        try:
            await asyncio.to_thread(self.store.save_resume_meta, meta)
        except Exception as exc:
            await asyncio.to_thread(self._cleanup_meta_files, meta, gcodes_dir)
            raise PowerLossError(f"cannot save resume metadata: {exc}")
        self._resume_meta = meta
        logging.info(f"{LOG_PREFIX}: starting resume file {resume_name} for {original} "
                     f"(layer {meta.get('resume_layer')}, byte {meta.get('cut_offset')})")
        try:
            await kapis.run_gcode(f'SDCARD_PRINT_FILE FILENAME="{resume_name}"')
        except Exception as exc:
            self._resume_meta = None
            await asyncio.to_thread(self._cleanup_meta_files, meta, gcodes_dir)
            raise PowerLossError(f"Klipper refused the resume file: {exc}")

        confirmed, after = await self._wait_for_start(kapis, resume_name)
        if not confirmed:
            after_state = after.get("state") or ""
            if after_state in ("standby", "complete", "cancelled") and not after.get("active"):
                # Nothing started: put things back, keep the checkpoint.
                try:
                    await kapis.run_gcode("SDCARD_RESET_FILE")
                except Exception:
                    pass
                self._resume_meta = None
                await asyncio.to_thread(self._cleanup_meta_files, meta, gcodes_dir)
                raise PowerLossError("the resume print did not start; checkpoint kept")
            if after_state in ("printing", "paused") and after.get("filename") != resume_name:
                self._resume_meta = None
                await asyncio.to_thread(self._cleanup_meta_files, meta, gcodes_dir)
                raise PowerLossError(
                    f"another print is active ({after.get('filename') or 'unknown'}); checkpoint kept")
            raise PowerLossError(
                "could not confirm the resume print start; checkpoint kept (see POWERLOSS_STATUS)")

        # A status update usually starts tracking; do it here too in case the
        # update raced with the confirmation.
        if self._active is None or self._active.get("active_filename") != resume_name:
            self._begin_job(resume_name, "printing")
        message = (f"resumed {original} at layer {meta.get('resume_layer')} "
                   f"(byte {meta.get('cut_offset')}, resume file {resume_name})")
        logging.info(f"{LOG_PREFIX}: {message}")
        return {
            "status": "resumed",
            "message": message,
            "original": original,
            "resume_file": resume_name,
            "resume_layer": meta.get("resume_layer"),
            "total_layer": meta.get("total_layer"),
            "strategy": meta.get("strategy"),
            "cut_offset": meta.get("cut_offset"),
            "resume_count": meta.get("resume_count"),
        }

    # -- remote methods (Klipper action_call_remote_method) ----------------

    async def remote_status(self, **kwargs: Any) -> None:
        try:
            await self._console(self.describe_status(await self.status()))
        except Exception as exc:
            await self._console(f"Datel OS: power-loss status failed: {exc}")

    async def remote_resume(self, **kwargs: Any) -> None:
        try:
            result = await self.resume()
            await self._console(f"Datel OS: {result['message']}")
        except Exception as exc:
            await self._console(f"Datel OS: resume failed: {exc}")

    async def remote_discard(self, **kwargs: Any) -> None:
        try:
            result = await self.discard()
            if result.get("filename"):
                await self._console(f"Datel OS: power-loss checkpoint for {result['filename']} discarded")
            else:
                await self._console("Datel OS: no power-loss checkpoint to discard")
        except Exception as exc:
            await self._console(f"Datel OS: discard failed: {exc}")

    async def remote_enable(self, **kwargs: Any) -> None:
        try:
            await self.set_enabled(True)
            await self._console("Datel OS: power-loss checkpointing enabled for this session")
        except Exception as exc:
            await self._console(f"Datel OS: enable failed: {exc}")

    async def remote_disable(self, **kwargs: Any) -> None:
        try:
            await self.set_enabled(False)
            await self._console("Datel OS: power-loss checkpointing disabled for this session "
                                "(until Moonraker restarts)")
        except Exception as exc:
            await self._console(f"Datel OS: disable failed: {exc}")

    async def remote_checkpoint(self, **kwargs: Any) -> None:
        try:
            result = await self.checkpoint_now()
            detail = f"file_position {result.get('file_position')} layer {result.get('current_layer')}"
            await self._console(f"Datel OS: checkpoint saved for {result.get('filename')} ({detail})")
        except Exception as exc:
            await self._console(f"Datel OS: checkpoint failed: {exc}")

    # -- HTTP endpoints (/server/k1os/powerloss...) ------------------------

    async def _handle_status(self, web_request: "WebRequest") -> Dict[str, Any]:
        return await self.status()

    async def _handle_resume(self, web_request: "WebRequest") -> Dict[str, Any]:
        try:
            return await self.resume()
        except PowerLossError as exc:
            raise self.server.error(str(exc), 400)

    async def _handle_discard(self, web_request: "WebRequest") -> Dict[str, Any]:
        try:
            return await self.discard()
        except PowerLossError as exc:
            raise self.server.error(str(exc), 400)

    async def _handle_enable(self, web_request: "WebRequest") -> Dict[str, Any]:
        return await self.set_enabled(True)

    async def _handle_disable(self, web_request: "WebRequest") -> Dict[str, Any]:
        return await self.set_enabled(False)

    async def _handle_checkpoint(self, web_request: "WebRequest") -> Dict[str, Any]:
        try:
            return await self.checkpoint_now()
        except PowerLossError as exc:
            raise self.server.error(str(exc), 400)


def load_component(config: "ConfigHelper") -> K1osPowerLoss:
    return K1osPowerLoss(config)
