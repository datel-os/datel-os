# k1os-chamber: opt-in chamber and heat-soak profiles

Material-aware profiles for the K1C enclosure, **off by default**. The K1C has
no chamber heater: it only gets passive heat from the bed and nozzle, and its
rear fan (`chamber_fan` on main MCU `PC0`, shared with `output_pin fan1`) can
only exhaust air. This feature selects sensible chamber/exhaust fan targets and
bounded heat-soak waits for each material. It never heats the chamber itself
and never promises temperatures a passively heated K1C cannot reach.

When disabled (the default) it does nothing: no chamber fan target changes, no
waits, no macros acting. That matters for open-frame K1SE printers too, which
may have no enclosure, chamber fan or chamber thermistor at all. On such a
printer the component still loads and reports "not available"; enabling it
changes nothing and reports why.

## Installed files

| Source (`files/`, recipe) | Installed path | Purpose |
|---|---|---|
| `k1os_chamber.py` | `/usr/share/moonraker/moonraker/components/k1os_chamber.py` | Moonraker component (state, fan policy, soak guard, HTTP + remote methods) |
| `k1os-chamber-moonraker.conf` | `/etc/k1os/moonraker.d/k1os-chamber.conf` | `[k1os_chamber]` fragment, appended once to user's `moonraker.conf` by `k1os-datadir-setup` |
| `k1os_chamber.cfg` | `/usr/share/k1os/chamber.cfg` | Klipper macros; include from `k1os_kalico.cfg` |
| `k1os-chamber-profiles.json` | `/usr/share/k1os/chamber-profiles.json` | Read-only profile table (also read by the CLI) |
| `k1os-chamber` | `/usr/bin/k1os-chamber` | POSIX shell wrapper installed on `PATH` |
| `k1os_chamber_cli.py` | `/usr/libexec/k1os/chamber-cli` | CLI implementation, run by the wrapper |
| `k1os_chamber_test.py` | not installed | Host-side tests, run by the recipe's `do_compile` |
| `k1os-chamber.bb` | recipe | Yocto recipe |

Runtime settings live in `/usr/data/k1os/chamber.env` (created on first enable,
mode 0644, shell-sourceable `key=value`):

```
# k1os-chamber settings (managed by k1os_chamber / k1os-chamber)
enabled=1
profile=ABS
fan_baseline=35
fan_applied=48
```

`fan_baseline` is the `temperature_fan chamber_fan` target captured before the
first change (stock is 35 C); `fan_applied` is the last target set by this
feature. Both are removed when the fan target is restored on disable. If the
feature is disabled while Moonraker is down (CLI fallback), those keys stay and
the component restores the baseline on its next start.

## Enable and use

Over SSH:

```sh
k1os-chamber status            # state, profile, live temperatures
k1os-chamber profiles          # list all profiles and notes
k1os-chamber enable ABS        # enable and select ABS (persists)
k1os-chamber profile PLA       # select another profile (applies its fan policy while enabled)
k1os-chamber profile           # show current state (same as status)
k1os-chamber vent 30           # run the exhaust fan toward 30 C (only when enabled)
k1os-chamber disable           # cancel a soak, restore the fan target (persists off)
```

From Mainsail's console (or slicer start G-code):

```gcode
CHAMBER_STATUS
CHAMBER_ENABLE PROFILE=ABS
CHAMBER_PROFILE NAME=ASA
CHAMBER_PREPARE
CHAMBER_HEAT_SOAK
CHAMBER_VENT TARGET=30
CHAMBER_DISABLE
```

`CHAMBER_ENABLE` / `CHAMBER_PROFILE` take `PROFILE=` / `NAME=` (or `MATERIAL=`);
names are `PLA`, `PETG`, `TPU`, `ABS`, `ASA`, `PA`, `PC` (aliases: `NYLON`,
`PC-BLEND`, `PLA+`). Names are validated in the macro and again in the
component against the shipped profiles; nothing from a name is ever pasted
into G-code.

Enabling applies the selected profile's chamber fan target immediately and
syncs the `_KCHAMBER` macro variables. Selecting a profile while enabled
re-applies the fan policy; selecting while disabled only saves the choice. The
state persists across reboots. Disabling cancels a running soak and restores
the recorded baseline target (for example 35 C) if this feature changed it.
Changing the profile or enabling while disabled does not touch the fan.

## Profiles

All values are in degrees C. `chamber_target_c` is the profile's intended
chamber condition, `chamber_min_c` the minimum worth having before printing (0
= no minimum), `chamber_max_c` the guard limit, and `soak_target_c` /
`soak_timeout_min` drive `CHAMBER_HEAT_SOAK`. The K1C routinely reaches only
about 35-55 C passively; the notes say so honestly.

| Profile | Chamber target / min / max | Fan policy and target | Soak target / timeout | Bed range | Nozzle range |
|---|---|---|---|---|---|
| PLA | 30 / 0 / 40 | exhaust, 30 C | none | 50-60 | 190-220 |
| PETG | 30 / 0 / 42 | exhaust, 30 C | none | 70-85 | 220-260 |
| TPU | 28 / 0 / 38 | exhaust, 28 C | none | 30-50 | 200-240 |
| ABS | 45 / 40 / 55 | hold, 48 C | >= 40 C, 10 min | 95-105 | 240-270 |
| ASA | 45 / 40 / 55 | hold, 48 C | >= 40 C, 10 min | 95-105 | 240-270 |
| PA / Nylon | 45 / 40 / 55 | hold, 50 C | >= 40 C, 12 min | 80-100 | 250-280 |
| PC / PC blend | 50 / 45 / 58 | hold, 52 C | >= 45 C, 15 min | 100-110 | 270-300 |

- **exhaust** sets `SET_TEMPERATURE_FAN_TARGET TEMPERATURE_FAN=chamber_fan
  TARGET=<30-ish>` so the exhaust fan runs above a cool target. The stock
  target is 35 C; PLA/PETG/TPU use 28-30 C to keep the chamber cool and fight
  heat creep.
- **hold** sets a higher target (48-52 C): the temperature fan stays off while
  the chamber warms below the target and only exhausts above it. This replaces
  the stock 35 C target that would otherwise vent the heat away, and caps the
  chamber at the target (also well below the profile's guard limit).
- Honest limits: ABS/ASA ideally want 50-60 C, PA 50-70 C+ and PC 80-120 C.
  A passively heated K1C with the bed at 100 C realistically reaches 40-50 C
  after a long soak. The profiles get the most warmth the hardware can give and
  the notes warn about warping and reduced layer strength for PA/PC.
- K1C bed is rated 100 C (stock config max_temp 115, commonly raised to 120);
  `PC` recommends 100-110 C so only use 110 C with the bed limit raised. K1C
  nozzle maximum is 300 C, which is the top of the PC range.

The JSON file is validated at load: required fields, numeric ranges, soak
target <= guard, hold fan target >= soak target, known aliases. A bad file
disables profile operations with a logged reason; the feature stays off by
default.

## Fan control and baseline restore

Only `SET_TEMPERATURE_FAN_TARGET TEMPERATURE_FAN=chamber_fan TARGET=<C>` is
used on the fan. `output_pin fan1` / `SET_PIN` is never written, because
`fan1` and `chamber_fan` share PC0 through `duplicate_pin_override`; writing
both would fight. `TARGET=0` is accepted by Klipper and means the fan target is
off (the temperature fan forces speed 0).

The profile's fan target is applied directly inside `_KCHAMBER_START`
using the synced macro variables and the Klipper-side profile table, so it
takes effect during the start macro without a Moonraker round trip (Moonraker's `gcode/script` waits for Klipper's
G-code mutex). The component captures the target before the first change
(querying `temperature_fan chamber_fan`), saves it to `chamber.env`, and on
disable restores it if it still differs. Across a reboot, a Moonraker restart,
or a changed `printer.cfg` target, the baseline is reconciled: a config change
becomes the new baseline, while a target this feature set is recognised and
the original baseline is kept.

If the fan target command is rejected (for example the section's `min_temp` /
`max_temp` range is narrower than the profile target, or its `control` is
`curve`, which Klipper does not allow a target change on), enabling stays on,
the error is shown in `CHAMBER_STATUS` / `k1os-chamber status` and logged, the
target is left unchanged, `fan_ok` stays False so `_KCHAMBER_START` does
not repeat the rejected command at print start, and disabling needs no
restore. `CHAMBER_VENT TARGET=<C>` must stay within 0..`fan_target_max`
(default 60 C).

## Heat soak

`CHAMBER_HEAT_SOAK [TARGET=<C>] [TIMEOUT=<minutes>]`:

1. Does nothing with a message when disabled or when the chamber fan/sensor is
   missing; says "needs no heat soak" for profiles with no soak target unless
   both `TARGET=<c>` and `TIMEOUT=<min>` are passed (for example `CHAMBER_HEAT_SOAK
   TARGET=35 TIMEOUT=5` on PLA). `TARGET` above the profile's `chamber_max_c`
   is refused.
2. Evaluates `_KCHAMBER_SOAK_BEGIN`, arms the Klipper-side
   `[delayed_gcode _KCHAMBER_SOAK_TIMER]` with `UPDATE_DELAYED_GCODE ...
   DURATION=<timeout>`, runs `TEMPERATURE_WAIT SENSOR="temperature_sensor
   chamber_temp" MINIMUM=<target> ALLOW_CANCEL=1`, clears the timer and runs
   `_KCHAMBER_SOAK_END` as separate G-code lines (Klipper renders a macro
   template before running it, so the begin/end remote calls must be separate
   macros around the wait). `TEMPERATURE_WAIT` takes the full Klipper config
   section name of a `temperature_sensor`, quoted because it contains a space.
   The delayed timer calls `HEATER_INTERRUPT` at the timeout even if Moonraker
   is restarted or hung, so the wait is bounded on the Klipper side too.
3. Moonraker's soak task started by `k1os_chamber_soak_begin` polls the
   subscribed chamber temperature. It stops the wait with `HEATER_INTERRUPT`
   (the one command Klipper accepts while `TEMPERATURE_WAIT` holds the G-code
   mutex) when:
   - the timeout (profile `soak_timeout_min`, or `TIMEOUT`) expires ->
     `_KCHAMBER_SOAK_END` reports the timeout and the print continues;
   - the chamber exceeds `chamber_max_c` -> `_KCHAMBER_SOAK_END` reports
     it and raises a G-code error (aborts the start) as the over-temperature
     guard.
   When the temperature reaches the target the wait ends by itself and the
   result is reported as reached.
4. It is interruptible: `HEATER_INTERRUPT` (or `CHAMBER_DISABLE` /
   `k1os-chamber disable`, which also restores the fan target) ends the wait
   quietly because of `ALLOW_CANCEL=1`, and the start continues. Emergency stop
   works as always. The timeout is enforced both by the Moonraker soak monitor
   and by the Klipper delayed timer; the over-temperature guard still depends
   on Moonraker. If Moonraker is killed during a wait, the delayed timer ends
   the wait at the configured timeout, or send `HEATER_INTERRUPT` / `M112`.
5. A rejected `soak_begin` (for example a bad target or disabled state) arms a
   0.25 s `HEATER_INTERRUPT` guard so a macro that still reaches
   `TEMPERATURE_WAIT` cannot hang.

`CHAMBER_HEAT_SOAK` only waits for the chamber; it does not turn on heaters.
During a print start the bed and nozzle are already at their print targets
when `_KCHAMBER_BEFORE_PRINT` runs. For a manual soak, heat the bed to the
material's bed temperature first, confirm `CHAMBER_STATUS`, then run
`CHAMBER_HEAT_SOAK`.

## Macros

| Macro | Description |
|---|---|
| `CHAMBER_STATUS` | Show state, selected profile, requirements, live chamber/fan temperatures, current soak state and any warning in the console (via Moonraker `RESPOND`). Off is reported without touching anything. |
| `CHAMBER_ENABLE [PROFILE=NAME]` | Enable chamber profiles and persist; optional profile name selects it too. |
| `CHAMBER_DISABLE` | Disable, persist off, cancel a soak, restore the chamber fan baseline target. |
| `CHAMBER_PROFILE [NAME=NAME]` | Select a profile (`MATERIAL=` accepted); with no name shows status. Invalid names raise a G-code error and never reach Moonraker. |
| `CHAMBER_PREPARE` | Re-apply the current profile's fan target now (only when enabled and available). |
| `CHAMBER_VENT [TARGET=<C>]` | Run the chamber/exhaust fan toward TARGET (default 30 C); only when enabled; recorded as the applied target so disable still restores the baseline. |
| `CHAMBER_HEAT_SOAK [TARGET=<C>] [TIMEOUT=<min>]` | Bounded, interruptible chamber soak wait as described above; only when enabled. |
| `_KCHAMBER` | Variable holder (`enabled`, `available`, `fan_ok`, `profile`, `sensor_name` = full config name `temperature_sensor chamber_temp`, `fan_name`, `chamber_target_c`, `chamber_max_c`, `fan_policy`, `fan_target_c`, `soak_target_c`, `soak_max_c`, `soak_timeout_s`, plus the `profiles` table and `aliases`), kept in sync by the component with `SET_GCODE_VARIABLE`. Default `enabled: False`, `available: False`, `fan_ok: False`; the table is filled when enabled/started. |
| `_KCHAMBER_SOAK_BEGIN`, `_KCHAMBER_SOAK_END` | Internal remote-call wrappers around the wait. |
| `_KCHAMBER_START` | Internal print-start hook: if enabled, selects `MATERIAL=` from the `profiles` table in Klipper, updates `_KCHAMBER` with `SET_GCODE_VARIABLE` synchronously, applies the selected `SET_TEMPERATURE_FAN_TARGET` before homing and tells Moonraker to record/persist the choice. Without `MATERIAL` it applies the current profile's fan policy. Empty when disabled. |
| `_KCHAMBER_BEFORE_PRINT` | Internal pre-print hook: if enabled, available and the profile has a soak target, runs `CHAMBER_HEAT_SOAK`; otherwise empty. |

No macro uses `gcode_shell_command`, `save_variables`, Python template `!`
lines or shell calls. Internal macro names contain no digits after the leading
underscore, so Klipper does not split them into traditional commands.

## Integration into `k1os_kalico.cfg`

Include the macros once (wildcard is safe too):

```ini
[include /usr/share/k1os/chamber.cfg]
```

Two hook lines are needed; both are no-ops when the feature is disabled
(`k1os-kalico-config` adds them only to unmodified stock macros and leaves
macros the user has edited alone):

- In **`CX_ROUGH_G28`**, after `M104 S{p.g28_ext_temp}` and before `G28`:

  ```gcode
  {% if 'gcode_macro _KCHAMBER_START' in printer %}
    _KCHAMBER_START MATERIAL={params.MATERIAL|default('')}
  {% endif %}
  ```

  Without `MATERIAL` this applies the current profile's fan policy as soon as
  the bed/nozzle targets are set, before homing. If the slicer's start G-code
  passes `MATERIAL=<filament>` in `START_PRINT` (for example
  `START_PRINT EXTRUDER_TEMP=250 BED_TEMP=100 MATERIAL=ABS`), `_KCHAMBER_START`
  chooses the matching profile from the Klipper-side `profiles` table,
  updates `_KCHAMBER`'s profile/soak/fan variables synchronously and applies
  its fan target before homing; Moonraker is then only notified to record and
  persist the choice (no G-code waits behind `START_PRINT`). Because the
  variables are updated inside the same start macro, `_KCHAMBER_BEFORE_PRINT`
  sees the selected material's soak target and timeout. An unknown material
  logs a warning through Moonraker and keeps the current profile.
  `k1os-kalico-config` also adds the `MATERIAL=` pass-through to an unmodified
  stock `START_PRINT` macro (a custom `START_PRINT` is left alone; add
  `MATERIAL={params.MATERIAL|default('')}` to its `CX_ROUGH_G28` call by
  hand).

- In **`CX_PRINT_DRAW_ONE_LINE`**, after the `M190`/`M109` block and before
  `SAVE_GCODE_STATE NAME=_k1os_purge`:

  ```gcode
    _KCHAMBER_BEFORE_PRINT
  ```

  By then bed and nozzle are at print temperature, so a profile soak waits for
  the chamber before the purge line.

Without these hooks the manual macros, CLI and status still work, and enabling
still applies the profile fan target, but automatic print-start policy and
soak do not run.

## CLI

`k1os-chamber [--api-url URL] [--env-file PATH] [--profiles-file PATH] [--json] COMMAND`

- `status` - state, profile and live temperatures; falls back to saved settings
  if Moonraker is unreachable.
- `profiles` - list profiles and notes (from the JSON file or HTTP).
- `profile [NAME]` - show state, or validate and save/apply NAME.
- `enable [PROFILE]` - enable (and optionally choose PROFILE).
- `disable` - disable and restore the fan target; offline it only marks
  `enabled=0` and leaves the baseline keys for the component to restore.
- `vent [TARGET]` - set the chamber fan to TARGET (needs Moonraker).
- `help`.

Defaults: Moonraker `http://127.0.0.1:7125` (overridable with `K1OS_CHAMBER_API`
or `K1OS_MOONRAKER_URL`), env `/usr/data/k1os/chamber.env`
(`K1OS_CHAMBER_ENV`), profiles `/usr/share/k1os/chamber-profiles.json`
(`K1OS_CHAMBER_PROFILES`). Exit codes: 0 success, 1 API/IO error, 2 invalid
argument/profile. If Moonraker is unreachable, `enable`, `disable` and
`profile` write the env file atomically and say the change takes effect when
Moonraker starts.

## Moonraker config and HTTP API

`/etc/k1os/moonraker.d/k1os-chamber.conf` (auto-appended once):

```ini
[k1os_chamber]
enabled: false
```

Options in `[k1os_chamber]`:

| Option | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Default state only when `chamber.env` has no `enabled=` line (afterwards env persists the state) |
| `env_file` | `/usr/data/k1os/chamber.env` | persistent settings |
| `profiles_file` | `/usr/share/k1os/chamber-profiles.json` | read-only profile JSON |
| `fan_section` | `chamber_fan` | `[temperature_fan ...]` section name |
| `sensor_section` | `chamber_temp` | `[temperature_sensor ...]` section name |
| `fan_target_max` | `60.0` | upper clamp/validation for profile/vent targets (C) |
| `vent_target` | `30.0` | default `CHAMBER_VENT` target (C) |

If `fan_section` / `sensor_section` are changed, the macros receive the names
through synced variables (`fan_name`, `sensor_name`).

HTTP endpoints (also used by the CLI; POST bodies are JSON or query args):

| Method | Path | Body | Result |
|---|---|---|---|
| GET | `/server/k1os/chamber/status` | - | status object including `enabled`, `profile`, `profile_info`, `fan`, `soak`, `lines` |
| GET | `/server/k1os/chamber/profiles` | - | `default`, `aliases`, `profiles`, `error` |
| POST | `/server/k1os/chamber/enable` | `{"profile": "ABS"}` optional | status |
| POST | `/server/k1os/chamber/disable` | - | status |
| POST | `/server/k1os/chamber/profile` | `{"name": "ABS"}` | status |
| POST | `/server/k1os/chamber/vent` | `{"target": 30}` optional | status |

Remote methods registered for Klipper `action_call_remote_method`:
`k1os_chamber_status`, `k1os_chamber_enable`, `k1os_chamber_disable`,
`k1os_chamber_profile`, `k1os_chamber_vent`, `k1os_chamber_prepare`,
`k1os_chamber_soak_begin`, `k1os_chamber_soak_end`. Remote method errors and
rejections are logged and sent to the console as `Chamber: ...` messages.

## Tests

`k1os-chamber.bb` runs `sh -n k1os-chamber` and
`python3 k1os_chamber_test.py ${WORKDIR}` in `do_compile`. The tests use only
the Python standard library (Jinja2 template render checks run when Jinja2 is
available and are skipped otherwise) and cover:

- profile JSON validation, required materials, ranges and bad-file rejection;
- static macro checks: required macros, `_KCHAMBER` defaults (`enabled:
  False`), synced variable set, no shell/`save_variables`/`SET_PIN`/`M106`,
  Jinja block balance, guard around the start hooks; optional Jinja2 render of
  the start/soak/profile macros in disabled and enabled states;
- default-disabled component behavior: no env file, no G-code, no fan change,
  no macro variable writes, status works, soak/vent refused and guarded;
- enable/profile/alias/invalid-name rejection, G-code injection rejection,
  fan target policy, baseline capture and restore, vent, idempotent disable,
  profile changes while disabled;
- persistence across reboot, Moonraker restart and a changed printer baseline;
  pending restore left by an offline CLI disable;
- K1SE-like printer without chamber fan/sensor; rejected fan target error;
- soak monitor timeout, reached, over-limit guard, natural completion,
  disable-during-soak interrupt and bad-target guard;
- CLI against a local fake HTTP server (requests, JSON output, server errors,
  no fallback writes on server errors) and offline saved-settings fallback.

Latest local run (Windows host, Python 3.13, Jinja2 3.1.6 for the render
checks): 257 checks passed, 0 failed; `sh -n k1os-chamber` passed (Git sh);
`python -m py_compile` passed for all three Python files.

## Limitations and risks

- **No active chamber heating.** Chamber temperatures are whatever the bed,
  nozzle and enclosure produce; exhaust can only cool. PA and PC in particular
  will not reach the chambers their datasheets assume. Profiles are honest
  starting points, not guarantees of warp-free or full-strength prints.
- **Hardware dependency.** Fan control and soak need both
  `temperature_fan chamber_fan` and `temperature_sensor chamber_temp`. If
  either is missing (for example an open-frame K1SE), nothing is changed and
  status says which object is missing.
- **Moonraker is required for material selection, fan changes, restore and
  the soak over-temperature guard.** Klipper macros read synced variables and
  run `TEMPERATURE_WAIT`; the Klipper delayed timer bounds a soak timeout even
  when Moonraker is gone, but the over-temperature interrupt, baseline
  capture/restore and console status live in the Moonraker component. If
  Moonraker stops during a soak wait, the timer ends it at the timeout, or send
  `HEATER_INTERRUPT` / `M112`; the feature can be disabled via CLI offline,
  with restore deferred to the next component start.
- **Over-temperature guard aborts the start.** During a soak, exceeding the
  profile's `chamber_max_c` interrupts the wait and `_KCHAMBER_SOAK_END`
  raises a G-code error. A timeout only warns and continues.
- **`SET_TEMPERATURE_FAN_TARGET` support.** It works for `watermark` and PID
  temperature fans; Klipper rejects a target change on `control: curve`, and a
  target outside the section's `min_temp`/`max_temp` is rejected. The error is
  reported and the target left unchanged. If stock configuration differs (for
  example a narrower temperature range), use `CHAMBER_VENT` values inside it
  or adjust the profile targets.
- **Enabling changes the fan target right away** and the selected profile
  policy persists through prints until disabled. Disabling restores the
  baseline captured before the first change; if the user changed the target
  externally while enabled, the component adopts an unrecognised target as the
  new baseline on the next policy application.
- **Profiles are read-only on the printer** (squashfs root). Preferences are
  limited to enable state, selected profile and baseline in `chamber.env`;
  editing the profile table means rebuilding or overlaying
  `/usr/share/k1os/chamber-profiles.json`.
- **Bed temperature rating.** The K1C bed is rated 100 C; the PC profile
  lists 100-110 C (110 C needs the stock `max_temp` limit raised). Stay within
  what the printer's heater and thermistor configuration allows.
- **Start hooks are required for automatic behavior.** The image includes
  `k1os_kalico.cfg` with `_KCHAMBER_START` and `_KCHAMBER_BEFORE_PRINT` in
  `CX_ROUGH_G28` / `CX_PRINT_DRAW_ONE_LINE`; existing configurations receive
  the hooks through `k1os-kalico-config` only when those macros are still the
  stock ones. A user-modified macro is left alone, so add the hooks by hand if
  you want automatic print-start behavior on a custom macro.
- **Tests are host-side.** Hardware behavior (`SET_TEMPERATURE_FAN_TARGET`,
  `TEMPERATURE_WAIT ... ALLOW_CANCEL=1`, `HEATER_INTERRUPT` during a wait,
  macro variable sync) was checked against the extracted Klipper docs and
  zklippy strings, not run on the printer.

## License and attribution

MIT, part of Datel OS. The Moonraker component follows the conventions of
Datel OS's own `k1os_stream` / `k1os_slot` components; the Klipper macros use the
remote-method pattern of `k1os_buzzer.cfg`. No third-party code was copied;
Klipper/Kalico GPL configuration text was consulted only for command syntax.
