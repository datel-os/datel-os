#!/usr/bin/env python3
"""Host-side tests for k1os-diagnostics (no printer, no network beyond localhost).

    python3 k1os_diag_test.py <dir with the recipe's files>

The recipe runs this in do_compile.  Exercises:
  * resonance CSV parsing/analysis (PSD and raw formats, malformed input)
  * X/Y comparison, SVG/JSON/text report writing
  * bed mesh analysis (stats, spots, profile match, advice)
  * status summary building
  * k1os-diag CLI (help, analyze, status/mesh/resonance against a fake
    Moonraker HTTP server on 127.0.0.1)
  * the Moonraker component with fake klippy_apis and a synthetic CSV run
"""
from __future__ import annotations

import asyncio
import copy
import http.server
import importlib.machinery
import importlib.util
import io
import json
import math
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET

# Keep the source/recipe directory clean when the tests are run in place.
sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

PASS = 0
FAIL = 0
FAILURES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("ok   %s" % name)
    else:
        FAIL += 1
        FAILURES.append(name)
        print("FAIL %s%s" % (name, (": " + str(detail)) if detail else ""))


def load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# fake Moonraker HTTP server for CLI tests
# ---------------------------------------------------------------------------


class FakeMoonraker:
    def __init__(self, fixture):
        self.fixture = fixture
        self.posts = []
        self.resonance_polls = 0
        self.status_override = {}
        self.print_state = "standby"
        self.homed_axes = "xyz"
        self.webhooks_state = "ready"
        self.objects = list(fixture["objects"])
        self.gcode_help = {"TEST_RESONANCES": "Runs the resonance test for a specified axis",
                           "SHAPER_CALIBRATE": "Similar to TEST_RESONANCES but suggest input shaper config"}

        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, payload):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _status_for(self, qs):
                status = {}
                for key, vals in qs.items():
                    raw = vals[0] if vals else ""
                    fields = [f for f in raw.split(",") if f] if raw else []
                    if key in ("print_stats",):
                        obj = {"state": outer.print_state, "filename": "benchy.gcode",
                               "print_duration": 12.0, "message": ""}
                    elif key == "toolhead":
                        obj = {"homed_axes": outer.homed_axes,
                               "axis_maximum": [235.0, 235.0, 250.0],
                               "axis_minimum": [-5.0, -5.0, -5.0]}
                    elif key == "webhooks":
                        obj = {"state": outer.webhooks_state, "state_message": "Printer is ready"}
                    else:
                        obj = outer.fixture["status"].get(key)
                    if obj is None:
                        status[key] = {}
                    elif fields:
                        status[key] = {f: obj.get(f) for f in fields}
                    else:
                        status[key] = dict(obj)
                for key, val in outer.status_override.items():
                    if key in status and isinstance(status[key], dict):
                        status[key].update(val)
                return status

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                if parsed.path == "/printer/info":
                    self._send(200, {"result": outer.fixture["info"]})
                elif parsed.path == "/printer/objects/list":
                    self._send(200, {"result": {"objects": outer.objects}})
                elif parsed.path == "/printer/objects/query":
                    self._send(200, {"result": {"eventtime": 0.0,
                                                "status": self._status_for(qs)}})
                elif parsed.path == "/server/gcode_store":
                    self._send(200, {"result": {"gcode_store": outer.fixture["gcode_store"]}})
                elif parsed.path == "/printer/gcode/help":
                    self._send(200, {"result": outer.gcode_help})
                elif parsed.path == "/server/k1os/diagnostics/resonance/status":
                    outer.resonance_polls += 1
                    if outer.resonance_polls == 1:
                        job = {"id": "res_fake1", "state": "running", "log": ["Running TEST_RESONANCES"],
                               "axes": ["X"], "text": None, "reports": None, "error": None}
                    else:
                        job = {"id": "res_fake1", "state": "done", "log": ["Running TEST_RESONANCES", "done"],
                               "axes": ["X"], "text": "FAKE RESULT TEXT\n",
                               "reports": {"txt_dated": "/tmp/x.txt", "json_dated": "/tmp/x.json",
                                           "svg_dated": "/tmp/x.svg", "txt_latest": "/tmp/x_latest.txt",
                                           "svg_latest": "/tmp/x_latest.svg"},
                               "error": None, "result": {"groups": []}}
                    self._send(200, {"result": {"job": job, "state": job["state"]}})
                else:
                    self._send(404, {"error": {"code": 404, "message": "not found: " + parsed.path}})

            def do_POST(self):
                parsed = urllib.parse.urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8") if length else "{}"
                try:
                    payload = json.loads(body) if body.strip() else {}
                except ValueError:
                    payload = {}
                if parsed.path == "/server/k1os/diagnostics/resonance":
                    outer.posts.append(payload)
                    if not payload.get("confirm"):
                        self._send(400, {"error": {"code": 400, "message": "confirmation required"}})
                        return
                    if outer.print_state in ("printing", "paused"):
                        self._send(409, {"error": {"code": 409, "message": "Printer is %s" % outer.print_state}})
                        return
                    job = {"id": "res_fake1", "state": "running", "log": ["Running TEST_RESONANCES"],
                           "axes": payload.get("axes"), "text": None, "reports": None, "error": None}
                    self._send(200, {"result": {"started": True, "job": job}})
                else:
                    self._send(404, {"error": {"code": 404, "message": "not found"}})

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.httpd.server_address
        self.url = "http://%s:%d" % (host, port)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


# ---------------------------------------------------------------------------
# fake server/config/klippy for the Moonraker component
# ---------------------------------------------------------------------------


class FakeError(Exception):
    def __init__(self, message, code=400):
        super().__init__("%d: %s" % (code, message))
        self.code = code
        self.message = message


class FakeEventLoop:
    def __init__(self):
        self.thread_calls = 0

    async def run_in_thread(self, cb, *args):
        self.thread_calls += 1
        return await asyncio.to_thread(cb, *args)


class FakeComponentServer:
    def __init__(self, fixture):
        self.fixture = fixture
        self.methods = {}
        self.endpoints = {}
        self.events = {}
        self.errors = []
        self.event_loop = FakeEventLoop()

    def get_event_loop(self):
        return self.event_loop

    def register_remote_method(self, name, cb):
        self.methods[name] = cb

    def register_endpoint(self, route, methods, cb):
        self.endpoints[route] = (methods, cb)

    def register_event_handler(self, event, cb):
        self.events.setdefault(event, []).append(cb)

    def emit(self, event, *args):
        for cb in self.events.get(event, []):
            cb(*args)

    def lookup_component(self, name):
        return self.klippy

    def error(self, message, code=400):
        err = FakeError(message, code)
        self.errors.append(err)
        return err


class FakeConfig:
    def __init__(self, server, values=None):
        self.server = server
        self.values = values or {}

    def get_server(self):
        return self.server

    def get(self, key, default=None):
        return self.values.get(key, default)

    def getboolean(self, key, default=False):
        return bool(self.values.get(key, default))

    def getfloat(self, key, default=0.0):
        return float(self.values.get(key, default))


class FakeKlippyAPIs:
    def __init__(self, fixture, tmpdir):
        self.fixture = fixture
        self.tmpdir = tmpdir
        self.gcode = []
        self.fixture_state = copy.deepcopy(fixture["status"])
        self.object_list = list(fixture["objects"])
        self.print_state = "standby"
        self.homed_axes = "xyz"
        self.webhooks_state = "ready"
        self.run_handler = None

    async def get_object_list(self, default=None):
        return list(self.object_list)

    async def get_klippy_info(self, send_id=False, default=None):
        return dict(self.fixture["info"])

    async def query_objects(self, objects, default=None):
        status = {}
        for name, fields in objects.items():
            if name == "webhooks":
                obj = {"state": self.webhooks_state, "state_message": "Printer is ready"}
            elif name == "print_stats":
                obj = {"state": self.print_state, "filename": "", "print_duration": 0.0, "message": ""}
            elif name == "idle_timeout":
                obj = {"state": "Ready"}
            elif name == "toolhead":
                obj = {"homed_axes": self.homed_axes, "axis_maximum": [235.0, 235.0, 250.0],
                       "axis_minimum": [-5.0, -5.0, -5.0]}
            else:
                obj = self.fixture_state.get(name)
            if obj is None:
                status[name] = {}
            elif fields:
                status[name] = {f: obj.get(f) for f in fields}
            else:
                status[name] = dict(obj)
        return status

    async def run_gcode(self, script, default=None):
        self.gcode.append(script)
        if self.run_handler is not None:
            result = self.run_handler(script)
            if asyncio.iscoroutine(result):
                await result


# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------


def make_raw_fixture(directory):
    """Generate the 3200-row raw accelerometer CSV used by analyzer/CLI tests."""
    path = os.path.join(directory, "raw_data_x_generated.csv")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("#time,accel_x,accel_y,accel_z\n")
        for i in range(3200):
            t = i / 800.0
            x = 100.0 * math.sin(2 * math.pi * 42.0 * t) + 30.0 * math.sin(2 * math.pi * 68.0 * t)
            y = 15.0 * math.sin(2 * math.pi * 42.0 * t + 0.4)
            z = 9810.0 + 5.0 * math.sin(2 * math.pi * 42.0 * t)
            handle.write("%.6f,%.6f,%.6f,%.6f\n" % (t, x, y, z))
    return path


def test_analyzer(core, workdir, raw_path):
    fx = lambda name: os.path.join(workdir, name)
    x_path = fx("k1os_diag_fixture_resonances_x.csv")
    y_path = fx("k1os_diag_fixture_resonances_y.csv")
    bad_y = fx("k1os_diag_fixture_resonances_y_mismatch.csv")

    res, plot = core.analyze_files([x_path, y_path])
    check("analyze: two groups", len(res["groups"]) == 2, res["groups"])
    gx = res["groups"][0]
    gy = res["groups"][1]
    check("analyze: X group label", gx["axis"] == "X")
    check("analyze: Y group label", gy["axis"] == "Y")
    check("analyze: X dominant 38 Hz", abs(gx["dominant_hz"] - 38.0) <= 0.8, gx["dominant_hz"])
    check("analyze: Y dominant 41.5 Hz", abs(gy["dominant_hz"] - 41.5) <= 0.8, gy["dominant_hz"])
    x_peaks = [p["freq_hz"] for p in gx["peaks"]]
    check("analyze: X second peak near 72 Hz", any(abs(f - 72.0) <= 1.2 for f in x_peaks), x_peaks)
    check("analyze: Y second peak near 75 Hz",
          any(abs(p["freq_hz"] - 75.0) <= 1.2 for p in gy["peaks"]), gy["peaks"])
    check("analyze: peaks normalised", all(0.0 < p["rel"] <= 1.0 for p in gx["peaks"]), gx["peaks"])
    check("analyze: embedded shaper columns X",
          gx["embedded_shapers"] == ["mzv(36.8)", "ei(41.3)"], gx["embedded_shapers"])
    cand = gx["shaper_candidates"]
    check("analyze: shaper candidate keys",
          set(cand) == {"zv", "mzv", "ei", "2hump_ei", "3hump_ei"}, cand)
    check("analyze: zv candidate equals primary", abs(cand["zv"] - gx["primary_hz"]) <= 0.1, cand)
    check("analyze: ei candidate above primary", cand["ei"] > gx["primary_hz"], cand)
    comp = res["comparison"]
    check("analyze: comparison present", isinstance(comp, dict), comp)
    check("analyze: comparison pair X/Y", comp and comp["pair"] == ["X", "Y"], comp)
    check("analyze: peak ratio ~ 38/41.5",
          comp and abs(comp["peak_ratio"] - 38.0 / 41.5) <= 0.03, comp)
    check("analyze: similar axes flagged balanced", comp and comp["similar"] is True, comp)
    check("analyze: text mentions Y and comparison",
          "Y: dominant peak" in res["text"] and "X vs Y" in res["text"] and "SHAPER_CALIBRATE" in res["text"])

    res_bad, _ = core.analyze_files([x_path, bad_y])
    check("analyze: mismatched pair flagged",
          res_bad["comparison"] and res_bad["comparison"]["similar"] is False
          and "differ" in res_bad["comparison"]["verdict"], res_bad["comparison"])

    # Averaging the same axis twice gives one group of two files.
    res_avg, _ = core.analyze_files([x_path, x_path])
    check("analyze: same-axis files averaged",
          len(res_avg["groups"]) == 1 and len(res_avg["groups"][0]["files"]) == 2
          and len(res_avg["files"]) == 2, res_avg["groups"])
    check("analyze: averaged peak unchanged", abs(res_avg["groups"][0]["dominant_hz"] - 38.0) <= 0.8)
    check("analyze: single axis text suggests both axes",
          "Only one axis" in res_avg["text"] and res_avg["comparison"] is None)

    # Raw accelerometer CSV.
    raw = core.parse_resonance_csv(raw_path)
    check("raw: detected format", raw["format"] == "raw_data", raw.get("format"))
    check("raw: rows and fs", raw["rows"] == 3200 and abs(raw["fs"] - 800.0) < 0.01, (raw["rows"], raw["fs"]))
    res_raw, plot_raw = core.analyze_files([raw_path])
    entry = res_raw["files"][0]
    check("raw: detected axis X", entry["axis"] == "X", entry["axis"])
    check("raw: fft metadata", entry["fft_size"] == 2048 and entry["decimation"] == 1, entry)
    check("raw: dominant 42 Hz", abs(entry["dominant_hz"] - 42.0) <= 1.2, entry["dominant_hz"])
    raw_peaks = [p["freq_hz"] for p in entry["peaks"]]
    check("raw: peak near 68 Hz", any(abs(f - 68.0) <= 1.6 for f in raw_peaks), raw_peaks)
    check("raw: text contains peaks", "42.0 Hz" in res_raw["text"], res_raw["text"])

    # Axis name detection from file names.
    check("detect_axis resonances_x", core.detect_axis("resonances_x_k1os_20261226.csv") == "X")
    check("detect_axis calibration_data_y", core.detect_axis("calibration_data_y_20261226_120000.csv") == "Y")
    check("detect_axis raw_data_x chip", core.detect_axis("raw_data_x_adxl345_20261226.csv") == "X")
    check("detect_axis custom direction",
          core.detect_axis("resonances_axis=1.000,1.000_k1os.csv") == "1.000,1.000")
    check("detect_axis fallback", core.detect_axis("my_scan_y.csv") == "Y")

    # Malformed inputs are rejected with CSVFormatError.
    def expect_bad(path, label):
        try:
            core.parse_resonance_csv(path)
        except core.CSVFormatError:
            check("reject " + label, True)
        except Exception as exc:  # wrong exception type
            check("reject " + label, False, "raised %r" % exc)
        else:
            check("reject " + label, False, "no error")

    expect_bad(fx("k1os_diag_fixture_malformed.csv"), "non-numeric PSD value")
    tmp = tempfile.mkdtemp(prefix="k1os-diag-bad-")
    try:
        def write(name, text):
            path = os.path.join(tmp, name)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            return path

        expect_bad(write("empty.csv", ""), "empty CSV")
        expect_bad(write("one_row.csv", "freq,psd_x,psd_xyz\n1.0,0.1,0.1\n"), "only one data row")
        expect_bad(write("no_psd.csv", "freq,accel_x\n1.0,2.0\n2.0,3.0\n"), "missing PSD columns")
        expect_bad(write("bad_freq_order.csv",
                         "freq,psd_x,psd_y,psd_z\n10.0,1,1,1\n10.0,1,1,1\n20.0,1,1,1\n"), "non-increasing freq")
        expect_bad(write("short_row.csv", "freq,psd_x,psd_y,psd_z\n1,1,1\n2,1,1,1\n3,1,1,1\n"), "short row")
        expect_bad(write("nan_value.csv", "freq,psd_x,psd_y,psd_z\n1,nan,1,1\n2,1,1,1\n3,1,1,1\n"),
                   "NaN value")
        expect_bad(write("neg_psd.csv", "freq,psd_x,psd_y,psd_z\n1,-1,1,1\n2,1,1,1\n3,1,1,1\n"),
                   "negative PSD")
        expect_bad(write("tiny_raw.csv", "0.0,1,2,3\n0.001,1,2,3\n"), "raw with too few samples")
        expect_bad(write("garbage.csv", "hello,world\nfoo,bar\n"), "garbage header")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    try:
        core.analyze_files([x_path], min_freq=90.0, max_freq=20.0)
        check("reject inverted band", False)
    except core.AnalysisError:
        check("reject inverted band", True)
    try:
        core.analyze_files([x_path], min_freq=400.0, max_freq=500.0)
        check("reject empty band", False)
    except core.AnalysisError:
        check("reject empty band", True)
    return res, plot


def test_report(core, workdir, res, plot):
    tmp = tempfile.mkdtemp(prefix="k1os-diag-report-")
    try:
        artifacts = core.write_report(res, plot, tmp, label="resonance")
        for key in ("txt_dated", "json_dated", "svg_dated", "txt_latest", "json_latest", "svg_latest"):
            check("report file exists: " + key, os.path.isfile(artifacts.get(key, "")), artifacts.get(key))
        with open(artifacts["json_dated"], "r", encoding="utf-8") as handle:
            data = json.load(handle)
        check("report json parses", data.get("groups") and len(data["groups"]) == 2)
        check("report json has artifacts", data.get("artifacts", {}).get("svg_dated") == artifacts["svg_dated"])
        with open(artifacts["svg_dated"], "r", encoding="utf-8") as handle:
            svg = handle.read()
        check("svg starts with xml", svg.lstrip().startswith("<?xml"))
        check("svg has polylines", svg.count("<polyline") >= 2, svg.count("<polyline"))
        check("svg has frequency labels", "Frequency (Hz)" in svg and "38.0" in svg)
        root = ET.fromstring(svg)
        check("svg is well-formed XML", root.tag.endswith("svg"))
        with open(artifacts["txt_dated"], "r", encoding="utf-8") as handle:
            check("report txt matches", handle.read() == res["text"])
        latest = core.read_latest_report(tmp)
        check("read_latest_report returns report", isinstance(latest, dict)
              and len(latest.get("groups") or []) == 2)
        check("read_latest_report missing dir", core.read_latest_report(os.path.join(tmp, "nope")) is None)
        # XML escaping with an awkward axis label.
        res2, plot2 = core.analyze_files([("X&<Y>", os.path.join(workdir, "k1os_diag_fixture_resonances_x.csv"))])
        art2 = core.write_report(res2, plot2, tmp, label="../bad label/")
        with open(art2["svg_dated"], "r", encoding="utf-8") as handle:
            svg2 = handle.read()
        ET.fromstring(svg2)
        check("svg escapes axis labels", "X&amp;&lt;Y&gt;" in svg2)
        check("report label sanitised", os.path.basename(art2["txt_dated"]).startswith("bad_label_"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_mesh(core, workdir):
    fixture = json.load(open(os.path.join(workdir, "k1os_diag_fixture_mesh.json"), encoding="utf-8"))
    mesh_raw = fixture["bed_mesh"]
    limits = fixture["toolhead"]

    mesh = core.analyze_mesh(mesh_raw, axis_limits=limits)
    points = [z for row in mesh_raw["probed_matrix"] for z in row]
    mean = sum(points) / len(points)
    var = sum((z - mean) ** 2 for z in points) / len(points)
    check("mesh: available and ok", mesh["available"] and mesh["status"] == "ok", mesh.get("warnings"))
    check("mesh: 5x5 probed", (mesh["rows"], mesh["cols"], mesh["points"]) == (5, 5, 25))
    check("mesh: mean matches", abs(mesh["mean"] - mean) < 1e-9)
    check("mesh: variance matches", abs(mesh["variance"] - var) < 1e-9)
    check("mesh: range max-min", abs(mesh["range"] - (max(points) - min(points))) < 1e-9)
    check("mesh: stdev sqrt(var)", abs(mesh["stdev"] - var ** 0.5) < 1e-9)
    check("mesh: profile matches saved", mesh["profile_match"] is True)
    check("mesh: no warnings", mesh["warnings"] == [], mesh["warnings"])
    check("mesh: high spots none at threshold", mesh["high_spots"] == [])
    check("mesh: text contains stats", "Points: 5x5" in mesh["text"] and "range 0.130" in mesh["text"], mesh["text"])
    check("mesh: advice present", any("CX_PRINT_LEVELING_CALIBRATION" in a or "Profile age" in a
                                      for a in mesh["advice"]), mesh["advice"])

    # High corner on the last row, first column -> X at mesh_min, Y at mesh_max.
    bad_raw = copy.deepcopy(mesh_raw)
    bad_raw["probed_matrix"][4][0] = 0.60
    bad = core.analyze_mesh(bad_raw, axis_limits=limits)
    check("mesh: high spot warns", bad["status"] == "warn" and any("range" in w for w in bad["warnings"]),
          bad["warnings"])
    check("mesh: high spot listed", bool(bad["high_spots"]) and bad["high_spots"][0]["x"] == 5.0
          and bad["high_spots"][0]["y"] == 215.0, bad["high_spots"])
    check("mesh: deviation warning", any("deviates" in w for w in bad["warnings"]), bad["warnings"])
    check("mesh: adjacent warning", any("Neighbouring" in w for w in bad["warnings"]), bad["warnings"])
    check("mesh: active differs from saved profile", bad["profile_match"] is False
          and any("differs from saved profile" in w for w in bad["warnings"]), bad["warnings"])
    check("mesh: bad text lists warning", "WARNING:" in bad["text"] and "High spots" in bad["text"])

    # Threshold overrides.
    strict = core.analyze_mesh(mesh_raw, thresholds={"warn_range": 0.05})
    check("mesh: custom warn_range", strict["status"] == "warn", strict["warnings"])

    # No mesh active.
    empty_raw = {"profile_name": "", "mesh_min": [0, 0], "mesh_max": [0, 0],
                 "probed_matrix": [[]], "mesh_matrix": [[]], "profiles": {}}
    none = core.analyze_mesh(empty_raw)
    check("mesh: no active mesh", none["status"] == "no_mesh" and none["available"] is False
          and any("No bed mesh" in w for w in none["warnings"]), none["warnings"])
    check("mesh: no mesh advice", any("BED_MESH_CALIBRATE" in a or "CX_PRINT_LEVELING_CALIBRATION" in a
                                      for a in none["advice"]), none["advice"])
    missing = core.analyze_mesh({})
    check("mesh: not configured handled", missing["status"] == "no_mesh" and missing["warnings"])

    # Active mesh without a saved profile name.
    unsaved_raw = copy.deepcopy(mesh_raw)
    unsaved_raw["profile_name"] = ""
    unsaved = core.analyze_mesh(unsaved_raw)
    check("mesh: unsaved mesh warns", unsaved["status"] == "warn" and unsaved["profile_match"] is False
          and any("no saved profile" in w for w in unsaved["warnings"]), unsaved["warnings"])

    # Saved profile differs from the active probed matrix.
    changed = copy.deepcopy(mesh_raw)
    changed["probed_matrix"][0][0] += 0.02
    mismatch = core.analyze_mesh(changed)
    check("mesh: profile mismatch warns", mismatch["profile_match"] is False
          and any("differs from saved profile" in w for w in mismatch["warnings"]), mismatch["warnings"])

    # Saved profile exists but no mesh loaded.
    unloaded_raw = {"profile_name": "", "mesh_min": [0, 0], "mesh_max": [0, 0],
                    "probed_matrix": [[]], "mesh_matrix": [[]],
                    "profiles": {"default": {"points": mesh_raw["probed_matrix"]}}}
    unloaded = core.analyze_mesh(unloaded_raw)
    check("mesh: saved profile not loaded", any("none is loaded" in w for w in unloaded["warnings"])
          and any("BED_MESH_PROFILE LOAD=default" in a for a in unloaded["advice"]), unloaded)

    # Bounds beyond travel.
    far = copy.deepcopy(mesh_raw)
    far["mesh_max"] = [300.0, 215.0]
    far_mesh = core.analyze_mesh(far, axis_limits=limits)
    check("mesh: bounds beyond travel warn", any("exceed the axis maximum" in w for w in far_mesh["warnings"]),
          far_mesh["warnings"])


def test_status(core, workdir):
    fixture = json.load(open(os.path.join(workdir, "k1os_diag_fixture_status.json"), encoding="utf-8"))
    errors = core.extract_error_lines(fixture["gcode_store"])
    check("errors: extracted from gcode store",
          errors == ["Heater extruder not heating at expected rate"], errors)
    summary = core.build_status(
        fixture["status"], object_list=fixture["objects"], info=fixture["info"],
        kernel="7.3.10", recent_errors=errors, output_dir="/usr/data/k1os/diagnostics")
    check("status: klipper state ready", summary["klipper"]["state"] == "ready")
    check("status: kernel recorded", summary["system"]["kernel"] == "7.3.10")
    check("status: three MCUs", set(summary["mcus"]) == {"main", "nozzle", "leveling"}, summary["mcus"])
    check("status: MCU versions", summary["mcus"]["main"]["version"] == "mcu0_224_000"
          and summary["mcus"]["leveling"]["retransmit"] == 2)
    temps = summary["temperatures"]
    check("status: temps parsed", abs(temps["nozzle"]["current"] - 31.8) < 0.01
          and abs(temps["bed"]["current"] - 32.4) < 0.01
          and abs(temps["chamber"]["current"] - 29.5) < 0.01
          and abs(temps["mcu"]["current"] - 41.25) < 0.01, temps)
    tx = summary["tmc"]["stepper_x"]
    check("status: TMC standstill flags not attention",
          tx["ok"] is True and tx["attention"] == [] and "ola" in tx["standstill"], tx)
    check("status: TMC run current", abs(tx["run_current"] - 0.8) < 1e-6)
    shaper = summary["input_shaper"]
    check("status: input shaper", shaper["x"]["type"] == "ei" and abs(shaper["x"]["freq"] - 42.2) < 0.01
          and shaper["y"]["type"] == "mzv" and abs(shaper["y"]["freq"] - 53.2) < 0.01, shaper)
    check("status: ADXL present from configfile sections (not object list)",
          summary["adxl"]["present"] is True and summary["adxl"]["resonance_tester"] is True
          and "adxl345" not in fixture["objects"] and summary["adxl"]["is_active"] is None,
          summary["adxl"])
    check("status: mesh analysed", summary["bed_mesh"]["available"] is True
          and summary["bed_mesh"]["status"] == "ok")
    check("status: load cell", summary["load_cell"]["is_calibrated"] is True
          and abs(summary["load_cell"]["counts_per_gram"] - 116.7) < 0.01)
    caps = summary["capabilities"]
    check("status: capabilities reflect zklippy",
          caps.get("resonance_tester") is True and caps.get("phase_correction") is True
          and caps.get("axis_twist_compensation") is False
          and caps.get("skew_correction") is False, caps)
    check("status: recent errors included",
          any("Heater extruder" in e for e in summary["errors"]), summary["errors"])
    check("status: retx 2 not a warning", summary["warnings"] == [], summary["warnings"])
    text = summary["text"]
    for needle in ("Datel OS diagnostics: Klipper ready", "Temps:", "MCUs:", "TMC:", "Input shaper: X ei @ 42.2 Hz",
                   "Accelerometer: ADXL345 present", "Bed mesh: profile \"default\"", "Load cell probe:",
                   "ERROR: Heater extruder", "axis_twist_compensation unavailable"):
        check("status text: " + needle[:32], needle in text, text)

    # zklippy at standby: live input_shaper fields are null and no mesh is
    # loaded, while configfile has the saved shaper and profiles has the
    # saved default mesh.  These are not warnings on a healthy idle printer.
    idle_raw = copy.deepcopy(fixture["status"])
    idle_raw["input_shaper"] = {key: None for key in idle_raw["input_shaper"]}
    idle_raw["configfile"]["config"]["input_shaper"].update({
        "shaper_type_y": "mzv", "shaper_freq_y": "55.6"})
    idle_raw["configfile"]["config"]["load_cell_probe"]["trigger_force"] = "160"
    idle_raw["load_cell_probe"].pop("trigger_force", None)
    idle_raw["bed_mesh"] = {
        "profile_name": "", "mesh_min": [0.0, 0.0], "mesh_max": [0.0, 0.0],
        "probed_matrix": [[]], "mesh_matrix": [[]],
        "profiles": {"default": {
            "points": fixture["status"]["bed_mesh"]["probed_matrix"],
            "mesh_params": {"min_x": 5.0, "max_x": 215.0,
                            "min_y": 5.0, "max_y": 215.0}}},
    }
    idle = core.build_status(idle_raw, object_list=fixture["objects"],
                             info=fixture["info"], kernel="7.3.10")
    check("status idle: no warnings", idle["warnings"] == [], idle["warnings"])
    check("status idle: shaper from configfile",
          idle["input_shaper"]["x"]["type"] == "ei"
          and abs(idle["input_shaper"]["x"]["freq"] - 42.2) < 0.01
          and idle["input_shaper"]["y"]["type"] == "mzv"
          and abs(idle["input_shaper"]["y"]["freq"] - 55.6) < 0.01,
          idle["input_shaper"])
    check("status idle: saved mesh fallback",
          idle["bed_mesh"]["available"] is True
          and idle["bed_mesh"].get("saved_profile") == "default"
          and idle["bed_mesh"].get("loaded") is False
          and idle["bed_mesh"]["status"] == "ok", idle["bed_mesh"])
    check("status idle: text marks saved mesh",
          'profile "default" (saved; not loaded)' in idle["text"], idle["text"])
    check("status idle: load cell trigger from configfile",
          idle["load_cell"].get("trigger_force") == 160.0, idle["load_cell"])

    # Warning variants.
    raw2 = copy.deepcopy(fixture["status"])
    raw2["tmc2209 stepper_z"]["drv_status"] = {"cs_actual": 16, "stst": 0, "otpw": 1}
    raw2["input_shaper"]["shaper_freq_y"] = 0.0
    raw2["print_stats"]["state"] = "error"
    raw2["print_stats"]["message"] = "Heater extruder not heating"
    raw2["mcu"]["last_stats"]["bytes_invalid"] = 5
    raw2["mcu nozzle_mcu"]["last_stats"]["bytes_retransmit"] = 42
    raw2["webhooks"]["state"] = "shutdown"
    raw2["webhooks"]["state_message"] = "MCU 'mcu' shutdown: Timer too close"
    raw2.pop("configfile", None)
    s2 = core.build_status(raw2, object_list=[o for o in fixture["objects"] if o != "adxl345"],
                           info={}, kernel="7.3.10")
    joined_w = " | ".join(s2["warnings"])
    joined_e = " | ".join(s2["errors"])
    check("status warn: TMC attention", "TMC stepper_z reports attention flags: otpw" in joined_w, joined_w)
    check("status warn: shaper disabled", "Input shaper Y is disabled" in joined_w, joined_w)
    check("status warn: ADXL missing", "ADXL345/resonance_tester not available" in joined_w, joined_w)
    check("status warn: print error", "Last print ended in error" in joined_w, joined_w)
    check("status warn: retx threshold", "42 retransmitted bytes" in joined_w, joined_w)
    check("status error: shutdown state", "Klipper state is shutdown" in joined_e, joined_e)
    check("status error: invalid bytes", "5 invalid bytes" in joined_e, joined_e)
    check("status warn: no adxl capability", s2["capabilities"].get("adxl345") is False)

    # Status when Klipper is down but info still answers.
    down = core.build_status({}, object_list=[], info={"state": "shutdown", "state_message": "MCU shutdown"})
    check("status down: shutdown reported", down["klipper"]["state"] == "shutdown"
          and any("MCU shutdown" in e for e in down["errors"]), down["errors"])
    check("status down: no mesh warning", any("Bed mesh" in w for w in down["warnings"]))

    # Latest resonance report integration.
    res_fake = {
        "generated_utc": "2026-12-26T10:00:00Z",
        "band_hz": [5.0, 150.0],
        "groups": [{"axis": "X", "dominant_hz": 38.0,
                    "shaper_candidates": {"mzv": 38.0, "zv": 38.0}}],
        "comparison": None,
        "artifacts": {"txt_latest": "/usr/data/k1os/diagnostics/resonance_latest.txt"},
    }
    s3 = core.build_status(fixture["status"], object_list=fixture["objects"], info=fixture["info"],
                           latest_resonance=res_fake)
    check("status: last resonance included", s3["last_resonance"]["groups"][0]["dominant_hz"] == 38.0
          and "Last resonance report: 2026-12-26T10:00:00Z - X dominant 38.0 Hz" in s3["text"], s3["text"])
    return fixture


def test_cli(workdir, fixture, raw_path):
    cli = os.path.join(workdir, "k1os-diag")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("K1OS_MOONRAKER_URL", None)
    env.pop("K1OS_DIAG_LIB", None)

    def run(args, timeout=30):
        proc = subprocess.run([sys.executable, cli] + args, capture_output=True, text=True,
                              timeout=timeout, env=env, cwd=tempfile.gettempdir())
        return proc.returncode, proc.stdout, proc.stderr

    code, out, err = run(["--help"])
    check("cli: --help exit 0", code == 0 and "status" in out and "mesh" in out
          and "analyze" in out and "resonance" in out, (code, out, err))
    for sub in ("status", "mesh", "analyze", "resonance"):
        code, out, err = run([sub, "--help"])
        check("cli: %s --help" % sub, code == 0 and "--api-url" in out, (code, err))
    code, out, err = run([])
    check("cli: no command prints usage and fails", code == 2 and "usage" in out.lower(), (code, err))

    x_path = os.path.join(workdir, "k1os_diag_fixture_resonances_x.csv")
    y_path = os.path.join(workdir, "k1os_diag_fixture_resonances_y.csv")
    bad_path = os.path.join(workdir, "k1os_diag_fixture_malformed.csv")
    tmp = tempfile.mkdtemp(prefix="k1os-diag-cli-")
    server = FakeMoonraker(fixture)
    try:
        code, out, err = run(["analyze", x_path, y_path])
        check("cli analyze: text output", code == 0 and "X: dominant peak 38.0 Hz" in out
              and "X vs Y" in out, (code, out, err))
        outdir = os.path.join(tmp, "reports")
        code, out, err = run(["analyze", x_path, y_path, "--output", outdir])
        check("cli analyze: --output creates files", code == 0 and os.path.isfile(
            os.path.join(outdir, "resonance_latest.svg")) and "Reports:" in out, (code, out, err))
        code, out, err = run(["analyze", raw_path, "--json"])
        try:
            parsed = json.loads(out)
        except ValueError:
            parsed = None
        check("cli analyze: raw --json", code == 0 and parsed and parsed["groups"][0]["dominant_hz"] == 42.0,
              (code, out[:300], err))
        code, out, err = run(["analyze", bad_path])
        check("cli analyze: malformed rejected", code == 2 and "invalid number" in err
              and "Traceback" not in err, (code, out, err))
        code, out, err = run(["analyze", os.path.join(tmp, "missing.csv")])
        check("cli analyze: missing file", code == 2 and "no such file" in err, (code, err))

        # Fake Moonraker HTTP server.
        code, out, err = run(["--api-url", server.url, "status", "--json"])
        try:
            st = json.loads(out)
        except ValueError:
            st = None
        check("cli status: --json via HTTP", code == 0 and st and st["klipper"]["state"] == "ready"
              and st["bed_mesh"]["available"] is True and st["adxl"]["present"] is True
              and any("Heater extruder" in e for e in st["errors"]), (code, out[:400], err))
        code, out, err = run(["status", "--api-url", server.url])
        check("cli status: human output", code == 0 and "Datel OS diagnostics: Klipper ready" in out
              and "Bed mesh: profile" in out and "TMC:" in out, (code, out[:400], err))
        code, out, err = run(["--api-url", server.url, "mesh", "--json"])
        try:
            mj = json.loads(out)
        except ValueError:
            mj = None
        check("cli mesh: --json via HTTP", code == 0 and mj and mj["status"] == "ok"
              and mj["points"] == 25, (code, out[:300], err))
        code, out, err = run(["--api-url", server.url, "mesh", "--warn-range", "0.05"])
        check("cli mesh: warn-range override", code == 0 and "[WARN]" in out and "WARNING:" in out,
              (code, out[:400], err))

        # resonance preview / consent / preflight.
        before = len(server.posts)
        code, out, err = run(["--api-url", server.url, "resonance", "--axis", "X"])
        check("cli resonance: preview refuses without --yes", code == 3 and "Refusing" in out
              and "TEST_RESONANCES AXIS=X" in out and len(server.posts) == before, (code, out, err))
        server.print_state = "printing"
        code, out, err = run(["--api-url", server.url, "resonance", "--axis", "X", "--yes"])
        check("cli resonance: refuses while printing", code == 1 and "Printer is printing" in out
              and len(server.posts) == before, (code, out, err))
        server.print_state = "standby"
        server.homed_axes = "xy"
        code, out, err = run(["--api-url", server.url, "resonance", "--axis", "X", "--yes"])
        check("cli resonance: refuses when not homed", code == 1 and "not homed" in out
              and len(server.posts) == before, (code, out, err))
        server.homed_axes = "xyz"
        server.status_override["configfile"] = {"config": {"printer": {"kinematics": "corexy"}}}
        code, out, err = run(["--api-url", server.url, "resonance", "--axis", "X", "--yes"])
        check("cli resonance: refuses without ADXL", code == 1 and "ADXL345/resonance_tester" in out
              and len(server.posts) == before, (code, out, err))
        server.status_override.pop("configfile", None)
        server.gcode_help = {"G28": "Home"}
        code, out, err = run(["--api-url", server.url, "resonance", "--axis", "X", "--yes"])
        check("cli resonance: refuses when TEST_RESONANCES is missing from command list",
              code == 1 and "TEST_RESONANCES command is not available" in out
              and len(server.posts) == before, (code, out, err))
        server.gcode_help = {"TEST_RESONANCES": "Runs the resonance test",
                             "SHAPER_CALIBRATE": "Similar to TEST_RESONANCES"}

        # consent accepted -> fake job done.
        server.resonance_polls = 0
        code, out, err = run(["--api-url", server.url, "resonance", "--axis", "X", "--yes",
                              "--poll", "0.05", "--wait", "10"])
        check("cli resonance: post confirm payload",
              len(server.posts) == 1 and server.posts[0].get("confirm") is True
              and server.posts[0].get("axes") == ["x"], server.posts)
        check("cli resonance: job text printed", code == 0 and "FAKE RESULT TEXT" in out
              and "Reports:" in out, (code, out, err))
        server.resonance_polls = 0
        code, out, err = run(["--api-url", server.url, "resonance", "--axis", "X", "--yes",
                              "--poll", "0.05", "--wait", "10", "--json"])
        try:
            jj = json.loads(out)
        except ValueError:
            jj = None
        check("cli resonance: --json clean stdout", code == 0 and jj and jj["state"] == "done",
              (code, out[:300], err))
        code, out, err = run(["--api-url", "http://127.0.0.1:1", "status"])
        check("cli: unreachable Moonraker error", code == 1 and "cannot reach moonraker" in err.lower(),
              (code, out, err))
    finally:
        server.close()
        shutil.rmtree(tmp, ignore_errors=True)


def test_component(core, workdir, fixture):
    tmp = tempfile.mkdtemp(prefix="k1os-diag-comp-")
    try:
        comp = load_module("k1os_diagnostics", os.path.join(workdir, "k1os_diagnostics.py"))
        srv = FakeComponentServer(fixture)
        klippy = FakeKlippyAPIs(fixture, tmp)
        srv.klippy = klippy
        resonance_dir = os.path.join(tmp, "tmp")
        out_dir = os.path.join(tmp, "out")
        os.makedirs(resonance_dir)
        cfg = FakeConfig(srv, {"output_dir": out_dir, "resonance_dirs": resonance_dir})
        c = comp.load_component(cfg)
        check("component: endpoints registered", set(srv.endpoints) == {
            "/server/k1os/diagnostics/status", "/server/k1os/diagnostics/mesh",
            "/server/k1os/diagnostics/resonance", "/server/k1os/diagnostics/resonance/status"}, set(srv.endpoints))
        check("component: remote methods registered",
              set(srv.methods) == {"k1os_diag_status", "k1os_diag_mesh"}, set(srv.methods))
        check("component: parse_axes defaults", comp.parse_axes(None) == ["x", "y"])
        check("component: parse_axes X,Y", comp.parse_axes("X,Y") == ["x", "y"])
        check("component: parse_axes diagonals", comp.parse_axes("1,1;1,-1") == ["1,1", "1,-1"])
        check("component: parse_axes list", comp.parse_axes(["X", "1,-1"]) == ["x", "1,-1"])
        for bad in ("z", "0,0", "2,1", "1,2,3"):
            try:
                comp.parse_axes(bad)
                check("component: reject axis %s" % bad, False)
            except core.DiagError:
                check("component: reject axis %s" % bad, True)

        async def run_async():
            # status / mesh endpoints + remote methods.
            st = await srv.endpoints["/server/k1os/diagnostics/status"][1](None)
            check("component: status endpoint", st["klipper"]["state"] == "ready"
                  and st["adxl"]["present"] is True and "Datel OS diagnostics" in st["text"])
            ms = await srv.endpoints["/server/k1os/diagnostics/mesh"][1](None)
            check("component: mesh endpoint", ms["status"] == "ok" and ms["points"] == 25 and "text" in ms)
            klippy.gcode.clear()
            await srv.methods["k1os_diag_status"]()
            responds = [g for g in klippy.gcode if g.startswith("RESPOND ")]
            check("component: DIAG_STATUS prints RESPOND lines", len(responds) >= 5
                  and any("Datel OS diagnostics" in g for g in responds), responds[:3])
            klippy.gcode.clear()
            await srv.methods["k1os_diag_mesh"]()
            responds = [g for g in klippy.gcode if g.startswith("RESPOND ")]
            check("component: DIAG_MESH prints RESPOND lines", len(responds) >= 5
                  and any("Datel OS bed mesh" in g for g in responds), responds[:3])
            check("component: gcode string sanitised",
                  comp._gcode_str('a"b\nc') == "a b c")

            # Event error tracking.
            srv.emit("server:gcode_response", "!! Heater extruder error")
            check("component: recent error captured",
                  any("Heater extruder error" in e for e in c._recent_errors), list(c._recent_errors))
            srv.emit("server:gcode_response", "// normal line")

            # POST consent & validation.
            class Req:
                def __init__(self, args):
                    self.args = args

                def get_args(self):
                    return self.args

            async def expect_err(name, args, code):
                try:
                    await srv.endpoints["/server/k1os/diagnostics/resonance"][1](Req(args))
                    check(name, False, "no error raised")
                except FakeError as exc:
                    check(name, exc.code == code, (exc.code, exc.message))

            before = len(klippy.gcode)
            await expect_err("component: POST without confirm rejected", {"axes": ["x"]}, 400)
            await expect_err("component: bad name rejected", {"confirm": True, "name": "bad name!"}, 400)
            await expect_err("component: bad axis rejected", {"confirm": True, "axes": ["z"]}, 400)
            await expect_err("component: calibrate custom axis rejected",
                             {"confirm": True, "calibrate": True, "axes": ["1,1"]}, 400)
            await expect_err("component: calibrate point rejected",
                             {"confirm": True, "calibrate": True, "axes": ["x"], "point": "110,110,10"}, 400)
            check("component: nothing ran on rejected requests", len(klippy.gcode) == before)
            klippy.print_state = "printing"
            await expect_err("component: POST while printing rejected", {"confirm": True, "axes": ["x"], "name": "busy1"}, 409)
            klippy.print_state = "paused"
            await expect_err("component: POST while paused rejected", {"confirm": True, "axes": ["x"], "name": "busy2"}, 409)
            klippy.print_state = "standby"
            klippy.homed_axes = "xy"
            await expect_err("component: POST not homed rejected", {"confirm": True, "axes": ["x"], "name": "nohome"}, 409)
            klippy.homed_axes = "xyz"
            klippy.webhooks_state = "shutdown"
            await expect_err("component: POST Klipper not ready rejected", {"confirm": True, "axes": ["x"], "name": "down1"}, 409)
            klippy.webhooks_state = "ready"
            saved_cfgfile = klippy.fixture_state["configfile"]
            klippy.fixture_state["configfile"] = {"config": {"printer": {"kinematics": "corexy"}}}
            await expect_err("component: POST without ADXL rejected", {"confirm": True, "axes": ["x"], "name": "noadxl"}, 409)
            klippy.fixture_state["configfile"] = saved_cfgfile

            # Successful run of both axes with synthetic CSVs.
            x_src = os.path.join(workdir, "k1os_diag_fixture_resonances_x.csv")
            y_src = os.path.join(workdir, "k1os_diag_fixture_resonances_y.csv")

            def handler(script):
                if script.startswith("TEST_RESONANCES AXIS=X "):
                    name = script.split("NAME=")[1].split()[0]
                    path = os.path.join(resonance_dir, "resonances_x_%s.csv" % name)
                    shutil.copyfile(x_src, path)
                    srv.emit("server:gcode_response", "// Resonances data written to %s file" % path)
                elif script.startswith("TEST_RESONANCES AXIS=Y "):
                    name = script.split("NAME=")[1].split()[0]
                    path = os.path.join(resonance_dir, "resonances_y_%s.csv" % name)
                    shutil.copyfile(y_src, path)
                    srv.emit("server:gcode_response", "// Resonances data written to %s file" % path)

            klippy.gcode.clear()
            klippy.run_handler = handler
            started = await srv.endpoints["/server/k1os/diagnostics/resonance"][1](
                Req({"confirm": True, "axes": ["X", "Y"]}))
            check("component: job started", started.get("started") is True
                  and started["job"]["state"] == "running", started)
            # A second request while running is refused.
            await expect_err("component: second job rejected while running",
                             {"confirm": True, "axes": ["x"], "name": "second"}, 409)
            await c._job_task
            status = await srv.endpoints["/server/k1os/diagnostics/resonance/status"][1](None)
            job = status["job"]
            check("component: job done", job["state"] == "done" and job["error"] is None,
                  (job.get("state"), job.get("error"), job.get("log")))
            check("component: analysis ran off the event loop",
                  srv.event_loop.thread_calls >= 1, srv.event_loop.thread_calls)
            tests = [g for g in klippy.gcode if g.startswith("TEST_RESONANCES")]
            check("component: TEST_RESONANCES commands for X and Y",
                  len(tests) == 2 and tests[0].startswith("TEST_RESONANCES AXIS=X NAME=k1os_")
                  and tests[1].startswith("TEST_RESONANCES AXIS=Y NAME=k1os_"), tests)
            check("component: report artifacts written",
                  all(os.path.isfile(p) for p in (job["reports"] or {}).values()), job.get("reports"))
            with open(job["reports"]["json_dated"], "r", encoding="utf-8") as handle:
                report = json.load(handle)
            check("component: report has X/Y groups and comparison",
                  len(report["groups"]) == 2 and report["comparison"]["pair"] == ["X", "Y"])
            latest = core.read_latest_report(out_dir)
            check("component: latest report discoverable", latest and len(latest["groups"]) == 2)
            check("component: job text present", "X vs Y" in (job.get("text") or ""), job.get("text"))
            check("component: job log captured", any("klipper: // Resonances data" in line
                                                     for line in job.get("log", [])), job.get("log"))

            # Status now includes the last resonance report.
            st2 = await srv.endpoints["/server/k1os/diagnostics/status"][1](None)
            check("component: status shows last resonance",
                  st2["last_resonance"] and len(st2["last_resonance"]["groups"]) == 2
                  and "Last resonance report:" in st2["text"], st2.get("last_resonance"))

            # SHAPER_CALIBRATE mode with a custom name and one axis.
            def handler_cal(script):
                if script.startswith("SHAPER_CALIBRATE AXIS=X NAME=mycal"):
                    path = os.path.join(resonance_dir, "calibration_data_x_mycal.csv")
                    shutil.copyfile(x_src, path)

            klippy.run_handler = handler_cal
            klippy.gcode.clear()
            res = await srv.endpoints["/server/k1os/diagnostics/resonance"][1](
                Req({"confirm": True, "axes": ["x"], "calibrate": True, "name": "mycal", "max_freq": 120}))
            await c._job_task
            job2 = (await srv.endpoints["/server/k1os/diagnostics/resonance/status"][1](None))["job"]
            check("component: calibrate mode runs SHAPER_CALIBRATE",
                  any(g.startswith("SHAPER_CALIBRATE AXIS=X NAME=mycal") for g in klippy.gcode), klippy.gcode)
            check("component: calibrate mode done", job2["state"] == "done" and job2["mode"] == "shaper_calibrate"
                  and job2["reports"]["svg_dated"].endswith(".svg"), (job2.get("state"), job2.get("error")))
            check("component: custom axis-name suffix", "mycal" in (job2["files"][0]["file"] if job2["files"] else ""))

            # Failure: no CSV produced.
            opened = []

            def handler_nocsv(script):
                opened.append(script)
                srv.emit("server:gcode_response", "// something unrelated")

            klippy.run_handler = handler_nocsv
            await srv.endpoints["/server/k1os/diagnostics/resonance"][1](
                Req({"confirm": True, "axes": ["x"], "name": "nocsv"}))
            await c._job_task
            job3 = (await srv.endpoints["/server/k1os/diagnostics/resonance/status"][1](None))["job"]
            check("component: missing CSV gives clear error", job3["state"] == "error"
                  and "No CSV file found" in (job3.get("error") or "")
                  and resonance_dir in (job3.get("error") or ""), job3.get("error"))

            # Failure: Klipper rejects the command.
            def handler_raise(script):
                raise RuntimeError("Must home axis first")

            klippy.run_handler = handler_raise
            await srv.endpoints["/server/k1os/diagnostics/resonance"][1](
                Req({"confirm": True, "axes": ["x"], "name": "raise"}))
            await c._job_task
            job4 = (await srv.endpoints["/server/k1os/diagnostics/resonance/status"][1](None))["job"]
            check("component: run_gcode failure reported", job4["state"] == "error"
                  and "Must home axis first" in (job4.get("error") or ""), job4.get("error"))

            # Fallback: no "Resonances data written" line but a fresh file in the dir.
            def handler_nomsg(script):
                name = script.split("NAME=")[1].split()[0]
                path = os.path.join(resonance_dir, "resonances_x_%s.csv" % name)
                shutil.copyfile(x_src, path)

            klippy.run_handler = handler_nomsg
            await srv.endpoints["/server/k1os/diagnostics/resonance"][1](
                Req({"confirm": True, "axes": ["x"], "name": "nomsg"}))
            await c._job_task
            job5 = (await srv.endpoints["/server/k1os/diagnostics/resonance/status"][1](None))["job"]
            check("component: fallback finds CSV by NAME", job5["state"] == "done",
                  (job5.get("state"), job5.get("error")))

            # Remote method when Klipper is down logs instead of raising.
            def handler_resp_fail(script):
                if script.startswith("RESPOND "):
                    raise RuntimeError("Klipper not ready")

            klippy.run_handler = handler_resp_fail
            klippy.webhooks_state = "shutdown"
            await srv.methods["k1os_diag_status"]()
            check("component: remote status tolerates Klipper down", True)
            klippy.webhooks_state = "ready"

        async def run_disabled():
            srv2 = FakeComponentServer(fixture)
            srv2.klippy = FakeKlippyAPIs(fixture, tmp)
            c2 = comp.load_component(FakeConfig(srv2, {
                "output_dir": os.path.join(tmp, "out2"), "resonance_dirs": resonance_dir,
                "enabled": False}))

            class Req:
                def __init__(self, args):
                    self.args = args

                def get_args(self):
                    return self.args

            try:
                await srv2.endpoints["/server/k1os/diagnostics/resonance"][1](
                    Req({"confirm": True, "axes": ["x"], "name": "disabled"}))
                check("component: enabled=false refuses resonance", False, "no error")
            except FakeError as exc:
                check("component: enabled=false refuses resonance", exc.code == 503, (exc.code, exc.message))
            check("component: disabled refuses before running gcode",
                  not srv2.klippy.gcode)

        asyncio.run(run_async())
        asyncio.run(run_disabled())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_compile(workdir):
    tmp = tempfile.mkdtemp(prefix="k1os-diag-pyc-")
    try:
        for name in ("k1os_diag_core.py", "k1os_diagnostics.py", "k1os-diag", "k1os_diag_test.py"):
            path = os.path.join(workdir, name)
            target = os.path.join(tmp, name.replace("-", "_") + "c")
            try:
                py_compile.compile(path, cfile=target, doraise=True)
                check("compile: " + name, True)
            except py_compile.PyCompileError as exc:
                check("compile: " + name, False, exc)
        cfg = open(os.path.join(workdir, "diagnostics.cfg"), encoding="utf-8").read()
        check("cfg: DIAG_STATUS macro", "[gcode_macro DIAG_STATUS]" in cfg
              and 'action_call_remote_method("k1os_diag_status")' in cfg)
        check("cfg: DIAG_MESH macro", "[gcode_macro DIAG_MESH]" in cfg
              and 'action_call_remote_method("k1os_diag_mesh")' in cfg)
        import re as _re
        macros = sorted(_re.findall(r"^\[gcode_macro ([^\]]+)\]", cfg, _re.M))
        check("cfg: only DIAG_STATUS and DIAG_MESH macros", macros == ["DIAG_MESH", "DIAG_STATUS"], macros)
        conf = open(os.path.join(workdir, "k1os-diagnostics-moonraker.conf"), encoding="utf-8").read()
        check("conf: section header", conf.splitlines()[0].startswith("#")
              and "\n[k1os_diagnostics]\n" in conf)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    workdir = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    for name in ("k1os_diag_core.py", "k1os_diagnostics.py", "k1os-diag",
                 "k1os_diag_fixture_resonances_x.csv", "k1os_diag_fixture_status.json"):
        if not os.path.isfile(os.path.join(workdir, name)):
            print("missing %s in %s" % (name, workdir))
            return 2
    core = load_module("k1os_diag_core", os.path.join(workdir, "k1os_diag_core.py"))
    raw_tmp = tempfile.mkdtemp(prefix="k1os-diag-raw-")
    try:
        raw_path = make_raw_fixture(raw_tmp)
        res, plot = test_analyzer(core, workdir, raw_path)
        test_report(core, workdir, res, plot)
        test_mesh(core, workdir)
        fixture = test_status(core, workdir)
        test_compile(workdir)
        test_cli(workdir, fixture, raw_path)
        test_component(core, workdir, fixture)
    finally:
        shutil.rmtree(raw_tmp, ignore_errors=True)
    print("\nk1os_diagnostics tests: %d passed, %d failed" % (PASS, FAIL))
    if FAILURES:
        print("failed: " + ", ".join(FAILURES))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
