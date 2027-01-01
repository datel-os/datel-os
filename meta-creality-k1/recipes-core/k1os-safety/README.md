# k1os-safety — safety supervisor and fan status for Datel OS

Out-of-box safety monitoring for the Creality K1/K1C using only the printer's
stock sensors and hardware: the chamber thermistor, main MCU temperature
sensor, heater temperatures and PWM duty (`extruder`, `heater_bed`), MCU serial
statistics, Klipper availability and the on-board buzzer. It runs inside
Moonraker as the `k1os_safety` component (root, Python 3.12), logs to the
journal and `/usr/data/k1os/log/safety.log`, warns through the buzzer and the
Klipper console. By default it only monitors and warns (`critical_action:
none`): automatic critical actions are opt-in so thresholds can be checked
over real prints, including ABS. When `heaters_off` is enabled it runs
`TURN_OFF_HEATERS` once per critical episode; if that queued G-code has not
finished after `heaters_off_fallback_seconds` (default 3 s; opt-in action) and heaters are
still commanded on, it falls back to Klipper's direct `emergency_stop` webhook.
It never sends motion commands.

Fan RPM is reported per fan where Klipper has a tachometer value: the hotend
and mainboard fans report `rpm` when `fan_tachometer.cfg` is active, while the
chamber, side and part cooling fans report null (unavailable). `FAN_STATUS`,
`FAN_HEALTH`, `k1os-safety fans` and `/server/k1os/safety/fans` show each
fan's `rpm` or `unavailable` and never invent RPM. Fan-stop reactions belong
to the separate `_FAN_WATCH` macro (it pauses a print when a watched fan
stops); this supervisor does not alert or act on fan RPM. Hardware pins and
config warnings are in
[`docs/KALICO.md`](../../../docs/KALICO.md#fan-speed).

MIT License, part of Datel OS.

## Files and install paths

| Source file | Installed path |
|---|---|
| `files/k1os_safety.py` | `/usr/share/moonraker/moonraker/components/k1os_safety.py` |
| `files/k1os-safety` | `/usr/bin/k1os-safety` |
| `files/k1os-safety-moonraker.conf` | `/etc/k1os/moonraker.d/k1os-safety.conf` (`[k1os_safety]`) |
| `files/k1os_safety.cfg` | `/usr/share/k1os/safety.cfg` |
| `files/k1os_safety_test.py` | build-host test, run by `do_compile` |

Recipe: `k1os-safety.bb` (same style as `k1os-buzzer.bb`, `inherit allarch`).

Integration:

- Add `k1os-safety` to `IMAGE_INSTALL`.
- `/etc/k1os/moonraker.d/k1os-safety.conf` is appended once to
  `moonraker.conf` by `k1os-datadir-setup` when the `[k1os_safety]` section is
  missing (existing printers need that section added once, then restart
  Moonraker).
- Include `/usr/share/k1os/safety.cfg` from `k1os_kalico.cfg`; a wildcard
  `[include /usr/share/k1os/safety*.cfg]` works with older slots that lack the
  file. Existing printers need the include once, then `FIRMWARE_RESTART`.

Runtime files: `/usr/data/k1os/safety.env` (persisted overrides) and
`/usr/data/k1os/log/safety.log` (rotated at 256 KiB to `safety.log.1`).

## Defaults

Defaults live in `[k1os_safety]` (`k1os-safety-moonraker.conf`); overrides in
`safety.env` take precedence and are re-read on every poll, so edits apply
without restarting Moonraker.

| Setting | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Monitoring on. `false` pauses alerts and actions. |
| `poll_interval` | `1.0` s | Klipper status poll period (0.5–10 s). |
| `critical_action` | `none` | `none` (warnings/alerts only, default), `heaters_off` (`TURN_OFF_HEATERS`, with fallback below) or `emergency_stop` (direct Klippy `emergency_stop` webhook); opt-in, once per critical episode. |
| `dry_run` | `false` | Log/announce the action that *would* run; send no G-code. |
| `buzzer` | `true` | `/usr/bin/k1os-beep error` on critical, `attention` on warning (once when raised/escalated/eased; repeats do not beep). |
| `console` | `true` | `RESPOND TYPE=echo` console lines (SAFETY_* commands always answer). |
| `fan_proxy_hints` | `true` | Informational chamber-hot/fan-off hint only; never an alert or action. |
| `chamber_warn` / `chamber_crit` | `60` / `70` °C | Chamber thermistor; skipped if the object is absent (e.g. K1 SE). |
| `chamber_hyst` | `2.0` °C | Hysteresis to clear/ease. |
| `mcu_warn` / `mcu_crit` | `75` / `85` °C | Main MCU temperature (`temperature_sensor mcu_temp`); GD32F303 operating range is up to 85 °C. |
| `mcu_hyst` | `3.0` °C | Hysteresis. |
| `overshoot_warn` / `overshoot_crit` | `+15` / `+25` °C | Heater above target while target > 0, must persist `overshoot_seconds`. |
| `overshoot_seconds` / `overshoot_hyst` | `3.0` s / `3.0` °C | Persistence and hysteresis for overshoot. |
| `overshoot_min_power` / `overshoot_min_rise` | `0.05` / `3.0` °C | When heater power is at or below `overshoot_min_power`, a temperature above target is normal cool-down while within `overshoot_min_rise` °C of the temperature when the target was lowered (or of the first low-power reading). A heater stuck on climbs past that allowance and is caught after `overshoot_seconds`; START_PRINT's 225/220 → 140 °C probing cool-down is not alarmed. |
| `undershoot_delta` / `undershoot_power` | `20` °C / `0.9` | Heater at least this far below target at/above this power. |
| `undershoot_seconds` / `undershoot_min_rise` | `30` s / `3` °C | Warning only if the temperature rose less than `min_rise` over the window (avoids normal heat-up false alarms). |
| `undershoot_target_extruder` / `undershoot_target_bed` | `150` / `60` °C | Minimum target before the stuck rule applies. |
| `sensor_fault_seconds` | `3.0` s | Bad/missing temperature reading must persist this long. |
| `disconnect_warn_seconds` | `20` s | Klipper not-ready time before a warning. |
| `warn_repeat_seconds` / `crit_repeat_seconds` | `300` s | Re-notify interval for unacknowledged active alerts. |
| `action_cooldown_seconds` | `15` s | Minimum time between critical actions when a new episode starts. |
| `heaters_off_fallback_seconds` | `3.0` s | `heaters_off` waits this long for queued `TURN_OFF_HEATERS`; if it has not finished and heaters are still commanded on (or state cannot be queried), the direct `emergency_stop` webhook is called. `0` checks immediately; max 60 s. |
| `mcu_stats`, `mcu_invalid_delta`, `mcu_retransmit_delta`, `mcu_hold_seconds` | `true`, `5`, `100`, `60` s | Optional low-confidence serial warnings; baseline resets on counter reset/reconnect. |
| `log_max_bytes` | `262144` | Log rotation threshold (one `.1` backup). |

Config-only keys (not overridden in `safety.env`): `beep_cmd`
(`/usr/bin/k1os-beep`), `log_file` (`/usr/data/k1os/log/safety.log`),
`env_file` (`/usr/data/k1os/safety.env`).

Invalid config or env values fall back with a warning in the log. A
cross-invalid pair (e.g. `chamber_warn` above `chamber_crit`) resets that pair
to defaults in `moonraker.conf`; in `safety.env` it ignores all env overrides
for that load. The CLI refuses to persist invalid or cross-invalid values.
The component validates env overrides against the `[k1os_safety]` base; the
offline CLI validates against the built-in defaults.

## Monitoring rules and actions

- **Chamber high** `chamber_high`: warning ≥ `chamber_warn`, critical ≥
  `chamber_crit`, with hysteresis. Only if `temperature_sensor chamber_temp`
  exists and reads a finite value; absent on a K1 SE-like config means silent
  skip.
- **MCU high** `mcu_high`: same pattern for `temperature_sensor mcu_temp`.
- **Heater overshoot** `extruder_overshoot` / `heater_bed_overshoot`: only
  while target > 0, with hysteresis; the warning/critical limit must hold for
  `overshoot_seconds`; critical escalates after the critical excess holds for
  the same time. When power is at or below `overshoot_min_power`, an
  above-target temperature is treated as cool-down while within
  `overshoot_min_rise` (default 3.0 °C) of the temperature when the target was
  lowered (or of the first low-power reading); this prevents `START_PRINT`'s
  intentional 225/220 → 140 °C nozzle cool-down (including a slow residual
  rise of a few degrees) from turning into `TURN_OFF_HEATERS` at print start,
  while a heater stuck on climbs past the allowance and is caught after the
  normal hold time.
- **Heater stuck/undershoot** `extruder_stuck` / `heater_bed_stuck`
  (**warning only**): target ≥ the heater's minimum, temperature ≤
  target − delta, power ≥ threshold continuously for `undershoot_seconds`, and
  temperature rise over the window < `undershoot_min_rise`. Requires a rise
  qualifier so normal heat-up does not alert; Klipper's `verify_heater` remains
  the primary protection.
- **Sensor health** `extruder_sensor`, `heater_bed_sensor`, `chamber_sensor`,
  `mcu_temp_sensor`: missing/malformed/out-of-plausible-range reading
  persisting `sensor_fault_seconds`. Extruder/bed faults are **critical** while
  the heater is requested (target > 0 or power > 0.05), otherwise warning.
  Missing/absent optional chamber or MCU sensors never alert.
- **Klipper link** `klippy_disconnected` (warning): Klipper not ready for
  `disconnect_warn_seconds`. While Klipper is away, sensor-based alerts and the
  action latch are cleared (data is unknown); after reconnect conditions are
  evaluated afresh.
- **MCU serial** `mcu_comm:<name>` (warning): `bytes_invalid` or
  `bytes_retransmit` increase by the configured delta since the last baseline.
  Clears after `mcu_hold_seconds` without a new increase.
- **Thermal fan hint** (not an alert): when `chamber_high` is active and
  `temperature_fan chamber_fan` / `output_pin fan1` is commanded off, status
  and `FAN_HEALTH` mention it. This is a thermal hint, not proof of a fan
  fault; no fan failure is claimed.

Notification/action behaviour:

- Warning/critical raise, escalation and de-escalation notify once (log,
  optional `RESPOND`, optional buzzer). Active unacknowledged alerts repeat
  every `warn_repeat_seconds` / `crit_repeat_seconds` (log + console, no
  buzzer). `SAFETY_ACK` marks active alerts acknowledged (no more repeats until
  they clear or escalate).
- On any critical alert, the engine takes the configured `critical_action`
  **once per critical episode**, then latches. The default
  `critical_action: none` only logs/announces the alert and records no last
  action; `heaters_off` and `emergency_stop` are opt-in. `dry_run` logs and
  announces the configured action without sending G-code. If the G-code fails,
  the latch is released and the action is retried after
  `action_cooldown_seconds`. When no critical alert is active the latch clears
  (`action_reset`); a later critical condition acts again after the cooldown.
- Actions only ever run `TURN_OFF_HEATERS` (via `klippy_apis.run_gcode`) or
  Klippy's emergency stop; no motion commands, no `M112`. `heaters_off` waits
  `heaters_off_fallback_seconds` for the queued G-code; if it has not completed
  and any heater still has target > 0 or power > 0.05 (or Klipper cannot be
  queried), the supervisor calls the direct `emergency_stop` webhook, which
  bypasses the G-code queue. The action detail and `last_action.escalated`
  record that fallback; if no heater is on, the queued command is cancelled and
  no emergency stop is needed. The supervisor never disables Klipper's own
  protections.
- Events are logged to the journal (`k1os_safety: ...`) and appended to
  `/usr/data/k1os/log/safety.log` (`timestamp [LEVEL] message`), rotating to
  `.1` when `log_max_bytes` is reached. Console messages are sanitized for
  `RESPOND MSG="..."` and truncated at 380 characters.

## Macros (`/usr/share/k1os/safety.cfg`)

| Macro | Description |
|---|---|
| `SAFETY_STATUS` | Show supervisor state, active warnings/alerts, latch/last action and limits. |
| `SAFETY_ACK` | Acknowledge active warnings/alerts and stop repeat notifications. |
| `SAFETY_ENABLE` | Turn the supervisor on; persists `enabled=true` in `safety.env`. |
| `SAFETY_DISABLE` | Pause the supervisor (no alerts or actions); persists `enabled=false`. |
| `FAN_STATUS` | Show commanded fan outputs and per-fan `rpm` where Klipper reports it, or `unavailable` where `rpm` is null. |
| `FAN_HEALTH` | Per-fan measured RPM or unavailable list, plus thermal fan hints; no fan-RPM alerts/actions here. |

All macros are one `action_call_remote_method(...)` call to the component.

## Command line (`/usr/bin/k1os-safety`)

```
k1os-safety status [--json]      # live state from Moonraker; offline shows persisted settings
k1os-safety fans [--json]        # commanded fan outputs + per-fan rpm/unavailable
k1os-safety ack                  # acknowledge active warnings/alerts (requires Moonraker)
k1os-safety enable               # enable + persist (offline: writes safety.env)
k1os-safety disable              # pause + persist (offline: writes safety.env)
k1os-safety config [--json]      # effective defaults + safety.env overrides
k1os-safety set KEY VALUE        # persist an override (also KEY=VALUE form)
k1os-safety unset KEY            # remove an override
```

Global options `--url URL` and `--env-file PATH` (or `K1OS_SAFETY_URL`,
`K1OS_SAFETY_ENV`) override the Moonraker base URL (default
`http://127.0.0.1:7125`) and env path. `set`/`unset`/offline `enable`/`disable`
write `safety.env` atomically (0644, comment/unknown lines preserved); the
running component reloads within one poll interval. Online `enable`/`disable`
POST to the component, which persists the change. No shell is invoked and no
untrusted strings reach Klipper; JSON is produced by `json.dumps`.

## Fan status, API and feedback

`FAN_STATUS`, `FAN_HEALTH`, `k1os-safety fans [--json]` and `GET
/server/k1os/safety/fans` report the commanded fans (`fan0`/`fan1`/`fan2`,
`heater_fan`/`temperature_fan`/`output_pin` fields as present) with `rpm`,
`tach_available` and `tach_reason` on each fan entry in `commanded`.
`heater_fan hotend_fan` and `heater_fan mainboard_fan` report measured `rpm`
when `fan_tachometer.cfg` is active; `rpm` is null and `tach_available` false
where Klipper reports no tachometer (chamber, side and part cooling fans, or
a configuration whose fans are not wired as in the stock file). The old
printer-wide `tach_available`/`tach_reason` fields are gone. No RPM is
fabricated and this supervisor does not alert or act on fan RPM; the separate
`_FAN_WATCH` macro pauses a print when a watched hotend or mainboard fan
stops. `fan_proxy_hints` adds only an informational chamber-hot/fan-off hint,
never an alert or action. Hardware tach inputs are hotend `nozzle_mcu:PB4` and
mainboard `PC6`; do not add `tachometer_pin` or `[fan_feedback]` to
`printer.cfg` (both slots share that file, and releases up to 1.9.0 do not
start Klipper with `tachometer_pin`; the converter removes `[fan_feedback]`).
Details are in [`docs/KALICO.md`](../../../docs/KALICO.md#fan-speed).

HTTP API (Moonraker, localhost:7125):

- `GET /server/k1os/safety` and `GET /server/k1os/safety/fans` return the
  current status / per-fan commanded and rpm state as JSON.
- `POST /server/k1os/safety/ack`, `POST /server/k1os/safety/enable` and
  `POST /server/k1os/safety/disable` acknowledge or persist enable/disable and
  return the updated status.

## Tests

```
python3 files/k1os_safety_test.py files/k1os_safety.py files/k1os-safety \
        files/k1os_safety.cfg files/k1os-safety-moonraker.conf
```

The recipe runs this in `do_compile` on the build host. It covers the pure
engine (idle, chamber/MCU warning/critical hysteresis, overshoot/persistence,
stuck/undershoot and rise qualifier, sensor faults, MCU statistics, disconnect,
rate limiting, ack, cooldown/latch, dry-run/none/emergency_stop/action-failure),
component integration with fake Moonraker/klippy (G-code assertions, status
JSON, K1 SE-like configs, malformed values, log rotation, env reload and
persistence failure, ack/enable/disable), CLI offline persistence and online
HTTP parsing against a localhost test server, and static checks of the macros,
config fragment and recipe install paths. No printer or serial port is touched.

## Limitations and risks

- **Not a substitute for Klipper's protections**: `verify_heater`, thermal
  shutdown, MCU shutdown and `max_extrude_cross_section` stay primary. This is
  a supervisor layered on Moonraker-visible state sampled once per second, so
  it can miss fast transients and is blind while Moonraker or Klipper is down
  (only the disconnect warning remains).
- **Thermal proxies, not fan RPM**: chamber/MCU/heater checks cannot prove a
  fan failed. A hotend fan stall may show up later as heater anomaly, clogs or
  heat creep; chamber overheating with the chamber fan off is only a hint.
- **Automatic critical actions are opt-in.** The default `critical_action:
  none` only warns and alerts, because the thresholds have not yet been
  validated over a broad set of real prints (including ABS). Setting
  `heaters_off` turns heaters off and can escalate to emergency stop if the
  queued command is stuck; a false critical will cancel heating and an
  escalation shuts down the MCU/print. Set `critical_action`/`dry_run`/
  `heaters_off_fallback_seconds` or per-threshold settings deliberately.
  Chamber warning at 60 C can occur on long high-temperature prints in a warm
  room (warning only).
- **Stuck/undershoot is heuristic and warning-only**; normal heat-up is guarded
  by the rise qualifier, but unusual heater setups may need tuning.
- **MCU serial warnings are low-confidence**; thresholds are deliberately
  conservative and never trigger actions.
- Writing `safety.env` requires `/usr/data/k1os` to be writable; the component
  falls back to in-memory enable/disable and logs the write failure.
- Fan tach feedback is per fan: hotend/mainboard report rpm only when
  `fan_tachometer.cfg` is active; other fans report unavailable. Fan-stop
  handling is in `_FAN_WATCH`, not in this supervisor; see
  `docs/KALICO.md#fan-speed`.
