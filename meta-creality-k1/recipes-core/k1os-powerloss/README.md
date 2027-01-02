# k1os-powerloss

Power-loss checkpointing and resume for Datel OS (K1/K1C, zklippy + Moonraker).
A Moonraker component saves a small checkpoint while a print runs, tells you
after a power-up (console, Moonraker log, buzzer) that a print was interrupted,
and on request builds a resume G-code file and starts it. Nothing moves the
printer until you ask for a resume unless `auto_resume: true` is configured.

The original G-code file is never modified. Everything the package writes lives
in the checkpoint directory (`/usr/data/k1os/powerloss`) and the G-code
directory; the read-only root filesystem and the eMMC partitions are not
touched.

## Installed files

| Rootfs path | Mode | Purpose |
|---|---|---|
| `/usr/bin/k1os-powerloss` | 0755 | CLI: status / resume / discard / enable / disable / checkpoint |
| `/usr/share/moonraker/moonraker/components/k1os_powerloss.py` | 0644 | Moonraker component `[k1os_powerloss]` (auto-discovered from moonraker.conf) |
| `/etc/k1os/moonraker.d/k1os-powerloss.conf` | 0644 | Config fragment appended once to `moonraker.conf` by `k1os-datadir-setup` |
| `/usr/share/k1os/powerloss.cfg` | 0644 | Klipper macros; include with `[include /usr/share/k1os/powerloss*.cfg]` from `k1os_kalico.cfg` |

No systemd unit is needed: the Moonraker component runs inside Moonraker
(`component_init` / `close`, background asyncio loop).

Runtime files (created on demand, under `/usr/data/k1os/`):

- `powerloss/checkpoint.json` — current or last checkpoint (schema 1).
- `powerloss/resume_meta.json` — mapping of the active resume file to the original.
- `powerloss/checkpoint.corrupt-<time>.json` — quarantined malformed checkpoint.
- `printer_data/gcodes/k1os_powerloss_resume_<stem>_<hash8>.gcode` — generated
  resume file, present only while a resume is pending or printing, removed when
  that print completes, is cancelled, fails to start, or is discarded.

## Configuration (`[k1os_powerloss]` in `moonraker.conf`)

```ini
[k1os_powerloss]
enabled: false
checkpoint_dir: /usr/data/k1os/powerloss
checkpoint_interval: 10
auto_resume: false
auto_resume_delay: 30
buzzer: true
```

| Option | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Opt-in: checkpoint while printing. Disabled by default until the eMMC write load and resume behavior have been measured on real prints; enable persistently with `enabled: true` in `[k1os_powerloss]` or for the current Moonraker run with `POWERLOSS_ENABLE`. When `false`, no checkpoints are written, but an existing checkpoint can still be inspected, resumed or discarded. |
| `checkpoint_dir` | `/usr/data/k1os/powerloss` | Writable directory for `checkpoint.json` and `resume_meta.json`. |
| `checkpoint_interval` | `10` | Seconds between checkpoints (minimum 2). A periodic checkpoint is written only when something changed: file position, layer, state, heater targets, fan, speed/extrusion factors. Start, pause, unpause and manual checkpoints are written immediately. |
| `auto_resume` | `false` | If `true`, call the resume automatically once Klipper is ready and the printer is idle. Off by default so a power-up never moves the printer unexpectedly. |
| `auto_resume_delay` | `30` | Seconds to wait before an automatic resume (gives you time to cancel with `POWERLOSS_DISCARD`). |
| `buzzer` | `true` | Play `k1os-beep attention` when an interrupted print is announced (only if `/usr/bin/k1os-beep` exists). |
| `beep_cmd` | `/usr/bin/k1os-beep` | Buzzer helper. |
| `gcodes_dir` | auto | G-code directory. Default: Moonraker `file_manager`'s `gcodes` data folder, normally `/usr/data/k1os/printer_data/gcodes`. Set it explicitly if Klipper's `[virtual_sdcard] path` differs from Moonraker's folder. |
| `index_layers` | `true` | Index the original file's layers once in a worker thread at print start so checkpoints and status show the layer even when the slicer emits no `SET_PRINT_STATS_INFO`. The index pass only looks at comment markers and `SET_PRINT_STATS_INFO` lines (about a tenth of the work of the scan done at resume time). Set `false` to skip it (resume still finds layers when needed). |
| `resume_mesh_macro` | `POWERLOSS_RESUME_PREPARE` | Macro called by the resume G-code after `POWERLOSS_RESUME_HOME` to load the saved `default` bed mesh (the same profile used for `MESH_Z`). Set empty to omit the call (the macro lives in `powerloss.cfg`; the name has no digits because Klipper ends a command name at the first digit). |
| `resume_safe_lift_mm` | `10` | Lift applied with `FORCE_MOVE` before homing X/Y only (clamped so the lifted Z stays below 249 mm). The saved Z is only used for this lift and the safe travel height; home Z at the bed centre is never run on resume. |
| `resume_probe_margin_mm` | `3` | Extra clearance in mm beyond the print-head footprint (32 mm around the nozzle in X, 34 mm in Y) when choosing the probe spot. The spot must also be clear of the start macro's purge line (X5..105, Y5) and inside the bed mesh area from `[bed_mesh]` `mesh_min`/`mesh_max`. If no spot qualifies, or the printer has no `probe` object, resume is refused. |
| `resume_prime_mm` | `3` | Filament primed in the air at the safe Z before resuming. |
| `resume_retract_mm` | `1` | Retract after priming. |
| `resume_purge_x`, `resume_purge_y` | `10`, `10` | XY of the priming spot (at the safe Z above the print). |
| `resume_confirm_timeout` | `4` | Seconds to wait for `print_stats` to report the resume file as printing before rolling back. |

If the section lacks options (for example an older `moonraker.conf`), the
defaults above apply.

## Macros (`/usr/share/k1os/powerloss.cfg`)

Included from `k1os_kalico.cfg` with `[include /usr/share/k1os/powerloss*.cfg]`
(a wildcard, so an older release in the other boot slot is unaffected). Each
macro is a thin wrapper around `action_call_remote_method`; the component
reports results with `RESPOND TYPE=echo MSG="..."` in the Mainsail console.

| Macro | Description |
|---|---|
| `POWERLOSS_STATUS` | Datel OS: show the saved power-loss checkpoint (file, layer, progress) |
| `POWERLOSS_RESUME` | Datel OS: resume the interrupted print from the last saved layer (heats, homes, primes, continues) |
| `POWERLOSS_DISCARD` | Datel OS: discard the saved power-loss checkpoint without resuming |
| `POWERLOSS_ENABLE` | Datel OS: enable power-loss checkpointing until Moonraker restarts |
| `POWERLOSS_DISABLE` | Datel OS: disable power-loss checkpointing until Moonraker restarts |
| `POWERLOSS_CHECKPOINT` | Datel OS: save a power-loss checkpoint of the running print now |
| `POWERLOSS_RESUME_HOME` | Datel OS internal: lift Z, home X and Y only, probe Z at the precomputed free spot (`PROBE_X`/`PROBE_Y`), apply the saved mesh height correction (`MESH_Z`) so the centre-based Z reference is restored, and raise to the safe height; never taps Z at the bed centre |
| `POWERLOSS_RESUME_PREPARE` | Datel OS internal: load the saved `default` bed mesh for a resumed print (no probing; used by the resume file) |

Remote methods registered by the component: `k1os_powerloss_status`,
`k1os_powerloss_resume`, `k1os_powerloss_discard`, `k1os_powerloss_enable`,
`k1os_powerloss_disable`, `k1os_powerloss_checkpoint`.

## Command line (SSH)

```sh
k1os-powerloss status              # read checkpoint.json (works without Moonraker)
k1os-powerloss status --live       # ask the running Moonraker component
k1os-powerloss status --json
k1os-powerloss resume              # build and start the resume print (needs Moonraker)
k1os-powerloss discard             # ask Moonraker to drop the checkpoint
k1os-powerloss discard --offline   # delete checkpoint files when Moonraker is down (also a
                                   # pending resume file under the default data layout)
k1os-powerloss enable              # runtime toggle until Moonraker restarts
k1os-powerloss disable
k1os-powerloss checkpoint          # force a checkpoint of the running print now
```

Options: `--url` (default `http://127.0.0.1:7125`, env `K1OS_MOONRAKER_URL`),
`--api-key` (env `K1OS_API_KEY`, not needed for trusted localhost),
`--checkpoint-dir` (default `/usr/data/k1os/powerloss`, env
`K1OS_POWERLOSS_DIR`). Exit code is 0 on success, 1 on errors (Moonraker
error text is printed to stderr), 2 on usage errors.

## HTTP API

All endpoints are on Moonraker's normal port (7125) and wrapped in
`{"result": ...}` / `{"error": {"code": ..., "message": ...}}`:

- `GET  /server/k1os/powerloss` — full status (see below).
- `POST /server/k1os/powerloss/resume` — same as `POWERLOSS_RESUME`; returns
  `{"status": "resumed", "original", "resume_file", "resume_layer", ...}` or a
  400 error (no checkpoint, printer busy, original missing, start failed).
- `POST /server/k1os/powerloss/discard` — remove checkpoint and resume metadata.
- `POST /server/k1os/powerloss/enable` / `disable` — runtime toggle.
- `POST /server/k1os/powerloss/checkpoint` — force a checkpoint now.

Status object highlights: `enabled`, `auto_resume`, `checkpoint_interval`,
`klippy_ready`, `printer_state`, `checkpoint` (`available`, `complete`,
`completion`, `filename`, `state`, `updated_iso`, `age_seconds`, `progress`,
`file_position`, `file_size`, `current_layer`, `total_layer`, `position`,
`extruder`, `heater_bed`, `fan`, `resume_count`, `original_exists`),
`checkpoint_incomplete`, `resume_file`, `last_error`, `checkpoint_dir`,
`gcodes_dir`.

## Behavior

### Checkpointing

While Klipper reports `print_stats.state` as `printing` or `paused` the
component keeps an in-memory snapshot of the subscribed Klipper objects
(`print_stats`, `virtual_sdcard`, `toolhead`, `gcode_move`, `extruder`,
`heater_bed`, `fan`; optional objects are filtered against Klipper's object
list, so a missing one cannot break the subscription). Every
`checkpoint_interval` seconds, and immediately on print start, pause, unpause
and manual requests, it writes `checkpoint.json` atomically from a worker
thread (`tmp` + `fsync` + `rename` + directory `fsync`), so a slow eMMC write
cannot stall Moonraker's event loop.

Record fields (schema 1): `schema`, `complete`, `completion`, `filename`
(relative to the G-code directory), `active_filename` (the resume file while a
resumed print runs), `source` (`original`/`resume`), `state`, `updated_at`,
`updated_iso`, `file_position`, `file_size`, `progress`, `current_layer`,
`total_layer`, `layer_source` (`stats` = Klipper `print_stats.info`,
`file` = layer containing `file_position`), `position` `{x,y,z}` from
`gcode_move.gcode_position` (fallback `toolhead.position`), `homed_axes`,
`extruder` `{temperature,target}`, `heater_bed` `{temperature,target}`, `fan`
(0..1), `speed_factor`, `extrude_factor`, `resume_count`, and while a resumed
print runs `resume_context` `{resume_filename, cut_offset, body_start_offset}`.

Transitions:

- **Print starts** (`printing` with a new filename): the previous checkpoint is
  superseded by a fresh incomplete one written immediately; the layer index of
  the original file is built in a background thread.
- **Pause / unpause**: checkpoint written immediately with `state: paused` /
  `printing`; periodic ticks while paused write only if something changed.
  While paused, `PAUSE` lowers the live nozzle target to 140 C, so the
  checkpoint stores `printer['gcode_macro PAUSE'].hotend_temp` (the print's
  remembered temperature, or `PRINTER_PARAM.hotend_temp` on stock macros)
  instead of 140 C; a pause with the nozzle off stores 0 and the resume
  preamble then falls back to the file's last temperature.
- **Complete**: `checkpoint.json` is rewritten as a small completed marker
  (`complete: true`, `completion: "complete"`); any resume file and metadata are
  removed. A later boot finds nothing to resume and stays quiet.
- **Cancelled**: same, with `completion: "cancelled"`.
- **Klipper error / disconnect**: the last checkpoint stays incomplete so the
  print can still be resumed after the error is cleared or the printer is
  power-cycled.
- **Standby without a preceding active print** (normal boot): an existing
  checkpoint is left untouched.

### After a reboot / Klipper ready

On `server:klippy_ready`, if the checkpoint is incomplete and the printer is
idle, the component:

1. logs a warning to `moonraker.log` / journal,
2. echoes a console line via `RESPOND TYPE=echo`:
   `Datel OS: interrupted print found: <file> (layer X/Y, NN%), saved <age>. POWERLOSS_RESUME to continue, POWERLOSS_DISCARD to drop`
   (or `... Original G-code file is missing; POWERLOSS_DISCARD to clear`),
3. optionally plays `k1os-beep attention`,
4. exposes the state on `GET /server/k1os/powerloss`, `POWERLOSS_STATUS` and
   `k1os-powerloss status`.

The message is sent once per checkpoint per component run, so Klipper restarts
do not spam it. Nothing moves the printer. With `auto_resume: true` the
component waits `auto_resume_delay` seconds, re-checks that the same checkpoint
is still pending and Klipper is idle, and only then calls the resume flow.

A malformed checkpoint (bad JSON, wrong schema, missing fields, unsafe
filename) never crashes Moonraker: it is renamed to
`checkpoint.corrupt-<time>.json`, a warning is logged, status reports
`last_error`, and the printer is left alone.

### Resume flow (`POWERLOSS_RESUME`, CLI `resume`, `POST .../resume`)

1. Reload and validate the checkpoint; refuse if none, already complete, or
   unreadable.
2. Require Klipper ready and the printer idle (`print_stats.state` in
   `standby`/`complete`/`cancelled` and `virtual_sdcard.is_active` false);
   refuse while printing or paused.
3. Validate the original filename (relative, no `..`, no absolute path, no
   backslash/colon; the resolved real path must stay inside the G-code
   directory, including through symlinks) and require the original file.
4. Build the resume file in a worker thread by streaming the original (memory
   use is proportional to the number of layers, not the file size), check the
   generated preamble lines and the written file's header/size, and rename it
   into place atomically. On any failure the checkpoint is kept and no G-code
   is sent.
5. Save `resume_meta.json` and start the file with
   `SDCARD_PRINT_FILE FILENAME="<resume name>"` through `klippy_apis`.
6. Wait up to `resume_confirm_timeout` for Klipper to report
   `print_stats.state` printing/paused with that filename (the new print is
   tracked as `source: resume`, mapping positions back to the original file).
   - If Klipper refuses the command, or the state stays idle: remove the
     resume file + metadata (and send `SDCARD_RESET_FILE` in the idle case),
     keep the checkpoint, and report the error.
   - If another print is active instead: remove our unused resume file, keep
     the checkpoint, report it.
7. The checkpoint is only replaced by the next checkpoint of the resumed print
   (which records the mapped original position); it is marked complete and the
   resume file removed when the resumed print completes or is cancelled.

## Resume file generation

### Choosing the cut

The scanner streams the original file and tracks `;LAYER:<n>` (Cura /
Creality Print), `;LAYER_CHANGE` (PrusaSlicer / OrcaSlicer),
`SET_PRINT_STATS_INFO CURRENT_LAYER=<n> TOTAL_LAYER=<t>`, `;LAYER_COUNT:<n>`
and `;Z:<height>`. Each layer stores its byte offset, line, label, first Z and
first XY, plus a snapshot of the interpreter state at its start (absolute or
relative XYZ and E, current E/Z/feedrate, last `M104`/`M109`/`M140`/`M190`
targets, fan). `;LAYER_CHANGE` followed immediately by `;LAYER:<n>` is merged
into one layer; `;LAYER_CHANGE` layers without numbers are labelled 1..N.

- If the checkpoint's layer came from Klipper (`layer_source: stats`), it was
  the layer executing at the time: resume at the start of the **next complete
  layer** (the last layer is restarted if there is no next one, flagged
  `last_layer_fallback` in the resume metadata). The matching layer closest
  to (not after) the layer containing `file_position` is used, so files with
  repeated layer numbers and Klipper's dispatch look-ahead stay sane.
- Otherwise the layer containing `file_position` is restarted from its
  beginning. `file_position` is the position of the next line queued, slightly
  ahead of execution; restarting the containing layer can reprint part or all
  of one layer but never skips one.
- Files with no layer markers resume at the next line boundary at or after
  `file_position` (`strategy: offset`). A position of 0 or one with no motion
  commands left is refused as not resumable. Files with layer markers whose
  position is still in the start block resume at the first layer.

### What the resume file contains

1. Header comments: schema, original filename, size, cut byte/line, restart
   layer/total, strategy, checkpoint state/progress/time, generation time.
2. Preamble:
   - `M140 S<bed>` and `M104 S<min(extruder,140)>` (heat while homing, as the
     stock start does), using the checkpoint's live targets, falling back to
     the last `M104`/`M109`/`M140`/`M190` before the cut. With no temperature
     information at all, no heating commands are emitted.
   - `POWERLOSS_RESUME_HOME Z=<saved_z> LIFT=<resume_safe_lift_mm>
     PROBE_X=<x> PROBE_Y=<y> MESH_Z=<z>`: the helper lifts Z with `FORCE_MOVE`
     while the axes are unhomed, homes **X and Y only** with `G28 X Y` (never
     `G28` / `G28 Z`, so the load-cell probe does not tap the middle of the bed
     where the part may still sit), moves at the lifted height to the free
     spot, probes Z there with `PROBE SAMPLES=3 HOME=Z`, sets the Z coordinate
     to `MESH_Z` (the saved mesh height at the probed point, restoring the
     centre-based zero from `ACCURATE_HOME_Z`), and raises to the safe travel
     height. The free spot is chosen at a bed-mesh grid node whose print-head
     rectangle (32 mm X, 34 mm Y around the nozzle) has at least
     `resume_probe_margin_mm` clearance from the G-code's extruded XY bounds
     (arcs included), the `CX_PRINT_DRAW_ONE_LINE` purge line at X5..105 Y5, and
     stays inside the `[bed_mesh]` `mesh_min`/`mesh_max` area (so a K1 Max
     300 mm bed works too). `MESH_Z` comes from the saved `default` bed mesh
     profile (whose `points` and `mesh_params` are read from Klipper); the
     saved Z is used only for the lift, never as the Z reference. The helper
     accounts for the stock `homing_override`'s `z_safe_g28` lift and clamps
     the travel height below 249 mm. If no free spot qualifies, or the printer
     has no `probe` object, resume is refused with the reason and no resume
     file is written.
   - The mesh helper macro `POWERLOSS_RESUME_PREPARE` (loads the saved
     `default` bed mesh if one exists; no probing mid-print), then `G90`,
     `M83`.
   - `M190`/`M109` waiting for bed/extruder, `M106 S<fan*255>` if the saved fan
     was above 2%.
   - Prime `resume_prime_mm` in the air at the safe Z at
     `(resume_purge_x, resume_purge_y)`, retract `resume_retract_mm`, travel at
     the safe Z to the saved nozzle XY (or the first XY of the layer when
     starting at layer 0 / the saved position is unusable), then lower to the
     layer's Z.
   - Restore the body's modes and state: `G90`/`G91`, `M82`/`M83`,
     `G92 E<E at cut>` for absolute extrusion (`G92 E0` for relative), last
     feedrate `G1 F<...>`, and `M220`/`M221` if the saved speed/extrusion
     factors differ from 100%.
3. Body: the original bytes from the cut offset to end of file, copied in
   binary (line endings preserved; arcs, tool changes, temperature changes and
   the end block stay). Before each resumed layer marker one
   `SET_PRINT_STATS_INFO TOTAL_LAYER=<total> CURRENT_LAYER=<label>` line is
   inserted so Mainsail shows the layer and checkpoints of a resumed print
   keep Klipper's exact executing layer.
4. The original `START_PRINT` block, thumbnails and start macros are not
   replayed. The original file is only read.

`resume_meta.json` stores `resume_filename`, `original_filename`,
`original_size`, `cut_offset`, `cut_line`, `body_start_offset`, `resume_size`,
`strategy`, `resume_layer`, `resume_layer_index`, `total_layer`,
`layer_count`, `last_layer_fallback`, `resume_count`, timestamps and the
preamble summary. While a resumed print runs,
`original_position = cut_offset + max(0, resume_file_position - body_start_offset)`.

## Tests

`files/k1os_powerloss_test.py` runs with plain `python3` (no Moonraker/Klipper,
no third-party modules) and is executed by the recipe's `do_compile`, which
also runs `python3 -m py_compile` on the component and the CLI:

```sh
python3 k1os_powerloss_test.py k1os_powerloss.py k1os-powerloss k1os_powerloss.cfg
```

Coverage:

- atomic store, quarantine of corrupt/wrong-schema/unsafe checkpoints, missing
  file, resume metadata validation, path/filename safety (traversal, absolute
  paths, backslashes, symlink escapes), resume filename generation;
- scanner and cut selection for Cura-style (`;LAYER:n`, absolute E),
  OrcaSlicer-style (`;LAYER_CHANGE`, `;Z:`, `SET_PRINT_STATS_INFO`, `M83`,
  arcs), PrusaSlicer-style (`;LAYER_CHANGE` only), mixed markers, CRLF files,
  files without layer markers, start-block positions, last-layer fallback,
  stats-vs-file layer handling and background layer index lookup;
- generated preamble: heating/waiting, homing temperature clamp, mesh macro,
  safe Z, prime/retract, fan, `M220`/`M221`, mode/E/feedrate restore,
  temperature fallback, mesh-macro disable, syntax check of every generated
  line, byte-exact body and inserted stats lines, position mapping;
- failure cases: missing original, non-resumable positions, no partial resume
  file left behind;
- fake Moonraker/Klipper harness: state machine (start, periodic unchanged
  skip, layer change, pause/unpause, complete, cancelled, cancelled vs error,
  new print supersedes old checkpoint), restart notification once, runtime
  enable/disable, manual checkpoint, discard, status;
- resume flow: start confirmation, rollback on refused or unconfirmed start,
  busy printer refusal, missing original, repeated resume with mapped
  positions and `resume_count`, cleanup of resume file on completion,
  corrupt/unsafe checkpoint quarantine, `auto_resume`, `enabled: false`;
- CLI: `--help`, offline `status`/`--json`/corrupt handling, `discard
  --offline`, unreachable Moonraker error, and live commands against a local
  fake HTTP server (paths, methods, bodies, error propagation);
- macros/config: every macro/remote method pairing, internal mesh macro, no
  digits in macro names, all endpoints registered, config defaults.

## Limitations and risks

Read these before relying on a resume for a valuable print.

- **Resume is experimental and manual by default.** It lifts Z, homes X/Y
  only, then probes Z at a mesh node with print-head clearance from the
  printed bounds and purge line, correcting the Z reference by the saved mesh
  height at that point; it refuses to resume when no such spot exists or no
  probe is configured. It assumes the Z axis did not slip while power was off
  and that the saved mesh matches the bed at resume time. Make sure the part
  is still firmly attached, that the nozzle is clean, and that nothing on the
  bed has shifted. A cooled part can have warped or detached. Check the first
  resumed layer carefully.
- **Lost or redone layers.** With Klipper layer stats (`layer_source: stats`)
  the partially printed layer is abandoned and printing restarts at the next
  layer: the topmost partial layer may have a gap. Without layer stats the
  containing layer is restarted from its start: that layer may be printed
  twice where it was already laid down, causing local over-extrusion. Klipper
  dispatches G-code slightly ahead of execution (zklippy reads ahead further
  in its own buffer), so "file position" and the exact number of lost or
  repeated moves (typically millimetres to about a layer) are approximate.
- **Start block is not replayed.** Only the preamble described above runs.
  Anything a custom `START_PRINT` leaves in Klipper state that the body relies
  on is not restored: `SAVE_GCODE_STATE`/`RESTORE_GCODE_STATE` pairs,
  `SET_GCODE_VARIABLE` values, skew correction, Z tilt/thermal adjustments,
  `SET_VELOCITY_LIMIT`, pressure-advance overrides unless in config, extruder
  or fan naming assumptions, `SET_HEATER_TEMPERATURE` tweaks, etc. Speed factor,
  extrusion factor, feedrate, fan speed, absolute/relative XYZ/E, the absolute E
  coordinate, temperatures and the saved `default` bed mesh are restored.
- **Bed mesh.** The resume does not regenerate a mesh. It reads the saved
  `default` profile (`points`/`mesh_params`) from Klipper to choose a mesh
  node and correct the Z reference by `MESH_Z` there, then the helper macro
  loads that same `default` profile. On Datel OS the stock start saves its
  full/adaptive mesh there; if no `default` profile exists, `MESH_Z` is 0 and
  the resume still probes the free spot. `resume_mesh_macro` must be empty if
  `powerloss.cfg` is not included in the Klipper configuration.
- **Object exclusion is lost.** Excluded objects are printed again; object
  definitions from the start block are not replayed (`EXCLUDE_OBJECT_START`
  auto-defines objects as layers run, without polygons/centres).
- **Single-extruder E tracking.** Absolute E tracking assumes one extruder;
  tool changes (`T0`, etc.) in the body are copied, and multiple extruders or
  mixing extruders are not tracked per tool. Klipper `G2`/`G3` arcs are tracked
  like `G0`/`G1` for E only.
- **Priming and purge spot.** Priming happens in the air at Z `>= 5` (3 mm
  above the resumed layer) at `(resume_purge_x, resume_purge_y)` = `(10, 10)`
  and then retracts; a small blob may be left on top of the print. Change the
  spot with `resume_purge_x`/`resume_purge_y`, or set `resume_prime_mm: 0`.
- **Temperature fallback.** If the heaters were off at the checkpoint and no
  `M104`/`M109`/`M140`/`M190` appears before the cut, the resume starts without
  heating commands; the print would run cold.
- **The original G-code file must stay in the G-code directory unchanged.**
  Deleting or editing it after the checkpoint makes the resume fail (missing
  file) or produce a cut at the wrong place (same filename, different
  content). No hash is checked.
- **Resume file location.** The generated file is written to the root of
  Moonraker's `gcodes` folder (which on Datel OS is the shared
  `/usr/data/printer_data/gcodes`), so it appears in the stock slot's file
  list while it exists and needs free space roughly equal to the remaining
  G-code. Set `gcodes_dir` if Klipper's `[virtual_sdcard] path` is not
  Moonraker's `gcodes` folder, or `SDCARD_PRINT_FILE` will not find the file.
- **Wear and CPU.** A checkpoint is about 1–2 KB written and fsynced every
  `checkpoint_interval` seconds while printing and moving (roughly 400 writes
  per hour at the default 10 s); raise `checkpoint_interval` (for example 30)
  to reduce eMMC wear. At print start the original file is read once in a
  worker thread to index layers (only layer comment lines are decoded);
  `index_layers: false` skips this (layer then shows as unknown for slicers
  that do not emit `SET_PRINT_STATS_INFO`). Generating the resume file scans
  the whole original once before the resume starts (in a worker thread, so
  Moonraker stays responsive, but a very large file can take some seconds on
  the X2000).
- **auto_resume** moves the printer without confirmation after the delay. Keep
  it off unless the printer is in a safe place.
- **HTTP endpoints** use Moonraker's normal authorization (`trusted_clients`
  in `moonraker.conf`); anyone who can control Moonraker can trigger a resume,
  just like they can start any print.
- **zklippy differences.** The component only uses Moonraker's Python plugin
  API and Klipper G-code (`SDCARD_PRINT_FILE`, `RESPOND`, `M118`, standard
  heater/motion commands, `SET_PRINT_STATS_INFO`, Jinja macros). It does not
  require Python Klipper extras (`save_variables`, `gcode_shell_command`, ...).
  The exact read-ahead of `virtual_sdcard.file_position` in zklippy is not
  controlled here; it only affects the granularity of position-based cut
  selection.

## License

MIT License, part of Datel OS. Original implementation; no code from third-party
power-loss-recovery plugins was copied (the layer-scanning approach and
preamble are written for this project, informed by Klipper/Kalico documented
behavior).
