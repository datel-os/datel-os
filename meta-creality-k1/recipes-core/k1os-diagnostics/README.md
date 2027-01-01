# k1os-diagnostics: mechanical and vibration diagnostics for Datel OS

Self-contained diagnostics for the Creality K1C running Datel OS OS with the
**zklippy** host (Kalico's Klipper host ported to Zig), which does not load
Python Klipper extras and does not ship numpy or matplotlib. Everything here
uses the Python standard library only.

| Piece | What it does |
|---|---|
| `k1os_diagnostics.py` | Moonraker component: status/mesh summaries for macros and HTTP, consent-gated `TEST_RESONANCES` job runner |
| `k1os_diag_core.py` | Pure-Python core: resonance CSV parsers, FFT/Welch PSD, peak/belt analysis, SVG graph, bed mesh analysis, status summary (also used by the CLI) |
| `k1os-diag` | CLI: `status`, `mesh`, `analyze`, `resonance` (works offline for `analyze`) |
| `diagnostics.cfg` | Klipper macros `DIAG_STATUS` and `DIAG_MESH` (console output only, no motion) |
| `k1os-diagnostics-moonraker.conf` | Moonraker config fragment: `[k1os_diagnostics]` |
| `diagnostics_axis_twist.cfg.example` | Reference only, **not loadable on current zklippy** (see below) |
| `k1os_diag_test.py`, `k1os_diag_fixture_*` | Host-side tests and synthetic fixtures (run by the recipe's `do_compile`) |

MIT License, part of Datel OS. The CSV column layouts and shaper frequency
ratios were derived from Kalico/Klipper's `shaper_calibrate.py` /
`resonance_tester.py` (GPL-3.0, Dmitry Butyugin); no code was copied.

## Install paths (recipe `k1os-diagnostics.bb`)

| Source (`files/`) | Installed path | Mode |
|---|---|---|
| `k1os_diagnostics.py` | `/usr/share/moonraker/moonraker/components/k1os_diagnostics.py` | 0644 |
| `k1os_diag_core.py` | `/usr/share/moonraker/moonraker/components/k1os_diag_core.py` | 0644 |
| `k1os-diag` | `/usr/bin/k1os-diag` | **0755** |
| `diagnostics.cfg` | `/usr/share/k1os/diagnostics.cfg` | 0644 |
| `k1os-diagnostics-moonraker.conf` | `/etc/k1os/moonraker.d/k1os-diagnostics.conf` | 0644 |
| `diagnostics_axis_twist.cfg.example` | `/usr/share/doc/k1os-diagnostics/diagnostics_axis_twist.cfg.example` | 0644 |
| `README.md` | `/usr/share/doc/k1os-diagnostics/README.md` | 0644 |

Integration for the orchestrator (outside this recipe's write scope):

* Klipper: add `[include /usr/share/k1os/diagnostics.cfg]` (or a
  `[include /usr/share/k1os/diagnostics*.cfg]` wildcard) to `k1os_kalico.cfg`
  or the printer config, like the buzzer/metrics includes. The `.cfg.example`
  file is intentionally under `/usr/share/doc`, not `/usr/share/k1os`, so no
  wildcard can pick it up.
* Moonraker: `/etc/k1os/moonraker.d/k1os-diagnostics.conf` is appended once to
  `moonraker.conf` by `k1os-datadir-setup` (section `[k1os_diagnostics]`). For
  a rootfs overlay on an existing config, append the fragment or rerun the
  setup script logic. The component loads with the new section; restart
  Moonraker afterwards.
* Overlay manifest hint (`tools/rootfs-overlay.py` auto mode only marks
  `.py`/`.sh` executable, so give the CLI an explicit mode):
  `file|.../files/k1os-diag|/usr/bin/k1os-diag|0755` and `file` entries with
  `0644` for the Python library, component, cfg and conf fragment.
* Reports directory `/usr/data/k1os/diagnostics` is created on demand (under
  the writable `/usr/data/k1os` namespace; no tmpfiles entry needed).

## Config defaults (`[k1os_diagnostics]` in moonraker.conf)

```ini
[k1os_diagnostics]
enabled: true
#output_dir: /usr/data/k1os/diagnostics   # resonance reports (txt, json, svg)
#resonance_dirs: /tmp                      # where Klipper writes its CSV files
#mesh_warn_range: 0.35                     # mm peak-to-peak
#mesh_warn_deviation: 0.20                 # mm from mesh mean
#mesh_spot_threshold: 0.10                 # mm from mean to list a high/low spot
#mesh_adjacent_threshold: 0.15             # mm between neighbouring points
```

`enabled: false` only refuses the resonance motion endpoint; read-only status,
mesh and the macros keep working. All thresholds are in millimetres;
`resonance_dirs` accepts comma/space separated directories. CLI `mesh` flags
override the thresholds per call. `--output-dir` on `k1os-diag status` defaults
to `/usr/data/k1os/diagnostics` (where it finds the latest resonance report).

## Macros (`/usr/share/k1os/diagnostics.cfg`)

| Macro | Description |
|---|---|
| `DIAG_STATUS` | Calls Moonraker remote method `k1os_diag_status`; prints a summary to the Klipper console (`RESPOND TYPE=echo`): Klipper state/version, kernel, print state, temperatures, MCU firmware versions + retransmit/invalid byte counts, TMC driver flags, input shaper X/Y, ADXL345 availability, bed mesh one-liner with high spots, load cell probe calibration info, last resonance report, zklippy capability notes, recent errors/warnings. |
| `DIAG_MESH` | Calls `k1os_diag_mesh`; prints the full bed mesh analysis: bounds, mean/range/min/max/variance/stdev, largest deviation and neighbouring step, high/low spots with X/Y, profile match check, warnings and advice (`CX_PRINT_LEVELING_CALIBRATION` / `BED_MESH_CALIBRATE` / `BED_MESH_PROFILE`). Replaces `BED_MESH_CHECK`. |

There is deliberately **no macro that moves the toolhead**. Resonance runs are
CLI/HTTP only and require explicit confirmation.

HTTP endpoints (used by the CLI, also usable from scripts; trusted clients as
with the other `/server/k1os/...` endpoints):

| Method | Path | Purpose |
|---|---|---|
| GET | `/server/k1os/diagnostics/status` | status summary JSON (includes `text`) |
| GET | `/server/k1os/diagnostics/mesh` | mesh analysis JSON (includes `text`) |
| POST | `/server/k1os/diagnostics/resonance` | start a resonance job; JSON body requires `"confirm": true`; optional `axes` (list, default `["x","y"]`), `calibrate`, `point`, `name`, `max_freq` |
| GET | `/server/k1os/diagnostics/resonance/status` | current/last job (`state`: `idle`/`running`/`done`/`error`, `log`, `files`, `reports`, `result`, `text`) |

## CLI `k1os-diag`

`k1os-diag` talks to Moonraker at `http://127.0.0.1:7125` by default;
override with `--api-url URL` (before or after the subcommand) or
`K1OS_MOONRAKER_URL`. `--timeout` sets the HTTP timeout (default 6 s). All
commands are read-only except `resonance --yes`.

### `k1os-diag status [--json]`

Human summary of the printer via Moonraker `/printer/objects/query`,
`/printer/objects/list`, `/printer/info`, optional `/server/gcode_store`
(recent `!!`/error lines), `/proc`-free kernel release (`platform.release()`)
and the latest resonance report. `--json` prints the machine-readable dict
(`klipper`, `system`, `print`, `mcus`, `temperatures`, `tmc`, `bed_mesh`,
`input_shaper`, `adxl`, `load_cell`, `capabilities`, `last_resonance`,
`warnings`, `errors`, `text`). It never prints serials, MACs, IPs or paths
outside the diagnostics directory.

Notes on parsing:
* Temps come from `temperature_sensor mcu_temp`, `temperature_sensor
  chamber_temp`, `heater_bed`, `extruder`.
* TMC `drv_status`: `cs_actual`/`stst` are ignored; `ola`/`olb` are reported
  as normal standstill; `ot`/`otpw`/`s2ga`/`s2gb`/`s2vsa`/`s2vsb`/`t120...`
  are "attention" warnings (same convention as `k1os-health`).
* MCU `bytes_invalid > 0` is an error; `bytes_retransmit >= 10` is a warning.
* ADXL345 / `resonance_tester` availability is read from `configfile.config`
  sections, because those modules have no `get_status()` and therefore do not
  appear in `printer.objects.list` even when configured. (Object-list
  membership is only a fallback when `configfile` is unavailable.)
* zklippy reports `input_shaper` fields as null and `bed_mesh.profile_name`
  as empty at standby on a healthy idle printer. Status falls back to the
  saved `configfile.config.input_shaper` values and to the saved
  `bed_mesh.profiles` (usually `default`, shown as "saved; not loaded") so it
  does not warn about a missing shaper or mesh while idle. `load_cell_probe`
  trigger/limit values also fall back to the saved config when the live
  object omits them.

### `k1os-diag mesh [--json] [threshold options]`

Queries `bed_mesh` (`profile_name`, `mesh_min`, `mesh_max`, `probed_matrix`,
`mesh_matrix`, `profiles`) and `toolhead` limits, then reports on
`probed_matrix` (falling back to `mesh_matrix`):

* point count, bounds, min/max/mean, peak-to-peak range, population variance
  and standard deviation;
* largest deviation from the mean and largest neighbouring-point step, with
  coordinates;
* **high spots** (>= `spot_threshold` above mean) and **low spots** (>= below
  mean), sorted by magnitude, with X/Y coordinates (Klipper's matrix is
  indexed `[y][x]`; rows are Y, columns X);
* warnings when range >= `warn_range`, a point deviates >= `warn_deviation`,
  neighbouring points differ >= `adjacent_threshold`, mesh bounds exceed
  `toolhead.axis_maximum`/`axis_minimum`, the active mesh has no saved profile
  name, or the active `probed_matrix` differs from the saved profile's
  `points` (stale/unsaved change);
* advice: `CX_PRINT_LEVELING_CALIBRATION` (adaptive when exclude_object knows
  the print), `BED_MESH_CALIBRATE`, `BED_MESH_PROFILE LOAD/SAVE`, bed screw /
  debris checks.

Klipper does not expose the age of a mesh profile, so staleness by time cannot
be detected; the report says so and advises re-probing after bed/sheet/nozzle
or temperature changes. `--json` output contains all fields plus `text`.
Options: `--warn-range`, `--warn-deviation`, `--spot-threshold`,
`--adjacent-threshold`. Exit code is 0 when the analysis completes (even with
WARN), 1 on API errors.

### `k1os-diag analyze <csv...> [--output DIR] [--json] [--min-freq F] [--max-freq F] [--axis LABEL] [--label NAME]`

Offline analysis of Klipper resonance CSV files; works on a host with any
Python 3.8+ and no printer, no numpy, no matplotlib. Files with the same axis
label (from the file name: `resonances_x_...`, `calibration_data_y_...`,
`raw_data_x_...`, `resonances_axis=1.000,1.000_...`) are averaged; X and Y (or
the first two groups) are compared. `--axis` overrides the label for all
inputs.

```bash
k1os-diag analyze /tmp/resonances_x_*.csv /tmp/resonances_y_*.csv \
    --output /usr/data/k1os/diagnostics
# on a development machine, using the shipped fixtures:
K1OS_DIAG_LIB=meta-creality-k1/recipes-core/k1os-diagnostics/files \
python3 meta-creality-k1/recipes-core/k1os-diagnostics/files/k1os-diag \
    analyze .../k1os_diag_fixture_resonances_x.csv .../k1os_diag_fixture_resonances_y.csv \
    --output /tmp/reports
```

Supported CSV formats:

1. **PSD / calibration format** written by `TEST_RESONANCES` (default
   `OUTPUT=resonances`) and `SHAPER_CALIBRATE`:
   `freq,psd_x,psd_y,psd_z,psd_xyz,accel_per_hz[,shaper(freq)...]`
   (Kalico `shaper_calibrate.save_calibration_data`; shaper columns come from
   `calibration_data_*.csv`). At least `freq` and one `psd_*` column are
   required; `psd_xyz` is used as the combined spectrum when present, else the
   sum of available axis PSDs. Existing shaper columns are listed as
   "fitted shaper columns in CSV".
2. **Raw accelerometer format** written by `TEST_RESONANCES OUTPUT=raw_data`
   (`raw_data_*.csv`): `#time,accel_x,accel_y,accel_z` comments followed by
   `time,accel_x,accel_y,accel_z` rows (a non-comment header is also
   accepted). The core decimates by block averaging to about 640 Hz (boxcar
   keeps the <200 Hz band of interest), removes the mean, applies a Hann
   window and averages Welch periodograms (2048-point FFT, 50 % overlap),
   then sums the three axes. Pure-Python radix-2 FFT; no numpy.

Analysis (band default 5–150 Hz, `--min-freq`/`--max-freq`):

* Peak detection: local maxima of the combined PSD, parabolic interpolation
  in log-power for sub-bin frequency, top 5 peaks >= 6 % of the strongest,
  merged within 2 Hz. `dominant_hz` is the strongest peak; `primary_hz` is the
  lowest-frequency peak at >= 35 % of the strongest (what a shaper usually
  targets first).
* Shaper frequency candidates (rough, from `primary_hz`): `zv` and `mzv` at
  1.0x, `ei` 1.2x, `2hump_ei` 1.5x, `3hump_ei` 1.8x. These are starting points
  only: `SHAPER_CALIBRATE` fits each shaper's residual vibrations and chooses
  the best; review its output and `SAVE_CONFIG` yourself.
* X/Y comparison (`groups` X and Y, or first two groups): dominant peak
  ratio and percentage difference, cosine similarity of peak-normalised PSDs,
  log-spectral shape correlation, band energy ratio, and a heuristic verdict
  (peaks within 18 % and similar shape => "axes/belts look balanced";
  otherwise check belt tension/mechanics on the lower-frequency axis). On a
  CoreXY like the K1C, a belt check can compare diagonal directions with
  `TEST_RESONANCES AXIS=1,1` and `AXIS=1,-1` (see `resonance --axis` below).
* Output: concise text summary to stdout; with `--output DIR` also
  `resonance_<UTCstamp>.{txt,json,svg}` and `resonance_latest.{txt,json,svg}`
  (label from `--label`). The SVG is standalone (920x540, dB relative to the
  global peak, -40 dB floor, one polyline per axis, dashed dominant-peak
  markers, legend, XML-escaped labels), generated without matplotlib.
* Exit codes: 0 ok; 2 bad input/malformed CSV (clear message, no traceback);
  1 report write error / API error.

Malformed CSVs are rejected with `CSVFormatError`: empty files, missing
`freq`/PSD columns, non-numeric or non-finite values, negative PSD, wrong
column counts, non-increasing frequencies, raw data with fewer than 256
samples or non-increasing timestamps.

### `k1os-diag resonance [--axis X --axis Y] [--yes] ...`

Motion test runner. Without `--yes` it **never** posts to the motion endpoint:
it runs the same read-only pre-flight checks, prints the plan and refuses
(exit code 3). With `--yes` it asks the component to run, polls the job and
prints the analysis.

Pre-flight (both CLI preview and component, repeated server-side):
* Klipper `webhooks.state == "ready"`;
* `print_stats.state` not `printing`/`paused`; `idle_timeout.state` not
  `Printing`;
* `toolhead.homed_axes` contains x, y and z (run `G28` first);
* `adxl345` and `resonance_tester` configured (via `configfile.config`
  sections; when configfile is unavailable the component lets Klipper's own
  error decide) and, in the CLI, `/printer/gcode/help` lists
  `TEST_RESONANCES`/`SHAPER_CALIBRATE`;
* one job at a time (a second POST while running returns HTTP 409).

Flow:
1. G-code sent through `klippy_apis.run_gcode`:
   `TEST_RESONANCES AXIS=X NAME=k1os_<UTC timestamp>[_<axis>]` for each axis
   (default X and Y; `--axis 1,1 --axis 1,-1` for CoreXY diagonals; `--point
   X,Y,Z` adds `POINT=`). `--calibrate` sends
   `SHAPER_CALIBRATE AXIS=X NAME=...` instead (applies the fit in memory only;
   `SAVE_CONFIG` is left to the user; X/Y only, no `--point`).
2. The component captures `server:gcode_response` while the command runs and
   finds the CSVs by: (a) Klipper's own
   `Resonances data written to <path> file` /
   `Shaper calibration data written to <path> file` message; (b) glob
   `resonances_*<NAME>*.csv` / `calibration_data_*<NAME>*.csv` in
   `resonance_dirs` (default `/tmp`), excluding files that existed unchanged
   before the run (snapshot); (c) fallback: newest **new** file of that axis
   (`resonances_<axis>_*.csv` / `calibration_data_<axis>_*.csv`, or custom
   direction) written since the command started. If nothing is found the job
   fails with a clear error listing the directories, patterns and the last
   Klipper responses.
3. Each CSV is analysed with `k1os_diag_core.analyze_files(..., max_freq)`
   and written as `resonance_<UTCstamp>.{txt,json,svg}` plus
   `resonance_latest.{txt,json,svg}` in `output_dir`.
4. CLI prints progress from `job.log` on stderr (in `--json` mode all
   progress/preview goes to stderr so stdout is clean JSON), then the text
   report and paths. `--wait` defaults to 660 s (a full 5–135 Hz sweep at the
   default 1 Hz/s is about 130 s per axis, ~4.5 min for X+Y); `--poll` 1 s.
   On timeout the CLI says the job may still be running in Moonraker.
   There is no graceful cancel endpoint; `M112` stops Klipper motion at once
   as usual.

Why `NAME=` and response parsing: Kalico's `resonance_tester.get_filename()`
builds `<tempdir>/<base>_<axis>[_<chip>][_<point>]_<suffix>.csv` (base
`resonances` for `TEST_RESONANCES`, `calibration_data` for
`SHAPER_CALIBRATE`), and zklippy keeps the same messages and `NAME=` handling
(see evidence below). The component still checks the response text, globs and
falls back to a snapshot scan so it does not depend on one exact naming path
on hardware that has not been tested live yet.

## zklippy capability findings (item 4 research)

Evidence from the shipped zklippy binary
(`/usr/share/klipper/zklippy`, recipe `zklippy_git.bb` SRCREV
`b4d6d495217d39baf02552821a415bc777268cbf`, size 5,015,104 bytes) by extracting
printable strings, plus the pellcorp/kalico `nov2026` sources
(SRCREV `e907be1bf7d126658f1e2fa5c39ed971551d82e2`) used for `kalico-common`
docs and for the CSV formats. You can reproduce the string check with any
strings tool (`strings -t d zklippy | grep ...`).

| Capability | zklippy | Evidence / consequence |
|---|---|---|
| `SHAPER_CALIBRATE` | **works** | `SHAPER_CALIBRATE` @257816, `TEST_RESONANCES` @255993, `MEASURE_AXES_NOISE` @258031, `Disabled [input_shaper] for resonance testing`; `docs/HISTORY.md` 1.3.0 records live runs (X 2hump_ei 46.6 Hz, Y zv 53.4 Hz). `k1os-diag resonance --calibrate` wraps it. |
| `TEST_RESONANCES` | **works** | `Runs the resonance test for a specified axis`, `Unsupported output '', only 'resonances' and 'raw_data' are supported` @~166.7k, `Resonances data written to` @166660, `Shaper calibration data written to  file` @165752, `Invalid NAME parameter`. `OUTPUT=resonances` and `OUTPUT=raw_data`, `NAME=`, `POINT=` supported. |
| `BED_MESH_CALIBRATE` / `BED_MESH_PROFILE` / `BED_MESH_OUTPUT` | **works** | command names @257900 / @258353 / @254985; status strings `probed_matrix` @224378, `mesh_matrix` @224366, `profile_name` @247156. `BED_MESH_MAP` is **absent**; this tool uses the `bed_mesh` status object instead. |
| `BED_MESH_CHECK` | **not available, and not a Kalico/Klipper command** | absent from zklippy strings and from the shipped Kalico docs (`G-Codes.md`, `Status_Reference.md`). It is a Creality/community/Shake&Tune-style helper. Replaced by `DIAG_MESH` / `k1os-diag mesh`. |
| `[axis_twist_compensation]` | **not available - would fail to load** | zklippy contains the literal error `axis_twist_compensation is not ported` @250905; `AXIS_TWIST_COMPENSATION_CALIBRATE` is absent. **Do not add this section to a zklippy printer config.** `diagnostics_axis_twist.cfg.example` is reference-only under `/usr/share/doc`, never included. Upstream docs: `Axis_Twist_Compensation.md` (shipped from Kalico `nov2026`; newer API with `reference_probe`, `PROBE=`/`REFERENCE_PROBE=`, mesh map). |
| `skew_correction` (`SKEW_PROFILE`, `CALIBRATE_SKEW`) | **not available** | no `skew_correction`, `SKEW_PROFILE`, `CALIBRATE_SKEW` strings in zklippy. `Skew_Correction.md` is Kalico's doc, not a zklippy feature. Cannot be installed as a Python extra (zklippy does not load Python extras). Bed mesh still compensates the measured bed shape. |
| `save_variables`, `gcode_shell_command` | **not available** | no `save_variables`/`SAVE_VARIABLES`/`gcode_shell_command`/`GCODE_SHELL_COMMAND` strings. |
| Shake&Tune / other Python Klipper extras | **cannot load** | zklippy is a Zig binary with no Python plugin loader. That is why the analyzer lives in Moonraker (Python) and uses stdlib only. |
| `LOAD_CELL_CALIBRATE`, `LOAD_CELL_PROBE_CALIBRATE`, `LOAD_CELL_DIAGNOSTIC`, `LOAD_CELL_READ` | **present** | names @257880/@257919/@259418/@259322; messages `Load cell calibration settings:`, `Load cell has not been calibrated. Run LOAD_CELL_CALIBRATE first.`, tap-quality / drift messages. Four HX711 load cells (`sensor_type: hx711s`) in `k1os_kalico.cfg`. |
| `PHASE_CORRECTION_CALIBRATE/STATUS/ENABLE/DISABLE/...` | **present** | @257853/@255697 etc.; `phase_correction` section in `k1os_kalico.cfg`; `PHASE_CORRECTION_CALIBRATE` uses the toolhead ADXL345 (about 12 minutes). |

Links: Kalico `nov2026` [resonance_tester.py](https://github.com/pellcorp/kalico/blob/nov2026/klippy/extras/resonance_tester.py),
[shaper_calibrate.py](https://github.com/pellcorp/kalico/blob/nov2026/klippy/extras/shaper_calibrate.py),
[Axis_Twist_Compensation.md](https://github.com/pellcorp/kalico/blob/nov2026/docs/Axis_Twist_Compensation.md),
[Skew_Correction.md](https://github.com/pellcorp/kalico/blob/nov2026/docs/Skew_Correction.md),
[G-Codes.md](https://github.com/pellcorp/kalico/blob/nov2026/docs/G-Codes.md),
[Measuring_Resonances.md](https://github.com/pellcorp/kalico/blob/nov2026/docs/Measuring_Resonances.md),
[Load_Cell.md](https://github.com/pellcorp/kalico/blob/nov2026/docs/Load_Cell.md).
zklippy source the zklippy source archive attached to releases is private; the binary in the image and
its printable strings are the evidence available here.

### Stale documentation suggestion for the orchestrator (outside this recipe's scope)

* `docs/KALICO.md` section "Calibration" step 3 still says
  `SHAPER_CALIBRATE` does not work on the printer and sends users to
  `TEST_RESONANCES OUTPUT=raw_data` + `tools/shaper-fit.sh`. That is outdated:
  `docs/HISTORY.md` (1.3.0) and `TODO.md` record working `SHAPER_CALIBRATE` on
  zklippy, and zklippy supports the command. Update it to mention
  `SHAPER_CALIBRATE` (then `SAVE_CONFIG`) and `k1os-diag resonance`/`analyze`.
* `docs/DIAGNOSTICS.md`, `README.md`, `docs/README.md`, `TODO.md` can mention
  `DIAG_STATUS`, `DIAG_MESH`, `k1os-diag`, reports in
  `/usr/data/k1os/diagnostics`, and the zklippy limitations above.
* No repo files outside `meta-creality-k1/recipes-core/k1os-diagnostics/`
  were changed by this workstream.

### Load cell / probe calibration guidance (for the docs)

* `LOAD_CELL_CALIBRATE` works in zklippy and is interactive: remove load, run
  `TARE`; apply a known force (about 6 kg per `docs/KALICO.md`) on the bed
  scale, `CALIBRATE GRAMS=<grams>`; `ACCEPT`; `SAVE_CONFIG`. With four HX711
  channels (`hx711s`) the saved `reference_tare_counts` is a 4-value list;
  `k1os-kalico-config` rewrites a legacy single value on start.
* `LOAD_CELL_DIAGNOSTIC` collects 10 s of samples (samples/s, saturated,
  unique values, range; grams after calibration) and `LOAD_CELL_PROBE_CALIBRATE`
  exists in zklippy for probe-specific calibration/tap quality. Use them
  before changing `trigger_force` (currently 160 g) or `z_offset`.
* `DIAG_STATUS` shows `load_cell_probe` calibration fields and last probe Z
  result; mesh diagnostics help separate probe issues (single bad point /
  large neighbour step) from bed shape (range/tilt).
* Phase correction: `PHASE_CORRECTION_STATUS` shows tables; calibrate with
  `G28` then `PHASE_CORRECTION_CALIBRATE` while idle (about 12 min, uses the
  same ADXL345). A driver current/microstep change disables it until
  re-calibrated. `k1os-diag resonance` does not touch phase correction; run
  the shaper/phase calibration separately.

## Tests

`python3 k1os_diag_test.py <recipe files dir>` (also run by the recipe's
`do_compile` with the build-host `python3`; stdlib only, no printer or external
network). The test suite starts a fake Moonraker HTTP server on
`127.0.0.1:<ephemeral>` for the CLI tests and uses fake `klippy_apis` for the
component.

Coverage:
* analyzer: synthetic PSD fixture peaks (X 38.0/72.0 Hz, Y 41.5/75.0 Hz),
  shaper candidates, embedded shaper columns, X/Y comparison (balanced vs
  mismatched fixture), averaging same-axis files, raw accelerometer fixture
  (800 Hz, 42 Hz + 68 Hz peaks, FFT metadata), axis-name detection, malformed
  CSVs (non-numeric, empty, one row, missing PSD, non-increasing frequency,
  short row, NaN, negative PSD, tiny raw, garbage) and bad bands;
* report: files written, JSON parses, SVG well-formed and contains
  polylines/labels, XML escaping, label sanitising, `read_latest_report`;
* mesh: fixture stats match manual calculation, clean mesh OK, high spot
  warnings (range/deviation/adjacent/profile mismatch), custom thresholds,
  no active mesh, not configured, unsaved mesh, unloaded saved profile,
  bounds beyond travel, text formatting;
* status: fixture status summary (Klipper ready, kernel, 3 MCUs, temps, TMC
  standstill vs attention, shaper, ADXL presence from configfile sections,
  mesh, load cell probe, capabilities, recent errors, retx threshold),
  warning/error variants, shutdown reported while Klipper is down, latest
  resonance integration;
* CLI: `--help` for all commands, no-command usage, `analyze` text/`--output`/
  raw `--json`/malformed/missing file, `status` and `mesh` via fake Moonraker
  (human/JSON, threshold override), `resonance` preview refuses without
  `--yes`, refuses while printing / not homed / no ADXL / command missing,
  `--yes` sends `confirm: true` and polls to done, clean `--json` stdout,
  unreachable Moonraker error;
* component: endpoints/remote methods registered, `parse_axes` validation,
  status/mesh endpoints, `DIAG_STATUS`/`DIAG_MESH` RESPOND output, recent
  error capture, consent/name/axis/calibrate validation, busy/not-ready/not-
  homed/no-ADXL rejections before any gcode, second-job rejection, full two-
  axis run with synthetic CSVs written on `TEST_RESONANCES AXIS=X/Y`,
  reports and latest report, `SHAPER_CALIBRATE` mode, missing-CSV clear
  error, `run_gcode` failure, fallback discovery by fresh file, remote method
  with Klipper down, `enabled: false` refusal;
* compile: `py_compile` all Python files, macro names in `diagnostics.cfg`,
  section header in the Moonraker fragment.

Latest result (host, Python 3.13; target is Python 3.12 stdlib):
`k1os_diagnostics tests: 201 passed, 0 failed`.

## Hardware test suggestions and limitations

Not yet tested on the physical K1C by this workstream (no SSH). Suggested
order after integrating the overlay:

1. Deploy files, restart Moonraker, check `klippy.log`/`moonraker.log` for
   component load errors; no Klipper restart is needed for the macros include
   only if the include is already present (otherwise add
   `[include /usr/share/k1os/diagnostics.cfg]` and restart Klipper).
2. `DIAG_STATUS` and `DIAG_MESH` in the Mainsail console; watch for long
   lines truncated at ~220 chars; confirm `RESPOND` lines appear. Compare
   `DIAG_STATUS` output with `k1os-health` (temps, MCUs, TMC) and with Mainsail's
   Bed Mesh panel (range/mean).
3. SSH: `k1os-diag status`, `k1os-diag status --json | python3 -m json.tool`;
   `k1os-diag mesh`, `k1os-diag mesh --json`; verify `bed_mesh.probed_matrix`
   orientation against a known high/low corner (the code assumes rows=Y,
   columns=X, as in Klipper's `bed_mesh.py`). Check mesh profile match,
   no active mesh, and an unsaved calibration case if convenient.
4. Offline analyzer on real data: run `TEST_RESONANCES AXIS=X OUTPUT=raw_data`
   and/or `SHAPER_CALIBRATE` from the console, then `ls -l /tmp/*.csv` and
   `k1os-diag analyze /tmp/<files> --output /usr/data/k1os/diagnostics`.
   Verify the file names zklippy writes and that `--output` SVG/JSON are
   readable (copy back with `scp`). Check pure-Python raw analysis timing on
   the 912 MHz CPU for a 30-60 s raw file (expected a few seconds; FFT size is
   capped at 2048 with block decimation to ~640 Hz). If it is slow, analyze
   the default `OUTPUT=resonances` CSV instead (instant; it has only ~300
   rows).
5. `k1os-diag resonance --axis X` (preview, no motion): confirm Klipper
   state/print/homed/ADXL checks and plan. With the toolhead clear and the
   printer idle, `k1os-diag resonance --axis X --yes`, watch/hear the sweep
   (~2 min), confirm CSV discovery (`Resonances data written to ...`) and
   report files. Then Y (and optionally both X+Y, ~4.5 min total). Keep
   `--wait` above the sweep duration. Note `TEST_RESONANCES` temporarily
   disables input shaping during the test and Klipper restores it after.
6. If zklippy writes its CSVs somewhere other than `/tmp` or names them
   unexpectedly, the job error lists the searched directories and captured
   Klipper responses; set `resonance_dirs` in `[k1os_diagnostics]`
   (moonraker.conf) accordingly. `NAME=k1os_<timestamp>` is passed so files
   should match `resonances_<axis>_k1os_*.csv` / `calibration_data_<axis>_k1os_*.csv`.
7. `k1os-diag resonance --calibrate --axis X --yes` (optional): checks the
   `SHAPER_CALIBRATE` path; remember the fit is only in memory until
   `SAVE_CONFIG`.
8. Confirm `k1os-diagnostics-moonraker.conf` got appended once to
   `/usr/data/k1os/printer_data/config/moonraker.conf` and that a second boot
   does not duplicate `[k1os_diagnostics]`.

Limitations:
* Resonance CSV discovery and `NAME=` behavior are based on Kalico source and
  zklippy strings, not a live run; the response/glob/snapshot fallbacks cover
  reasonable variations, and failures are explicit (no silent success).
* The analyzer does not replicate Kalico's full shaper fit (vibration residual
  vs smoothing optimization); shaper candidates are rough multipliers of the
  main resonance. `SHAPER_CALIBRATE` remains the authority for fitted shaper
  type/frequency and `max_accel` advice.
* X/Y similarity is a heuristic, not a belt-tension measurement; use the
  diagonal-axis comparison as a pointer and verify mechanically.
* Raw-data PSD uses block decimation + Welch with a fixed 2048-point FFT, so
  frequency resolution is ~0.3-0.8 Hz; fine for shaper-scale resonances (5-150
  Hz) but not for narrow-band diagnostics above ~200 Hz.
* Mesh staleness by age cannot be checked (Klipper exposes no profile
  timestamp); only unsaved/mismatched profiles and poor shape are flagged.
* `axis_twist_compensation`, `skew_correction`, `BED_MESH_CHECK` and Shake&Tune
  remain unavailable on zklippy; see the capability table above. The
  `diagnostics_axis_twist.cfg.example` file must not be included on the
  current image.
* `DIAG_STATUS`/`DIAG_MESH` console output is line-based `RESPOND TYPE=echo`
  and lines are truncated around 220 characters; use `k1os-diag status --json`
  or `/server/k1os/diagnostics/status` for full data.
