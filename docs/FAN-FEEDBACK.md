# Fan tachometer feedback on Datel OS

## Conclusion

**Direct fan-RPM feedback is not available on Datel OS today, and no safe,
in-scope way to query the stock tachometer inputs was found.** No fan RPM is
fabricated anywhere in Datel OS.

- Stock Creality Klipper implemented a proprietary side channel: the host
  extra `fan_feedback` plus the MCU commands `config_fancheck` /
  `query_fancheck` and the `fan_status` response in `src/fan_check.c`.
- The open MCU firmware used by Datel OS (the open MCU firmware source recorded in the mcu-firmware recipe, branch
  `feat/nov2026`) does **not** implement `fancheck`. It does implement and
  enable Klipper's generic pulse counter (`config_counter` /
  `query_counter`), so the MCU half of generic fan tachometry exists.
- `zklippy` (the Kalico host ported to Zig, shipped as a binary) contains no
  `fan_feedback`, `fan_status`, `query_fancheck`, `fan_check`,
  `pulse_counter`, `config_counter`, `query_counter`, `FrequencyCounter`,
  `tachometer_ppr` or `tachometer_poll_interval` support. It only has the
  generic `fan` / `heater_fan` / `temperature_fan` modules and the
  `tachometer_pin` option name. The host half of both paths is missing.
- Datel OS's `k1os-kalico-config` deliberately drops the stock `[fan_feedback]`
  section when converting `printer.cfg`.
- The tach pins are MCU GPIOs (nozzle MCU `PB4`, main MCU `PC6`), not Linux
  GPIOs. zklippy owns the MCU serial ports, Python extras cannot be loaded
  into it, and no shell-command extra exists, so Moonraker/Python cannot
  query the pins behind zklippy's back.

What Datel OS provides instead is honest **commanded** fan telemetry:
`k1os_safety` status, the `FAN_STATUS` / `FAN_HEALTH` macros and
`k1os-safety fans` show the commanded duty of the fans Klipper knows about,
state the tachometer reason, and offer a conservative thermal hint when the
chamber is hot with the chamber fan commanded off. That is a hint, never a
fan-failure claim.

## Hardware: fans and tachometer pins

Sources: K1C stock configuration in
[`CrealityOfficial/K1_Series_Klipper`](https://github.com/CrealityOfficial/K1_Series_Klipper/tree/e09f36e6ada60e5467b0bef731a96263b5d8095b/config/K1C_CR4CU220812S12)
(`printer.cfg`, `printer_params.cfg`), Datel OS's `docs/KALICO.md` Fans table,
and `meta-creality-k1/recipes-printer/kalico/files/k1os-kalico-config`.

| Function | Klipper object / pin | Notes |
|---|---|---|
| Part cooling fan | `output_pin fan0`, nozzle MCU `PB8` (inverted, PWM, 10 ms cycle) | Has no tach on K1C (stock `fan0_pin` is the throat fan; `nozzle_mcu:PB3` is commented out as the K1/K1 Max model-fan tach). |
| Chamber / exhaust fan | `output_pin fan1` and `temperature_fan chamber_fan`, both on main MCU `PC0` | Datel OS's converter routes Orca's `P3` exhaust to `fan1`/`chamber_fan`; no tachometer object. |
| Auxiliary side fan | `output_pin fan2`, main MCU `PB1` | No tach in stock K1C config. |
| Hotend / throat fan + mainboard (backplane) fan | `[multi_pin heater_fans] pins: nozzle_mcu:PB5,PB2` â†’ `[heater_fan hotend_fan]`, `heater: extruder`, `heater_temp: 40` | `PB5` is the nozzle-board hotend fan; `PB2` (main MCU) is the mainboard fan. Both switch on together above 40 Â°C; not PWM-controlled separately. |
| Throat/hotend fan tach | nozzle MCU `PB4` | Stock `[fan_feedback] fan0_pin: nozzle_mcu:PB4 # throat fan`. |
| Backplane/mainboard fan tach | main MCU `PC6` | Stock `[fan_feedback] fan1_pin: PC6 # backplane fan`. |
| Chamber thermistor | `temperature_sensor chamber_temp`, main MCU `PC5` | Also the `temperature_fan chamber_fan` sensor. |
| MCU internal temperature | `temperature_sensor mcu_temp` (`temperature_mcu`) | No fan relation. |

Stock K1C `printer_params.cfg`:

```ini
[fan_feedback]
# fan0_pin: nozzle_mcu:PB3 # model fan
fan0_pin: nozzle_mcu:PB4 # throat fan
fan1_pin: PC6 # backplane fan
print_delay_time: 5
current_delay_time: 2
```

K1/K1 Max variants use the same `fan0_pin: nozzle_mcu:PB4` / `fan1_pin: PC6`
for throat and backplane; community configs also wire `nozzle_mcu:PB3` for the
model/part fan tach on those models. The K1C stock config uses only `PB4` and
`PC6`.

`docs/KALICO.md` confirms the Datel OS mapping: `fan0` part cooling, `fan1`
chamber fan with filter, `fan2` auxiliary side fan, mainboard fan on main MCU
`PB2` in `[multi_pin heater_fans]` together with the hotend fan (runs while
the nozzle is above 40 Â°C). `k1os-kalico-config` lists `fan_feedback` in
`DROP_SECTIONS`.

## What stock Creality Klipper did

Both halves were Creality-specific and are not upstream Klipper/Kalico:

1. **Host extra** `klippy/extras/fan_feedback.py` (official repo commit
   [`e09f36e`](https://github.com/CrealityOfficial/K1_Series_Klipper/blob/e09f36e6ada60e5467b0bef731a96263b5d8095b/klippy/extras/fan_feedback.py);
   also fetched at commit `2a4ee4128299dc38f5dd49edec3b63f6b440e0a3`):
   - Reads `fan0_pin` â€¦ `fan4_pin`, allocates an MCU OID per MCU, and sends
     `config_fancheck oid=â€¦ fan_num=5 fan0_pin=â€¦ pull_up0=â€¦ â€¦ fan4_pin=â€¦
     pull_up4=â€¦`.
   - Registers the MCU response handler for `fan_status`.
   - A reactor timer sends `query_fancheck oid=%c which_fan=%c` every
     `current_delay_time` (2 s) when not printing and `print_delay_time` (5 s)
     while `print_stats.state == "printing"`.
   - Publishes the `fan_feedback` status object (`fan0_speed` â€¦
     `fan4_speed`), a webhook endpoint `get_cx_fan_status`, and the G-code
     command `QUERY_FAN_CHECK`.
   - It is a separate side channel: these values never populate the standard
     Klipper fan `rpm` field used by `[fan]` / `[heater_fan]` tachometers.

2. **MCU command** `src/fan_check.c` (same official commit,
   [`src/fan_check.c`](https://github.com/CrealityOfficial/K1_Series_Klipper/blob/e09f36e6ada60e5467b0bef731a96263b5d8095b/src/fan_check.c);
   listed unconditionally in `src/Makefile` as `fan_check.c`):
   - Implements `config_fancheck`, `query_fancheck`, the `fan_status` response
     (`fan0_speed` â€¦ `fan4_speed`), and a scheduler task that samples up to
     five GPIO inputs in parallel.
   - The sample window is about 37 ms; the source comments say it detects
     roughly 1800â€“48000 rpm (maximum 30 pulses, pulse-width filtering).
   - A pin not included in `which_fan` gets speed `0`, so a tach with no
     pulses (or a disconnected tach) reads `0`.

Creality's printer services poll the host status and raise fault code 109
("throat fan running abnormal", sub-code 10) when the throat fan tach reports
0 rpm while it should run; public reports describe the control service pausing
or cancelling the job in response. That fault path is part of the stock
Creality service stack, not of Klipper's `verify_heater`.

Datel OS removed this path for good reasons: zklippy does not implement the
host extra and the open MCU firmware does not implement the MCU commands.
Re-adding the stock `[fan_feedback]` section would at best be ignored or fail
config validation, and at worst could prevent Klipper from starting if zklippy
rejects the unknown section or unknown MCU command. It is intentionally not
present in Datel OS's converted configuration.

## What the open MCU firmware has

Source: the pinned open MCU firmware tree recorded in `meta-creality-k1/recipes-printer/k1-mcu-firmware/k1-mcu-firmware_git.bb`.
Datel OS's `docs/KALICO.md` says the image uses branch `feat/nov2026`
(pellcorp's `nov2026` plus the K1C firmware tree's commits). Inspected at
`feat/nov2026` commit `72b044b313d097ab78ddc4f4ec43ed1313f2e70a`
("Board firmware version in the data dictionary; K1 versions 224, 228, 223");
`main` was at `7925aef9f3df20e6b9bec4d154f912ec8631b3d5`.

- Searching `src/`, `klippy/`, `config/` and `docs/` for `fan_feedback`,
  `fancheck`, `config_fancheck`, `query_fancheck`, `fan_status`, `fan_rpm`,
  `SET_FAN_SETPOINT` gives **zero** matches. There is no `src/fan_check.c`
  and no `fan_status` response. The stock `config_fancheck` /
  `query_fancheck` MCU commands cannot work with this firmware.
- The generic Klipper pulse counter **is** present and enabled:
  - `src/pulse_counter.c`: `config_counter oid=%c pin=%u pull_up=%c`
    (lines 61â€“62) and `query_counter oid=%c clock=%u poll_ticks=%u
    sample_ticks=%u` (lines 75â€“76); it polls `gpio_in_read()` from a timer,
    so no hardware timer capture is required.
  - `src/Makefile:16`: `src-$(CONFIG_WANT_PULSE_COUNTER) += pulse_counter.c`.
  - `.config.mcu:79`, `.config.noz:79` and `.config.bed:77` all set
    `CONFIG_WANT_PULSE_COUNTER=y`; `src/Kconfig:335` defines
    `WANT_PULSE_COUNTER` ("Support measuring fan tachometer GPIO pins").
  - `src/gd32/gpio.h` provides `gpio_in_setup` / `gpio_in_read` used by the
    counter.
- So the MCU firmware could serve Klipper's generic fan-tachometer protocol
  (`config_counter` / `query_counter`) on `nozzle_mcu:PB4` or `PC6`, and
  Klipper's open-source `FanTachometer` / `FrequencyCounter` (`fan.py`,
  `pulse_counter.py`) would compute `rpm` from it. That protocol is **not**
  Creality's `fancheck`, and the open firmware has no autonomous tach
  monitoring or shutdown logic of its own.

## What zklippy supports

`zklippy` is built from the the zklippy source tree (not
publicly accessible), so this is binary inspection of
`/usr/share/klipper/zklippy` from the Datel OS rootfs (5,015,104 bytes) plus the
public Datel OS docs. Printable-ASCII string counts in that binary:

| String | Count | Reading |
|---|---:|---|
| `fan_feedback`, `fan_status`, `query_fancheck`, `config_fancheck`, `fancheck` | 0 | No stock fan-feedback status, webhook, G-code command or lookup. |
| `fan_rpm`, `SET_FAN_SETPOINT` | 0 | No dedicated RPM field or setpoint command. |
| `pulse_counter`, `config_counter`, `query_counter`, `FrequencyCounter` | 0 | No generic Klipper pulse-counter extra or MCU commands. |
| `tachometer_ppr`, `tachometer_poll_interval` | 0 | No fan tachometer setup/calculation code. |
| `tachometer_pin` | 2 | Config option name string only (parser/key tables). |
| `extras.fan.PrinterFan`, `extras.heater_fan.PrinterHeaterFan`, `extras.temperature_fan.TemperatureFan` | 1 each | Standard fan objects/commands are ported. |
| `TURN_OFF_HEATERS` (3), `RESPOND` (2), `M112` (3) | â€” | Safety actions/console used by `k1os_safety` exist. |

Interpretation:

- zklippy cannot send `config_fancheck` / `query_fancheck`, cannot parse the
  `fan_status` response, and cannot expose `fan_feedback` or
  `QUERY_FAN_CHECK`. Porting only the Python host module would not help: it
  would need zklippy support and open-firmware `fancheck` support (which does
  not exist).
- zklippy has no `pulse_counter` / `FrequencyCounter` / `tachometer_ppr` /
  `tachometer_poll_interval` implementation, so it cannot issue
  `config_counter` / `query_counter` to the (capable) open firmware. The
  presence of the `tachometer_pin` option name means a `[fan]` /
  `[heater_fan]` section that mentions it may be parsed, but there is no
  timer/counter path in the binary to produce an RPM value. Whether zklippy
  ignores `tachometer_pin`, reports `rpm: null`, or rejects it was not tested
  on hardware; it is not a usable tach path either way. Adding it to the
  shipped config was therefore not attempted.
- Current Datel OS fans are `output_pin fan0` / `fan1` / `fan2` and
  `heater_fan hotend_fan` over `multi_pin` (`nozzle_mcu:PB5`, `PB2`).
  `output_pin` has no tachometer option in Klipper, and a single
  `heater_fan` over a multi-pin object can carry at most one tachometer pin
  (so `PB4` could be attached to `hotend_fan` only if the host had tach
  support; `PC6` for the backplane fan would need a separate fan object or
  host support for extra tachs). This is a further reason a config-only
  change cannot deliver both stock tach channels.
- Datel OS's metrics daemon (`k1os-metrics`) reads `fan_speed` ratios for
  `output_pin` / `temperature_fan` / `heater_fan` objects; it does not, and
  cannot, export fan RPM on this image.

Why there is no Python or Moonraker workaround:

- zklippy loads no Python extras and owns the three MCU serial ports
  (`/dev/ttyS7` main, `/dev/ttyS1` nozzle, `/dev/ttyS9` bed); Moonraker only
  talks to it through its API socket.
- Kalico/zklippy has no `shell_command` extra in this image, and there is no
  supported way for a Moonraker component to inject MCU commands.
- `PB4` and `PC6` are GPIOs on the GD32 MCUs, not SoC pins exposed to Linux;
  they cannot be sampled from user space while zklippy owns the MCUs.
- `k1os_safety` therefore treats fan RPM as unavailable and only reads
  commanded outputs through Klipper status.

## What Datel OS does instead

- **Commanded fan telemetry** (not RPM): `k1os_safety` queries every fan-like
  Klipper object present (`output_pin fan*`, `temperature_fan *`, `fan`,
  `fan_generic *`, `heater_fan *`, `controller_fan *`) and exposes the
  commanded value/speed:
  - `FAN_STATUS` macro â†’ `k1os_fan_status` remote method â†’ one `RESPOND` line
    with commanded percentages and the tachometer unavailable reason.
  - `FAN_HEALTH` macro â†’ `k1os_fan_health` remote method â†’ states that
    RPM-based fan fault detection is unavailable and prints any thermal hint.
  - `k1os-safety fans [--json]` and `k1os-safety status` on the command line.
  - HTTP `GET /server/k1os/safety/fans` (also included as `fans` in
    `GET /server/k1os/safety`).
- **Thermal fan hint** (informational only): when `chamber_high` is active
  and `temperature_fan chamber_fan` (or `output_pin fan1`) is commanded at or
  below 5 %, status includes a hint that the chamber is hot with the
  chamber/exhaust fan commanded off. It is explicitly labeled a thermal hint,
  not proof of a fan fault, and triggers no alert or action. It can be
  disabled with `fan_proxy_hints: false`.
- **Indirect safety monitoring**: the `k1os_safety` supervisor watches chamber
  temperature, main MCU temperature, heater overshoot/stuck conditions, sensor
  health, Klipper availability and MCU serial statistics. These are indirect
  proxies only:
  - A stopped hotend fan does not directly raise any alert. It may later
    contribute to heat creep/clogs or heater anomalies, which the heater
    rules or Klipper's `verify_heater` may catch.
  - A stopped chamber fan may show up only as chamber temperature rising
    toward the configured 60/70 Â°C warning/critical thresholds, with the
    `FAN_HEALTH` hint.
  - Heater anomalies can have many causes (tuning, ambient, thermistor,
    heater cartridge); they are not proof of fan failure.
  - `verify_heater`, thermal shutdown and MCU shutdown remain the primary
    protections. No RPM-based fan-failure detection is claimed.

## Future options

1. **zklippy upstream change (smallest MCU side already exists):**
   port Klipper's `pulse_counter` extra / `FanTachometer` to Zig and expose
   `rpm` in the fan status objects. The open firmware already answers
   `config_counter` / `query_counter` with `CONFIG_WANT_PULSE_COUNTER=y`.
   Then configure `tachometer_pin: nozzle_mcu:PB4` (2 pulses/revolution
   default) on the hotend fan object, and give the mainboard fan tach `PC6`
   its own fan object or extend zklippy to support a second tach (today
   `[multi_pin heater_fans]` switches `PB5` and `PB2` together from one
   `heater_fan`). Test on hardware at 0/25/50/100 % duty, spin-up from cold,
   disconnected tach and stalled rotor before enabling any alert; then add an
   RPM rule to `k1os_safety` (e.g. warning when a heater is hot and commanded
   fan is on but RPM stays below a threshold for several samples) with
   hysteresis and rate limiting. Verify that low duty on `fan0`/`fan1`/`fan2`
   (which have no tach wired on K1C) does not produce false thresholds.
2. **Port Creality's fancheck path** to both zklippy and the open MCU firmware
   (reimplement from the public Creality source; keep GPL-3.0 attribution for
   firmware code and confirm licensing for any host code). Expose
   `fan_feedback` in status for the safety component. This gives the closest
   match to stock fault code 109 semantics, but requires host + MCU changes
   and has the stock 1800 rpm lower detection bound (good for the ~10â€“16k rpm
   hotend/backplane fans, not for slow fans).
3. **MCU-side autonomous fan watchdog** in the open firmware: use the existing
   edge-counting approach to shut down heaters (or force MCU shutdown) if a
   critical fan's tach is missing while heaters are on. This would protect
   even when the host is hung, but needs careful spin-up grace, PWM/duty
   handling, and testing on all three MCUs; it is a firmware feature, not a
   Moonraker one.
4. **External tach hardware:** a small USB/serial microcontroller or a
   Linux-accessible SoC GPIO with optocoupler/level shifter on the fan tach
   line, publishing RPM through a dedicated daemon/serial protocol to
   Moonraker. It requires wiring/hardware modification, isolation, and a new
   OS component; it is not out-of-the-box and was not attempted.
5. **What not to do:** do not infer RPM from commanded PWM, do not copy the
   stock `[fan_feedback]` section into the config without host+firmware
   support, and do not turn chamber-temperature or heater behavior into a
   claimed fan-failure detector. Thermal proxies are diagnostics, not RPM
   measurement.

## Evidence index (checked 2026-12-26)

- Creality stock Klipper:
  - Repository: <https://github.com/CrealityOfficial/K1_Series_Klipper>
    (commit `e09f36e6ada60e5467b0bef731a96263b5d8095b` on `main` when checked).
  - `klippy/extras/fan_feedback.py` (also present at commit
    `2a4ee4128299dc38f5dd49edec3b63f6b440e0a3`).
  - `src/fan_check.c`, `src/Makefile` (`fan_check.c` entry).
  - `config/K1C_CR4CU220812S12/printer.cfg` and `printer_params.cfg`
    (`[fan_feedback]`, fan objects, thermistors).
  - `config/K1_MAX_CR4CU220812S12/printer_params.cfg` (K1 Max pin map).
- Community context for stock fault code 109 and generic tachometer configs:
  - meteyou/creality-k1 `klipper/config/addons/fans.cfg` and
    `printer_params.cfg` (standard `tachometer_pin` on `[fan]`,
    `[controller_fan]`, `[heater_fan coldend]`).
  - TekOnline, "Creality K1 Max Error 0109: Throat Fan Fault" (documents
    `fan_feedback` status, `QUERY_FAN_CHECK`, and code 109 behavior).
  - Thrashin gist "Creality k1 attempting to update mainsail, klipper and
    other" (stock config snippet with `[fan_feedback]` pins).
- Open MCU firmware:
  - Source: the pinned open MCU firmware tree recorded in `meta-creality-k1/recipes-printer/k1-mcu-firmware/k1-mcu-firmware_git.bb`.
  - Branch `feat/nov2026` commit
    `72b044b313d097ab78ddc4f4ec43ed1313f2e70a` (see `docs/KALICO.md`);
    `main` commit `7925aef9f3df20e6b9bec4d154f912ec8631b3d5` at check time.
  - `src/pulse_counter.c` (lines 61â€“62, 75â€“76), `src/Makefile` (line 16),
    `.config.mcu` / `.config.noz` / `.config.bed`
    (`CONFIG_WANT_PULSE_COUNTER=y`), `src/Kconfig`, `src/gd32/gpio.h`.
  - `git grep -i -E 'fan_feedback|fancheck|fan_status|fan_rpm'` over `src`,
    `klippy`, `config`, `docs`: no matches.
- Datel OS repository/image:
  - `docs/KALICO.md` (Fans table; `k1os-kalico-config` removes
    `fan_feedback`).
  - `meta-creality-k1/recipes-printer/kalico/files/k1os-kalico-config`
    (`DROP_SECTIONS` includes `fan_feedback`).
  - Rootfs binary `/usr/share/klipper/zklippy`: ASCII string counts in the
    table above. the zklippy source tree is not public, so no
    source-level claim is made.
  - `meta-creality-k1/recipes-core/k1os-safety/` (component, CLI, macros and
    tests implementing the commanded-only status and thermal hint).

Method: shallow clone/fetch of the public firmware repository, `git grep`,
and an ASCII string scan of the zklippy binary; no printer or serial access
was used for this investigation. A live tach test was therefore not possible;
any future config change using `tachometer_pin` must be validated on hardware
before shipping. No serial numbers, MAC addresses, IP addresses or credentials
are included in this document.
