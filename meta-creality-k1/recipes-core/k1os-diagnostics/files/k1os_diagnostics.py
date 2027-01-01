# k1os_diagnostics: mechanical/vibration diagnostics for Datel OS.
#
# Moonraker component behind the macros DIAG_STATUS and DIAG_MESH and the CLI
# `k1os-diag`:
#   remote methods (Klipper action_call_remote_method):
#     k1os_diag_status  - print a printer status summary to the console
#     k1os_diag_mesh    - print bed mesh statistics and advice to the console
#   HTTP endpoints (prefix /server):
#     GET  /server/k1os/diagnostics/status
#     GET  /server/k1os/diagnostics/mesh
#     POST /server/k1os/diagnostics/resonance          (motion; confirm=true)
#     GET  /server/k1os/diagnostics/resonance/status
#
# The resonance job runs TEST_RESONANCES AXIS=X / AXIS=Y (or SHAPER_CALIBRATE
# with calibrate=true) through klippy_apis.run_gcode, finds the CSV files that
# zklippy wrote to /tmp (or the configured resonance_dirs), analyses them with
# the stdlib-only k1os_diag_core module and writes a text report, JSON and SVG
# graph to /usr/data/k1os/diagnostics/.  Nothing moves without an explicit
# confirm=true (CLI --yes).
#
# Why not Shake&Tune or other Klipper Python extras: the Datel OS host is
# zklippy (Zig), which does not load Python extras, has no numpy and does not
# support skew_correction, BED_MESH_CHECK or axis_twist_compensation.
#
# MIT License, part of Datel OS.
from __future__ import annotations

import asyncio
import collections
import copy
import glob
import logging
import os
import platform
import re
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

if TYPE_CHECKING:
    from ..common import WebRequest
    from ..confighelper import ConfigHelper

try:
    from . import k1os_diag_core as core
except Exception:  # loaded outside the moonraker.components package (tests)
    import importlib.util
    import sys

    _existing = sys.modules.get("k1os_diag_core")
    if _existing is not None:
        core = _existing
    else:
        _core_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "k1os_diag_core.py")
        _spec = importlib.util.spec_from_file_location("k1os_diag_core", _core_path)
        assert _spec is not None and _spec.loader is not None
        core = importlib.util.module_from_spec(_spec)
        sys.modules["k1os_diag_core"] = core
        _spec.loader.exec_module(core)

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
DEFAULT_OUTPUT_DIR = "/usr/data/k1os/diagnostics"
MAX_JOB_LOG = 300
MAX_CONSOLE_LINE = 220

# Objects needed for the resonance pre-flight check.
_PREFLIGHT_QUERY: Dict[str, Optional[List[str]]] = {
    "webhooks": ["state", "state_message"],
    "print_stats": ["state"],
    "idle_timeout": ["state"],
    "toolhead": ["homed_axes"],
    "adxl345": ["is_active"],
    "configfile": ["config"],
}

_MESH_QUERY: Dict[str, Optional[List[str]]] = {
    "bed_mesh": ["profile_name", "mesh_min", "mesh_max", "probed_matrix",
                 "mesh_matrix", "profiles"],
    "toolhead": ["axis_maximum", "axis_minimum"],
}


def _gcode_str(text: str, limit: int = MAX_CONSOLE_LINE) -> str:
    """A string safe inside RESPOND MSG="..."."""
    clean = re.sub(r"[\r\n\"]", " ", str(text))
    clean = re.sub(r"\s+", " ", clean).strip()
    if len(clean) > limit:
        clean = clean[: limit - 3] + "..."
    return clean


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return False


def parse_axes(value: Any) -> List[str]:
    """Normalise an axis selector into TEST_RESONANCES AXIS values.

    Accepts 'x', 'y', '1,1', lists of those (JSON from the CLI), or strings
    separated by ';'.  'X,Y' is accepted as the two standard axes; diagonal
    belt-check axes use ';' (e.g. "1,1;1,-1") because they contain commas.
    """
    if value is None:
        return ["x", "y"]
    raw_items: List[Any]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ["x", "y"]
        if ";" in text:
            raw_items = [part for part in text.split(";") if part.strip()]
        elif "," in text and all(part.strip().lower() in ("x", "y") for part in text.split(",")):
            raw_items = text.split(",")
        else:
            raw_items = [text]
    elif isinstance(value, (list, tuple)):
        raw_items = []
        for item in value:
            if isinstance(item, str) and "," in item and all(
                    part.strip().lower() in ("x", "y") for part in item.split(",")):
                raw_items.extend(item.split(","))
            else:
                raw_items.append(item)
    else:
        raise core.DiagError("axes must be a list or string")
    axes: List[str] = []
    for item in raw_items:
        if not isinstance(item, str):
            raise core.DiagError("invalid axis selector: %r" % (item,))
        token = item.strip().lower().replace(" ", "")
        if token in ("x", "y"):
            norm = token
        elif re.match(r"^-?\d+(\.\d+)?,-?\d+(\.\d+)?$", token):
            dir_x, dir_y = [float(part) for part in token.split(",")]
            if abs(dir_x) > 1.001 or abs(dir_y) > 1.001:
                raise core.DiagError("custom axis direction must be within -1..1: %s" % token)
            if dir_x == 0.0 and dir_y == 0.0:
                raise core.DiagError("custom axis direction cannot be 0,0")
            norm = "%g,%g" % (dir_x, dir_y)
        else:
            raise core.DiagError(
                "invalid axis %r (use X, Y or a direction like 1,1)" % (item,))
        if norm not in axes:
            axes.append(norm)
    if not axes:
        raise core.DiagError("no axes selected")
    if len(axes) > 4:
        raise core.DiagError("too many axes (maximum 4)")
    return axes


def axis_label(axis: str) -> str:
    if axis in ("x", "y"):
        return axis.upper()
    return axis


class K1osDiagnostics:
    def __init__(self, config: ConfigHelper) -> None:
        self.server = config.get_server()
        self.eventloop = self.server.get_event_loop()
        self.enabled: bool = config.getboolean("enabled", True)
        self.output_dir: str = str(config.get("output_dir", DEFAULT_OUTPUT_DIR))
        dirs_raw = str(config.get("resonance_dirs", "/tmp"))
        dirs = [part.strip() for part in re.split(r"[,;\s]+", dirs_raw) if part.strip()]
        self.resonance_dirs: List[str] = dirs or ["/tmp"]
        self.mesh_thresholds: Dict[str, float] = {
            "warn_range": config.getfloat("mesh_warn_range", core.MESH_DEFAULTS["warn_range"]),
            "warn_deviation": config.getfloat("mesh_warn_deviation", core.MESH_DEFAULTS["warn_deviation"]),
            "spot_threshold": config.getfloat("mesh_spot_threshold", core.MESH_DEFAULTS["spot_threshold"]),
            "adjacent_threshold": config.getfloat("mesh_adjacent_threshold", core.MESH_DEFAULTS["adjacent_threshold"]),
        }
        self.klippy_apis = self.server.lookup_component("klippy_apis")

        self._job: Optional[Dict[str, Any]] = None
        self._job_task: Optional[asyncio.Task] = None
        self._capturing = False
        self._captured: List[str] = []
        self._recent_errors: "collections.deque" = collections.deque(maxlen=10)

        self.server.register_remote_method("k1os_diag_status", self.remote_status)
        self.server.register_remote_method("k1os_diag_mesh", self.remote_mesh)
        self.server.register_endpoint(
            "/server/k1os/diagnostics/status", ["GET"], self._handle_status)
        self.server.register_endpoint(
            "/server/k1os/diagnostics/mesh", ["GET"], self._handle_mesh)
        self.server.register_endpoint(
            "/server/k1os/diagnostics/resonance", ["POST"], self._handle_resonance_start)
        self.server.register_endpoint(
            "/server/k1os/diagnostics/resonance/status", ["GET"], self._handle_resonance_status)

        self.server.register_event_handler("server:gcode_response", self._on_gcode_response)
        self.server.register_event_handler("server:klippy_disconnect", self._on_klippy_disconnect)

    # ----- event handlers -------------------------------------------------

    def _on_gcode_response(self, response: str) -> None:
        if not isinstance(response, str):
            response = str(response)
        if self._capturing:
            self._captured.append(response)
            job = self._job
            if job is not None and job.get("state") == "running":
                line = response.strip()
                if line:
                    log = job.setdefault("log", [])
                    if len(log) < MAX_JOB_LOG:
                        log.append("klipper: " + line[:MAX_CONSOLE_LINE])
        stripped = response.strip()
        low = stripped.lower()
        if (stripped.startswith("!!") or "shutdown" in low or "traceback" in low
                or "timer too close" in low):
            clean = re.sub(r"^(//|!!)\s*", "", stripped)
            clean = re.sub(r"\s+", " ", clean)[:200]
            if clean:
                self._recent_errors.append(clean)

    def _on_klippy_disconnect(self) -> None:
        self._capturing = False

    # ----- helpers --------------------------------------------------------

    async def _console(self, text: str, max_lines: int = 30) -> None:
        lines = [line for line in str(text).strip().splitlines() if line.strip()]
        for line in lines[:max_lines]:
            msg = _gcode_str(line)
            if not msg:
                continue
            try:
                await self.klippy_apis.run_gcode('RESPOND TYPE=echo MSG="%s"' % msg)
            except Exception:
                logging.info("k1os_diagnostics: %s", msg)

    def _job_log(self, job: Dict[str, Any], message: str) -> None:
        log = job.setdefault("log", [])
        if len(log) < MAX_JOB_LOG:
            log.append(message[:MAX_CONSOLE_LINE])
        logging.info("k1os_diagnostics: %s", message)

    def _mesh_from_raw(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        toolhead = raw.get("toolhead") if isinstance(raw.get("toolhead"), dict) else {}
        return core.analyze_mesh(
            raw.get("bed_mesh"),
            thresholds=self.mesh_thresholds,
            axis_limits={
                "axis_maximum": toolhead.get("axis_maximum"),
                "axis_minimum": toolhead.get("axis_minimum"),
            },
        )

    async def collect_status(self) -> Dict[str, Any]:
        objects: List[str] = []
        try:
            objects = await self.klippy_apis.get_object_list(default=[]) or []
        except Exception:
            objects = []
        try:
            raw = await self.klippy_apis.query_objects(core.STATUS_QUERY)
        except Exception as exc:
            raise self.server.error("Cannot query Klipper status: %s" % (exc,), 503)
        info: Dict[str, Any] = {}
        try:
            got = await self.klippy_apis.get_klippy_info(default={})
            if isinstance(got, dict):
                info = got
        except Exception:
            info = {}
        kernel = platform.release()
        latest = core.read_latest_report(self.output_dir)
        recent = list(self._recent_errors)
        return core.build_status(
            raw,
            object_list=objects,
            info=info,
            kernel=kernel,
            recent_errors=recent,
            latest_resonance=latest,
            output_dir=self.output_dir,
            mesh_thresholds=self.mesh_thresholds,
        )

    async def collect_mesh(self) -> Dict[str, Any]:
        try:
            raw = await self.klippy_apis.query_objects(_MESH_QUERY)
        except Exception as exc:
            raise self.server.error("Cannot query bed mesh: %s" % (exc,), 503)
        return self._mesh_from_raw(raw)

    # ----- remote methods (macros) ---------------------------------------

    async def remote_status(self, **kwargs: Any) -> None:
        try:
            summary = await self.collect_status()
            await self._console(summary["text"], max_lines=30)
        except Exception as exc:
            await self._console("Datel OS diagnostics error: %s" % (exc,), max_lines=3)

    async def remote_mesh(self, **kwargs: Any) -> None:
        try:
            mesh = await self.collect_mesh()
            await self._console(mesh.get("text") or core.format_mesh_text(mesh), max_lines=30)
        except Exception as exc:
            await self._console("Datel OS mesh diagnostics error: %s" % (exc,), max_lines=3)

    # ----- HTTP endpoints -------------------------------------------------

    async def _handle_status(self, web_request: "WebRequest") -> Dict[str, Any]:
        return await self.collect_status()

    async def _handle_mesh(self, web_request: "WebRequest") -> Dict[str, Any]:
        return await self.collect_mesh()

    async def _handle_resonance_status(self, web_request: "WebRequest") -> Dict[str, Any]:
        job = self._public_job()
        if job is None:
            return {"job": None, "state": "idle", "output_dir": self.output_dir}
        return {"job": job, "state": job.get("state"), "output_dir": self.output_dir}

    async def _handle_resonance_start(self, web_request: "WebRequest") -> Dict[str, Any]:
        args = dict(web_request.get_args() or {})
        if not self.enabled:
            raise self.server.error(
                "k1os_diagnostics is disabled ([k1os_diagnostics] enabled: false in "
                "moonraker.conf); resonance tests are not started", 503)
        confirm = args.get("confirm", args.get("yes", False))
        if not _as_bool(confirm):
            raise self.server.error(
                "Resonance tests move the toolhead fast: explicit confirmation is "
                "required (confirm=true over HTTP, `k1os-diag resonance --yes` on "
                "the CLI). Nothing was started.", 400)
        calibrate = _as_bool(args.get("calibrate", args.get("shaper", False)))
        try:
            axes = parse_axes(args.get("axes", args.get("axis")))
            suffix = str(args.get("name", args.get("suffix", "")) or "").strip()
            if not suffix:
                suffix = "k1os_" + time.strftime("%Y%m%d_%H%M%S")
            if not NAME_RE.match(suffix):
                raise core.DiagError(
                    "name must be 1-48 letters, digits, '_' or '-'")
            point: Optional[str] = None
            raw_point = args.get("point")
            if raw_point not in (None, ""):
                coords = [part.strip() for part in str(raw_point).split(",")]
                if len(coords) != 3:
                    raise core.DiagError("point must be X,Y,Z")
                try:
                    values = [float(part) for part in coords]
                except ValueError:
                    raise core.DiagError("point must be X,Y,Z numbers")
                if not all(v == v and abs(v) < 1e6 for v in values):
                    raise core.DiagError("point must be finite numbers")
                point = "%.3f,%.3f,%.3f" % tuple(values)
            if calibrate:
                if any(axis not in ("x", "y") for axis in axes):
                    raise core.DiagError("SHAPER_CALIBRATE supports only X and Y axes")
                if point is not None:
                    raise core.DiagError("point is not supported with calibrate (SHAPER_CALIBRATE)")
            max_freq = float(args.get("max_freq", core.DEFAULT_MAX_FREQ))
            if not (10.0 <= max_freq <= 300.0):
                raise core.DiagError("max_freq must be between 10 and 300 Hz")
        except (core.DiagError, TypeError, ValueError) as exc:
            raise self.server.error(str(exc), 400)

        if self._job is not None and self._job.get("state") == "running":
            raise self.server.error(
                "A resonance test is already running; wait for it to finish", 409)
        try:
            ready = await self._check_ready()
        except core.DiagError as exc:
            raise self.server.error(str(exc), 409)
        except Exception as exc:
            raise self.server.error("Cannot check printer state: %s" % (exc,), 503)

        job: Dict[str, Any] = {
            "id": "res_" + time.strftime("%Y%m%d_%H%M%S"),
            "state": "running",
            "started_utc": core.utc_now_iso(),
            "finished_utc": None,
            "axes": [axis_label(axis) for axis in axes],
            "mode": "shaper_calibrate" if calibrate else "test_resonances",
            "suffix": suffix,
            "point": point,
            "max_freq": max_freq,
            "preflight": ready,
            "log": [],
            "error": None,
            "files": [],
            "reports": None,
            "text": None,
        }
        self._job = job
        self._job_task = asyncio.create_task(
            self._run_resonance_job(job, axes, suffix, point, calibrate, max_freq))
        return {"started": True, "job": self._public_job()}

    def _public_job(self) -> Optional[Dict[str, Any]]:
        if self._job is None:
            return None
        job = copy.deepcopy(self._job)
        result = job.pop("result", None)
        if isinstance(result, dict):
            # Keep the compact JSON result, without repeating the full text.
            result = dict(result)
            result.pop("text", None)
            job["result"] = result
        return job

    async def _check_ready(self) -> Dict[str, Any]:
        objects: List[str] = []
        try:
            objects = await self.klippy_apis.get_object_list(default=[]) or []
        except Exception:
            objects = []
        try:
            raw = await self.klippy_apis.query_objects(_PREFLIGHT_QUERY)
        except Exception as exc:
            raise core.DiagError("Cannot query printer state: %s" % (exc,))
        # adxl345/resonance_tester have no get_status() and are missing from
        # printer.objects.list even when configured; configfile sections are
        # the reliable check.  If configfile was not reported at all, do not
        # refuse here: the command itself will report whether it exists.
        sections = core.config_sections(raw)
        if sections and not core.adxl_available(raw, objects):
            raise core.DiagError(
                "ADXL345/resonance_tester is not configured: TEST_RESONANCES is unavailable")
        webhooks = raw.get("webhooks") if isinstance(raw.get("webhooks"), dict) else {}
        state = webhooks.get("state")
        if state != "ready":
            raise core.DiagError(
                "Klipper is not ready (state=%s): %s"
                % (state, _gcode_str(webhooks.get("state_message") or "", 160)))
        pstate = (raw.get("print_stats") or {}).get("state")
        if pstate in ("printing", "paused"):
            raise core.DiagError(
                "Printer is %s; resonance tests only run while idle" % pstate)
        idle_state = (raw.get("idle_timeout") or {}).get("state")
        if idle_state == "Printing":
            raise core.DiagError(
                "Klipper is busy (idle_timeout state=Printing); try again when idle")
        homed = str((raw.get("toolhead") or {}).get("homed_axes") or "").lower()
        missing = [axis for axis in "xyz" if axis not in homed]
        if missing:
            raise core.DiagError(
                "Toolhead is not homed (missing %s); run G28 before the resonance test"
                % ",".join(missing))
        return {
            "print_state": pstate,
            "idle_timeout_state": idle_state,
            "homed_axes": homed,
        }

    # ----- resonance job --------------------------------------------------

    @staticmethod
    def _axis_suffix(axis: str) -> str:
        return re.sub(r"[^A-Za-z0-9_-]+", "_", axis).strip("_") or "axis"

    def _snapshot_csvs(self) -> Dict[str, Tuple[int, int]]:
        """State of existing resonance CSVs so stale files are not picked up."""
        snap: Dict[str, Tuple[int, int]] = {}
        for directory in self.resonance_dirs:
            for base in ("resonances", "calibration_data"):
                for path in glob.glob(os.path.join(directory, base + "_*.csv")):
                    try:
                        st = os.stat(path)
                    except OSError:
                        continue
                    snap[os.path.abspath(path)] = (st.st_mtime_ns, st.st_size)
        return snap

    @staticmethod
    def _unchanged(path: str, before: Dict[str, Tuple[int, int]]) -> bool:
        key = os.path.abspath(path)
        if key not in before:
            return False
        try:
            st = os.stat(path)
        except OSError:
            return True
        return (st.st_mtime_ns, st.st_size) == before[key]

    @staticmethod
    def _same_axis(file_axis: str, axis: str) -> bool:
        if file_axis.lower() == axis.lower():
            return True
        try:
            fa = [float(part) for part in file_axis.split(",")]
            fb = [float(part) for part in axis.split(",")]
        except ValueError:
            return False
        return (len(fa) == 2 and len(fb) == 2
                and abs(fa[0] - fb[0]) < 1e-6 and abs(fa[1] - fb[1]) < 1e-6)

    def _find_csv_files(self, axis: str, name: str, started: float,
                        captured: Sequence[str],
                        before: Optional[Dict[str, Tuple[int, int]]] = None) -> List[str]:
        before = before or {}
        found: List[str] = []
        # 1) Klipper's own "Resonances data written to <path> file" message.
        for line in captured:
            match = re.search(
                r"(?:Resonances|Shaper calibration) data written to\s+(.+?)\s+file",
                line)
            if not match:
                continue
            path = match.group(1).strip()
            if os.path.isfile(path) and not self._unchanged(path, before):
                found.append(path)
        # 2) Files named with the NAME suffix we passed (only new/rewritten).
        patterns = ["resonances_*%s*.csv" % name, "calibration_data_*%s*.csv" % name]
        for directory in self.resonance_dirs:
            for pattern in patterns:
                for path in sorted(glob.glob(os.path.join(directory, pattern))):
                    if not self._unchanged(path, before):
                        found.append(path)
        # 3) Fallback: newest new resonances/calibration CSV of this axis
        #    written since the test started (if the host wrote it under a
        #    different name than expected).
        if not found:
            candidates: List[Tuple[float, str]] = []
            want = axis.lower()
            for directory in self.resonance_dirs:
                for base in ("resonances", "calibration_data"):
                    for path in glob.glob(os.path.join(directory, base + "_*.csv")):
                        if self._unchanged(path, before):
                            continue
                        try:
                            mtime = os.path.getmtime(path)
                        except OSError:
                            continue
                        if mtime < started - 2.0:
                            continue
                        base_name = os.path.basename(path)
                        file_axis = core.detect_axis(base_name)
                        if self._same_axis(file_axis, axis) or (want in base_name.lower()):
                            candidates.append((mtime, path))
            candidates.sort(reverse=True)
            if candidates:
                newest = candidates[0][0]
                found = [path for mtime, path in candidates if newest - mtime <= 5.0]
        unique: List[str] = []
        seen = set()
        for path in found:
            real = os.path.realpath(path)
            if real in seen:
                continue
            seen.add(real)
            unique.append(path)
        return unique

    async def _run_resonance_job(self, job: Dict[str, Any], axes: Sequence[str],
                                 suffix: str, point: Optional[str],
                                 calibrate: bool, max_freq: float) -> None:
        try:
            if not os.path.isdir(self.output_dir):
                os.makedirs(self.output_dir, exist_ok=True)
            found: List[Tuple[str, str]] = []
            for axis in axes:
                name = suffix if len(axes) == 1 else "%s_%s" % (suffix, self._axis_suffix(axis))
                axis_gcode = axis.upper() if axis in ("x", "y") else axis
                if calibrate:
                    script = "SHAPER_CALIBRATE AXIS=%s NAME=%s" % (axis_gcode, name)
                else:
                    script = "TEST_RESONANCES AXIS=%s NAME=%s" % (axis_gcode, name)
                    if point:
                        script += " POINT=%s" % point
                job["current_axis"] = axis_label(axis)
                job["current_script"] = script
                self._job_log(job, "Running %s" % script)
                self._captured = []
                before = self._snapshot_csvs()
                self._capturing = True
                started = time.time()
                try:
                    await self.klippy_apis.run_gcode(script)
                except Exception as exc:
                    raise core.AnalysisError(
                        "Klipper rejected or aborted `%s`: %s" % (script, exc))
                finally:
                    self._capturing = False
                captured = list(self._captured)
                paths = self._find_csv_files(axis, name, started, captured, before)
                if not paths:
                    tail = " | ".join(
                        _gcode_str(line, 160) for line in captured[-5:] if line.strip())
                    raise core.AnalysisError(
                        "No CSV file found for axis %s after `%s` (searched %s for "
                        "resonances_*%s*.csv and calibration_data_*%s*.csv). "
                        "Klipper said: %s"
                        % (axis_label(axis), script, ", ".join(self.resonance_dirs),
                           name, name, tail or "(nothing)"))
                for path in paths:
                    self._job_log(job, "Found CSV: %s" % path)
                    found.append((axis_label(axis), path))
            if not found:
                raise core.AnalysisError("No CSV files were produced")
            job["files"] = [
                {"axis": label, "path": path, "file": os.path.basename(path)}
                for label, path in found
            ]
            self._job_log(job, "Analysing %d CSV file(s)" % len(found))
            def analyze():
                result, plot_data = core.analyze_files(
                    found, min_freq=core.DEFAULT_MIN_FREQ, max_freq=max_freq)
                artifacts = core.write_report(result, plot_data, self.output_dir,
                                              label="resonance")
                return result, artifacts
            # Pure-Python FFT + SVG writing is too heavy for Moonraker's event
            # loop on the X2000; run it in the server's worker thread.
            result, artifacts = await self.eventloop.run_in_thread(analyze)
            job["reports"] = artifacts
            job["text"] = result.get("text")
            job["result"] = result
            job["state"] = "done"
            job["finished_utc"] = core.utc_now_iso()
            self._job_log(job, "Report written: %s" % artifacts.get("txt_dated"))
        except Exception as exc:
            logging.warning("k1os_diagnostics: resonance test failed: %s", exc)
            job["error"] = str(exc)
            job["state"] = "error"
            job["finished_utc"] = core.utc_now_iso()
            self._job_log(job, "ERROR: %s" % exc)
        finally:
            self._capturing = False


def load_component(config: ConfigHelper) -> K1osDiagnostics:
    return K1osDiagnostics(config)
