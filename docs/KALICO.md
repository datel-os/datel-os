# Kalico and the MCU firmware

Datel OS prints with zklippy, Kalico's host ported to one Zig binary, and loads open firmware into all three MCUs. Kalico's own Python host, Creality's Klipper and the stock MCU firmware are not part of the image.

## Components

| Part | Source | Notes |
|---|---|---|
| Host | [datel-os/datel-zklippy](https://github.com/datel-os/datel-zklippy), branch `main` | zklippy: Kalico's host ported to Zig module by module, with the same G-code, the same messages to the MCUs and the same Moonraker API, in one binary instead of Python. Built by the image with `-Dk1 -Doptimize=ReleaseFast` |
| Kalico | [pellcorp/kalico](https://github.com/pellcorp/kalico), branch `nov2026` | Kalico with the K1 additions: strain gauge probe (`load_cell_probe`, `hx711s`), MCU bootloader entry. zklippy is its port; the image takes Kalico's example configs and docs from it (`kalico-common`), not its Python host |
| MCU firmware | [datel-os/datel-kalico-firmware](https://github.com/datel-os/datel-kalico-firmware), branch `feat/nov2026`: pellcorp's `nov2026` plus twelve commits | Creality's GD32 port, built with the `gcc-arm-none-eabi` toolchain from meta-arm, with the header the Creality bootloader expects. The fork puts the scheduler back to upstream (a timer that is already late shuts the MCU down; Creality's port moved it 2 µs ahead and carried on), drops the port's debug counters and links with GCC 13 |
| Flashing | `k1os-mcu-update` (own) | Talks to the Creality serial bootloader on all three ports at once right after boot, writes a firmware only when the version differs, then starts the application |
| Configuration | `k1os-kalico-config` (own) | Converts the stock `printer.cfg` once on the first start, backup next to it as `config.creality-<date>` |
| Pause, resume, filament runout | `/usr/share/k1os/pause_resume.cfg` (own) | Replaces the stock `PAUSE` and `RESUME`; included from printer.cfg by `k1os-kalico-config`, also in a configuration converted earlier. `RESUME` of a running print does nothing; with an empty filament sensor it asks first (`RESUME FORCE=1` goes on without filament). When the filament passes the inlet's sensor the print goes on until about 100 mm are left in the tube (`runout_distance`), then pauses with a dialog; the new filament pushes the rest out. After that `RESUME` primes and leaves 20 s to clean the nozzle. A print with an empty sensor does not start, it asks (`SDCARD_PRINT_FILE FORCE=1` starts) Both filament sensors get `debounce_delay: 1.0` in printer.cfg unless they have one: a contact that opens for less than a second is no runout |

MCUs: mainboard GD32F303xE (`/dev/ttyS7`, 921600 baud since the firmware of version 223: `/usr/share/k1os/mcu_baud.cfg`, included from printer.cfg by k1os-kalico-config, overrides the stock 230400 and gives zklippy 230400 as `fallback_baud` for an older firmware that runs until the next power-on), nozzle GD32F303xB (`/dev/ttyS1`), bed leveling GD32E230x8 (`/dev/ttyS9`), both at 230400 baud. Why 921600: with phase correction a print needs 20-25 KB/s to the main MCU, more than 230400 baud (23 KB/s) carries; 921600 is exact on both ends (the X2000 divides 24 MHz by 26, the GD32F303 60 MHz by 65).

Firmware updates happen only on a cold start: the bootloader waits about 15 s after power-on, and a running Klipper cannot be sent into it. After a plain reboot the MCUs keep the firmware they have and `k1os-mcu-update` logs them as skipped; it knows a reboot by the kernel's line about the SoC's last reset (`reset status RSR=… power-on` after a power-on; a restart and the watchdog read differently) and then probes each port for about 2 s instead of 20 s, so the boot does not wait for bootloaders that cannot answer. The bed MCU keeps streaming sensor frames after the host is gone, so its port is never quiet; the probe takes only a plausible version string as a bootloader answer.

## The host: zklippy

`klipper.service` runs `/usr/share/klipper/zklippy` with `printer.cfg`, `klippy.log` and Moonraker's socket, as Kalico's host was run. It runs as a real-time task (`SCHED_FIFO` 20), above every other process and below the kernel's interrupt threads, locks its memory at start (`zklippy: memory locked (mlockall)` in `klippy.log`) and reads the G-code a megabyte ahead in a thread of its own, so that writes to the eMMC do not stall it. zklippy reports `/usr/share/klipper` as `klipper_path`: Moonraker serves Klipper's example configs and docs from there, as with Kalico.

Kalico's Python host is not in the image. The way back to it is the other slot or version 0.7.0.

## What the configuration conversion does

- Removes `prtouch_v2`, `custom_macro`, `fan_feedback` and Creality's EEPROM module `bl24c16f` with `[mcu rpi]`, the Linux host MCU that only the EEPROM used. Datel OS runs no host MCU.
- Switches the Z endstop to `probe:z_virtual_endstop`.
- Includes `k1os_kalico.cfg` with the probe, the mesh, replacements for Creality's commands (`CX_PRINT_LEVELING_CALIBRATION`, `CX_PRINT_DRAW_ONE_LINE`, `PRTOUCH_READY`, …), the timelapse macros and the Twitch macros.
- Seeds the `SAVE_CONFIG` block with values measured on one K1 unless stock already has them: `[load_cell_probe]` counts_per_gram 116.7, `[input_shaper]` X ei 42.2 Hz, Y mzv 53.2 Hz. The printer homes and meshes right after flashing; your own calibration is recommended.
- Leaves the load cells' `reference_tare_counts` out. It is every printer's own: with the reference K1's value a K1C read 19.5 kg and a K1 SE 25 kg on an empty bed, and `force_safety_limit` stopped the homing. `k1os-first-tare` measures it on the first start (`LOAD_CELL_CALIBRATE TARE=true SAVE=true`, then `SAVE_CONFIG`) when Klipper is ready and idle; the file `.k1os-tare-pending` in the configuration's directory says it is still to be done.
- Takes the place of the wipe pad from the stock `[prtouch_v2]` (`clr_noz_*`) into `_K1OS_PARAMS`: the K1's is at Y 221-223, the K1C's and the K1 SE's at Y 225-226, the K1 Max's at Y 303-305.
- Takes the mesh's corners and number of points from the stock `[bed_mesh]`, and from them the bed's centre, where `ACCURATE_HOME_Z` probes: 5 to 215 mm and 110, 110 on the K1, 5 to 295 mm and 150, 150 on the K1 Max.
- Drops the Z homing speeds of the stock file. The K1 Max's has them (10 mm/s, then 1 mm/s), and they would win over the probe's 3 mm/s. No probing move aims more than 5 mm below the bed, as on the K1; the K1 Max's file allows 10.
- Everything else that differs between the printers (belts, limits, fans, the bed heater) stays as the stock files have it.
- On every start, rewrites a load cell tare saved as one number into one value per strain gauge, which Kalico `nov2026` requires (`reference_tare_counts has 1 values, expected 4` otherwise). The sum is divided evenly, so the total stays the same; `LOAD_CELL_CALIBRATE` replaces the shares with measured ones. The file from before the change is kept as `printer.cfg.single-tare`. An image with the older Kalico cannot read the new form: before switching back to one, copy that file over `printer.cfg`.

## Calibration

1. **Load cell:** in the Mainsail console `LOAD_CELL_DIAGNOSTIC`, then `LOAD_CELL_CALIBRATE` with a weight of about 6 kg: `TARE`, `CALIBRATE GRAMS=6000`, `ACCEPT`, `SAVE_CONFIG`. The values live in the `#*#` block of `printer.cfg`, not in `k1os_kalico.cfg`.
2. **Probe and mesh:** `G28`, `PROBE_ACCURACY`, set the probe `z_offset`, `BED_MESH_CALIBRATE`. The probe runs at 3 mm/s, the same as the Z homing speed, so homing and the mesh share one reference.
3. **Input shaper:** `SHAPER_CALIBRATE` does not work on the printer: the fit needs more RAM than the K1 has, the process is killed and Klipper waits for it forever (`systemctl restart klipper` recovers). Record instead and fit on the computer:

```
G28
TEST_RESONANCES AXIS=X OUTPUT=raw_data
TEST_RESONANCES AXIS=Y OUTPUT=raw_data
```

```bash
PRINTER=root@<ip> tools/shaper-fit.sh
```

Write the result into the `SAVE_CONFIG` block.

4. **Phase correction:** after the input shaper, with the printer idle: `G28`, then `PHASE_CORRECTION_CALIBRATE`. It moves X and Y one motor at a time at about ten speeds between 36 and 324 mm/s (motor speed) around the centre at Z10 and records the toolhead's accelerometer: about 12 minutes. It ends with a summary per motor ("in-run estimate -97 %": the measured error before and after) and saves `phase_correction/profile.json` next to `printer.cfg`; the correction is on from then on. `PHASE_CORRECTION_STATUS` shows the tables, `PHASE_CORRECTION_DISABLE` / `_ENABLE` switch them, `PHASE_CORRECTION_CLEAR` forgets them. A change of a driver's run current or microsteps turns it off until the next calibration. With the correction on, zklippy needs about twice the CPU in a print (about a quarter of one core on the K1).

## Fans

| Name | Function |
|---|---|
| `fan0` | Part cooling (nozzle board) |
| `fan1` | Chamber fan with the filter (rear) |
| `fan2` | Auxiliary side fan |
| `mainboard_fan` | Pin PB2 of the main MCU, together with the hotend fan: it runs while the nozzle is above 40 °C |

`M106 P<n>` maps 1:1, so OrcaSlicer's auxiliary fan `P2` is right; the exhaust `P3` is routed to `fan1`. The `output_pin` sliders in Mainsail send raw PWM: `fan1` spins from about 50/255, `fan2` from about 180/255.

### Fan speed

The hotend fan and the mainboard fan have a tachometer, and `rpm` in the status of `heater_fan hotend_fan` and `heater_fan mainboard_fan` is the measured speed. Measured on a K1: about 12,000 rpm and 3,800 rpm. The chamber, auxiliary and part cooling fans have none in Creality's configuration.

| Fan | Pin | Tachometer |
|---|---|---|
| hotend fan | `nozzle_mcu:PB5` | `nozzle_mcu:PB4` |
| mainboard fan | `PB2` of the main MCU | `PC6` of the main MCU |

The pins are the same in the stock configurations of the K1, K1C, K1 SE and K1 Max. `/usr/share/k1os/fan_tachometer.cfg` gives each fan a section of its own, where stock switches both as one pin; they still run together, above 40 °C at the nozzle. `k1os-kalico-config` includes the file from `printer.cfg`, but only when the fans there are as in the stock file.

- **A print pauses when one of the two stands still** (`_FAN_WATCH` in the same file): three readings in a row below 1,000 rpm, about 7 s. The nozzle is switched off, a dialog names the fan and the buzzer sounds. `RESUME` heats again and goes on; if the fan still stands, the print pauses again.
- *Resume without* in the dialog goes on without watching until Klipper restarts. To leave the watching off for good, put a `#` before the include of `fan_tachometer*.cfg` in `printer.cfg`; the fans then run as in the stock file and report no speed.
- A fan is not watched without a running print, nor while a macro or a heating (`M109`) runs: G-code waits for those.
- Do not write `tachometer_pin` into `printer.cfg` itself. Both slots share that file, and Datel OS up to 1.9.0 does not start Klipper with it.
- `[fan_feedback]` from stock stays removed: zklippy has no such module.

## Known behaviour

- Steps go out three seconds ahead. Kalico `nov2026` generates steps only 0.45 to 0.70 s ahead of the MCU's clock; a stall of its main thread longer than that ends the print with `MCU shutdown: Timer too close`, and on the K1's two slow CPUs stalls of 0.6 to 2.1 s were recorded. Datel OS patches it to plan 4 s of moves and send steps 3.00 to 3.25 s ahead. A pause, a cancel or a change of the speed factor therefore takes effect about two seconds later than on stock Kalico; `M112` stops at once.
- The bed strain gauges measure only on demand. Kalico `nov2026` reads the four HX711 at 80 samples per second around the clock, which on the K1 was more than half of the 13.8 % of a CPU that an idle Klipper used. Datel OS patches it to measure during a tare, a probe, a homing move, a calibration or while an API client reads `load_cell/dump_force`, and for 5 s after; idle Klipper then uses 3.3 %. The first tare after a pause takes 2 s longer (the gauges warm up), the timestamps of the samples are anchored at the first sample after a start (they were 29 ms late otherwise, 0.09 mm at the probing speed), and `printer.load_cell_probe.force_g` and the other force values exist only while the sensor measures; `LOAD_CELL_READ` works at any time.
- A connect leaves Klipper's count of invalid bytes at zero. On every connect Kalico `nov2026` holds the port at 115200 baud for 150 ms (a sequence that takes an AVR programmer out of its mode), and a microcontroller that was not reset, as after a reboot of the host, goes on sending its reports at 230400 baud meanwhile. What arrived just before the rate went back stayed in the buffer, and the session skipped it together with the report after it: `bytes_invalid` of the main MCU read 14 to 21 after about one connect in forty, and after one in four on a host as busy as during a boot. Datel OS patches Kalico to read the port until the line is quiet before the session starts: 0 of 400 connects had such bytes then. A connect takes 3.5 ms longer.
- After a warm restart from stock into Datel OS the main MCU stays in shutdown and Kalico reports "Can not update MCU 'mcu' config as it is shutdown". One `FIRMWARE_RESTART` fixes it, and `k1os-mcu-recovery` sends it at boot for this error only, twice at most. It does not happen on a normal start or between two Datel OS slots.
- Going back to stock: stock reflashes its own MCU firmware on the next cold start.
- Licensing: Kalico and the firmware are GPL-3.0. The pellcorp/creality repository (installer, configuration fragments, `mcu_util.py`) has no license, so nothing is taken from it; the flasher and the configuration conversion are Datel OS's own.
