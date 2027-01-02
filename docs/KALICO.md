# Kalico and the MCU firmware

Datel OS prints with zklippy, Kalico's host ported to one Zig binary, and loads open firmware into all three MCUs. Kalico's own Python host, Creality's Klipper and the stock MCU firmware are not part of the image.

## Components

| Part | Source | Notes |
|---|---|---|
| Host | [datel-os/datel-zklippy](https://github.com/datel-os/datel-zklippy), branch `main` | zklippy: Kalico's host ported to Zig module by module, with the same G-code, the same messages to the MCUs and the same Moonraker API, in one binary instead of Python. Built by the image with `-Dk1 -Doptimize=ReleaseFast` |
| Kalico | [pellcorp/kalico](https://github.com/pellcorp/kalico), branch `nov2026` | Kalico with the K1 additions: strain gauge probe (`load_cell_probe`, `hx711s`), MCU bootloader entry. zklippy is its port; the image takes Kalico's example configs and docs from it (`kalico-common`), not its Python host |
| MCU firmware | [datel-os/datel-kalico-firmware](https://github.com/datel-os/datel-kalico-firmware), branch `feat/nov2026`: pellcorp's `nov2026` plus twelve commits | Creality's GD32 port, built with the `gcc-arm-none-eabi` toolchain from meta-arm, with the header the Creality bootloader expects. The fork puts the scheduler back to upstream (a timer that is already late shuts the MCU down; Creality's port moved it 2 µs ahead and carried on), drops the port's debug counters and links with GCC 13 |
| Flashing | `k1os-mcu-update` (own) | Before Klipper starts, compares the version of each MCU's firmware with the image's and writes a new one through Creality's serial bootloader only when they differ |
| Configuration | `k1os-kalico-config` (own) | Converts the stock `printer.cfg` once on the first start, backup next to it as `config.creality-<date>` |
| Pause, resume, filament runout | `/usr/share/k1os/pause_resume.cfg` (own) | Replaces the stock `PAUSE` and `RESUME`; included from printer.cfg by `k1os-kalico-config`, also in a configuration converted earlier. `RESUME` of a running print does nothing; with an empty filament sensor it asks first (`RESUME FORCE=1` goes on without filament). When the filament passes the inlet's sensor the print goes on until about 100 mm are left in the tube (`runout_distance`), then pauses with a dialog; the new filament pushes the rest out. After that `RESUME` primes and leaves 20 s to clean the nozzle. A print with an empty sensor does not start, it asks (`SDCARD_PRINT_FILE FORCE=1` starts). Both filament sensors get `debounce_delay: 1.0` in printer.cfg unless they have one: a contact that opens for less than a second is no runout |
| Filament change, `M600` | `/usr/share/k1os/filament_change.cfg` (own) | For a colour change at a layer: in OrcaSlicer's preview right-click the layer, *Add custom G-code*, `M600`. The print pauses and a dialog on the screen and in Mainsail offers *Unload*, *Load* and *Resume*; nothing is unloaded by itself. *Load* again pushes another 80 mm through when the old colour still comes out. `M600` of a paused print shows the dialog again, without a print it does nothing. An `M600` of your own in `gcode_macro.cfg` or `printer.cfg` takes its place |
| CFS, `T0` to `T3` | `/usr/share/k1os/cfs.cfg` with `cfs_k1.cfg` or `cfs_max.cfg` (own) | Changes the filament with Creality's four-filament box. Off until turned on from the touch screen, which offers it only with the box on USB (Moonraker's `k1os_cfs.py`). Simulated only: [CFS-SUPPORT.md](CFS-SUPPORT.md) |

MCUs: mainboard GD32F303xE (`/dev/ttyS7`, 921600 baud since the firmware of version 223: `/usr/share/k1os/mcu_baud.cfg`, included from printer.cfg by k1os-kalico-config, overrides the stock 230400 and gives zklippy 230400 as `fallback_baud` for an older firmware that runs until the next power-on), nozzle GD32F303xB (`/dev/ttyS1`), bed leveling GD32E230x8 (`/dev/ttyS9`), both at 230400 baud. Why 921600: with phase correction a print needs 20-25 KB/s to the main MCU, more than 230400 baud (23 KB/s) carries; 921600 is exact on both ends (the X2000 divides 24 MHz by 26, the GD32F303 60 MHz by 65).

Firmware updates work after any kind of start. `k1os-mcu-update` first probes for a bootloader, which listens by itself only for about 15 s after power-on, and then asks the running application for its version (`BOARD_FW_VERSION` in its data dictionary, since version 1.6.3). When that differs from the image's, or is missing, the application gets Klipper's `reset` command and the bootloader takes the new firmware. An MCU that answers neither way is skipped and logged; switch the power off and on to update it. What happened at the last start: `journalctl -u k1os-mcu-update`.

## The host: zklippy

`klipper.service` runs `/usr/share/klipper/zklippy` with `printer.cfg`, `klippy.log` and Moonraker's socket, as Kalico's host was run. It runs as a real-time task (`SCHED_FIFO` 20), above every other process and below the kernel's interrupt threads, locks its memory at start (`zklippy: memory locked (mlockall)` in `klippy.log`) and reads the G-code a megabyte ahead in a thread of its own, so that writes to the eMMC do not stall it. zklippy reports `/usr/share/klipper` as `klipper_path`: Moonraker serves Klipper's example configs and docs from there, as with Kalico.

## What the configuration conversion does

- Removes `prtouch_v2`, `custom_macro`, `fan_feedback` and Creality's EEPROM module `bl24c16f` with `[mcu rpi]`, the Linux host MCU that only the EEPROM used. Datel OS runs no host MCU.
- Switches the Z endstop to `probe:z_virtual_endstop`.
- Includes `k1os_kalico.cfg` with the probe, the mesh, replacements for Creality's commands (`CX_PRINT_LEVELING_CALIBRATION`, `CX_PRINT_DRAW_ONE_LINE`, `PRTOUCH_READY`, …), the timelapse macros and the Twitch macros.
- Seeds the `SAVE_CONFIG` block with values measured on one K1 unless stock already has them: `[load_cell_probe]` counts_per_gram 116.7, `[input_shaper]` X ei 42.2 Hz, Y mzv 53.2 Hz. The printer homes and meshes right after flashing; the first-start guide on the screen replaces the input shaper's values with your printer's.
- Leaves the load cells' `reference_tare_counts` out. It is every printer's own: with the reference K1's value a K1C read 19.5 kg and a K1 SE 25 kg on an empty bed, and `force_safety_limit` stopped the homing. `k1os-first-tare` measures it on the first start (`LOAD_CELL_CALIBRATE TARE=true SAVE=true`, then `SAVE_CONFIG`) when Klipper is ready and idle; the file `.k1os-tare-pending` in the configuration's directory says it is still to be done.
- Takes the place of the wipe pad from the stock `[prtouch_v2]` (`clr_noz_*`) into `_K1OS_PARAMS`: the K1's is at Y 221-223, the K1C's and the K1 SE's at Y 225-226, the K1 Max's at Y 303-305.
- On a K1C and a K1 SE, whose stock file says `clr_noz_quick`, adds `_NOZZLE_BRUSH` with the place of their brush and includes `/usr/share/k1os/nozzle_brush.cfg`, also in a configuration converted earlier. `CX_NOZZLE_CLEAR` then scrubs as Creality does, ten times there and back at 100 mm/s and 0.7 mm deep, in place of the five slow strokes on the K1's pad. When the two taps find nothing higher than 1.6 mm there is no brush and the nozzle is wiped as on a K1. A `#` before the include switches the scrubbing off. A printer whose owner changed the wiping macros keeps them. **Simulated only, it has not run on a K1C or a K1 SE.**
- Takes the mesh's corners and number of points from the stock `[bed_mesh]`, and from them the bed's centre, where `ACCURATE_HOME_Z` probes: 5 to 215 mm and 110, 110 on the K1, 5 to 295 mm and 150, 150 on the K1 Max.
- Drops the Z homing speeds of the stock file. The K1 Max's has them (10 mm/s, then 1 mm/s), and they would win over the probe's 3 mm/s. No probing move aims more than 5 mm below the bed, as on the K1; the K1 Max's file allows 10.
- Everything else that differs between the printers (belts, limits, fans, the bed heater) stays as the stock files have it.
- On every start, moves the probe's `z_offset` from `k1os_kalico.cfg` to the `SAVE_CONFIG` block of `printer.cfg`, unless the block has one already. Klipper refuses to save a value that differs from one in an included file, and the screen saves the Z offset there after a print.
- On every start, rewrites a load cell tare saved as one number into one value per strain gauge, which Kalico `nov2026` requires (`reference_tare_counts has 1 values, expected 4` otherwise). The sum is divided evenly, so the total stays the same; `LOAD_CELL_CALIBRATE` replaces the shares with measured ones. The file from before the change is kept as `printer.cfg.single-tare`.

## Calibration

The guide on the screen (on the first start, later Settings > Setup guide) levels the bed, calibrates the input shaper and tunes the nozzle in about 11 minutes. The Calibrate page runs the same steps one by one, and the bed's PID. By hand, in Mainsail's console:

1. **Load cell:** `LOAD_CELL_DIAGNOSTIC`, then `LOAD_CELL_CALIBRATE` with a weight of about 6 kg: `TARE`, `CALIBRATE GRAMS=6000`, `ACCEPT`, `SAVE_CONFIG`. The values live in the `#*#` block of `printer.cfg`, not in `k1os_kalico.cfg`.
2. **Probe and mesh:** `G28`, `PROBE_ACCURACY`, set the probe `z_offset`, `BED_MESH_CALIBRATE`. The probe runs at 3 mm/s, the same as the Z homing speed, so homing and the mesh share one reference.
3. **Input shaper:** `G28`, `SHAPER_CALIBRATE`, `SAVE_CONFIG`. To see the graphs or to fit on a computer, record with `TEST_RESONANCES AXIS=X OUTPUT=raw_data` (and `AXIS=Y`) and run `PRINTER=root@<ip> tools/shaper-fit.sh`, which needs Docker.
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

- Steps go out three seconds ahead. Kalico `nov2026` generates steps only 0.45 to 0.70 s ahead of the MCU's clock, and a longer stall of the host ends the print with `MCU shutdown: Timer too close`; on the K1 stalls of 0.6 to 2.1 s were recorded. zklippy plans 4 s of moves and sends steps 3.00 to 3.25 s ahead. A pause, a cancel or a change of the speed factor therefore takes effect about two seconds later than on Kalico; `M112` stops at once.
- The bed strain gauges measure only on demand: during a tare, a probe, a homing move, a calibration or while an API client reads `load_cell/dump_force`, and for 5 s after. Kalico reads the four HX711 at 80 samples per second around the clock. The first tare after a pause takes 2 s longer (the gauges warm up), and `printer.load_cell_probe.force_g` and the other force values exist only while the sensor measures; `LOAD_CELL_READ` works at any time.
- A connect leaves the count of invalid bytes at zero. Kalico `nov2026` holds the port at 115200 baud for 150 ms on every connect and may then count a report that arrived meanwhile as 14 to 21 invalid bytes; zklippy reads the port until the line is quiet before the session starts.
- After a warm restart from stock into Datel OS the main MCU stays in shutdown and Klipper reports "Can not update MCU 'mcu' config as it is shutdown". One `FIRMWARE_RESTART` fixes it, and `k1os-mcu-recovery` sends it at boot for this error only, twice at most. It does not happen on a normal start or between two Datel OS slots.
- Going back to stock: stock reflashes its own MCU firmware on the next cold start.
- Licensing: Kalico and the firmware are GPL-3.0. The pellcorp/creality repository (installer, configuration fragments, `mcu_util.py`) has no license, so nothing is taken from it; the flasher and the configuration conversion are Datel OS's own.
