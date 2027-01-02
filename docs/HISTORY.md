# Datel OS: what each version brought

Newest last, from version 0.8.0 on, with what was tried on the reference printer before each release. Each section describes its version as it was released; what holds today is in the other documents. The release notes on GitHub list the commits.

## 0.8.0 to 0.8.2

Since version 0.8.0 the Klipper host is **zklippy**: Kalico's host ported module by module to one Zig binary, in place of Kalico's Python host, which left the image. 0.8.0 also keeps the journal to 16 MiB of `/run`, has no unused Linux host MCU any more, and its health line reports the RAM tmpfs holds. The kernel is 0.7.0's.

Version 0.8.1 gave the camera's graph and statistics panels half their CPU cost and made Mainsail's WebRTC camera give its viewer place back when its view is gone ([Viewer limits](CAMERA.md#viewer-limits)). Version 0.8.2 brought the fixes of a review of the whole project: every new system is a trial again (`boot-keep` names the slot that was kept, and a slot that is being written is never made the next boot, see [Trial boot and keeping a slot](INSTALL.md#trial-boot-and-keeping-a-slot)), and the Twitch title template is rendered in a sandbox.

What ran on the reference printer on 17 November 2026:
* An 89-minute print under zklippy, started by hand on 0.7.0 with the zklippy binary of 0.8.0. It completed with the steps never less than 3.0 s ahead and no page of the program read back from the disk.
* Version 0.8.0, as built from its sources before its release: it booted from the second slot and was kept, with zklippy ready in 10 s, its memory locked, no Moonraker warning and no failed unit, and an 18-minute print completed on it.
* The camera daemon with 0.8.1's drawing of the panels through that 18-minute print with two WebRTC viewers, and Mainsail's player with its new methods in a desktop browser against the printer's camera.

## 0.9.0 and 0.9.1

Version 0.9.0 is 0.8.2 with a new zklippy. The host does what it did, and sends the MCUs the same bytes, but it is no longer Python's shape in Zig:
* **Less work for the same print.** The step solver's loop is compiled together with its kinematics, `round()` and `'%.nf'` work in integers where they went through `snprintf` and back, the reactor and the serial thread make one system call per turn where they made two, and timers and the step history no longer allocate. On the build host a batch run of the test print takes 9 % less CPU time and a harder test file 17 % less, with the three MCU streams byte for byte the same.
* **Mainsail costs less.** The status that is sent to it four times a second was rebuilt, copied and compared whole every time. What did not change (the configuration, the list of commands, the macros, the bed mesh) is no longer asked: a quarter of the instructions and a ninth of the allocations per tick on the build host. A macro that reads `printer.configfile` no longer copies all of it.
* **Errors keep their text.** Seven places where a cleanup or the MCU layer lost or replaced the message of an error are fixed (homing, probing, the load cell probe, `PID_CALIBRATE`, macros, a failed command, a protocol error at connect).
* Inside, events are named by typed keys and the well-known objects by tags, so a wrong type no longer compiles; and its tests fail on a missing fixture instead of passing without comparing anything.

For 0.9.0 and 0.9.1, on 18 November 2026: 0.9.0's sources as a local build (the image of 0.8.2 with 0.9.0's zklippy, version string apart). It was written into the second slot with 0.8.2's `flash-slot2.sh`, came up as a trial 17 s after the restart with zklippy ready 14 s later, no failed unit, no Moonraker warning and no error in the log, and was kept; a macro variable changed with `SET_GCODE_VARIABLE` reached Moonraker in 0.24 s. A print of 1 h 52 min (16.7 m of filament) then **completed on it**: read every 30 s, the steps were 3.9 to 4.7 s ahead, with no stall, no retransmitted or invalid byte on any of the three MCUs and no error line; zklippy used 8 % of one core on average (10 % at most) and both cores together were 21 % busy on average. When 0.9.0 was released that print was a tenth of the way through.

The released image of 0.9.0 itself was not started on the printer; 0.9.1's was, once, on 23 November 2026: a trial boot that passed the same checks, without a print. Not tried on this code: a restart or `FIRMWARE_RESTART` in the middle of a print, bed mesh calibration, input shaper measurement, a timelapse.

## 0.10.0

Version 0.10.0 is 0.9.1 with what was built and tried on the reference printer on 23 November 2026:
* **A release is started on the printer before it is published.** The release workflow writes the built files into the slot that is not running, starts them as a trial, runs its checks and returns ([docs/RELEASE.md](RELEASE.md#the-test-on-the-printer)). A published release has passed that.
* **`SLOT_KEEP` in Mainsail's console** keeps a new system after its trial boot, for a printer nobody has SSH on, and the stock updater's own script installed the `.ota.img` package ([docs/INSTALL.md](INSTALL.md#the-otaimg-package)).
* **The system serves the open bootloader's boot counter** (`fw_setenv`, `k1os-slot arm`), and its kernel lets a watchdog that the bootloader started live until systemd takes it over ([docs/BOOTLOADER.md](BOOTLOADER.md)). The bootloader itself is not in the release and nothing installs it; with the stock one all of this stays idle.
* The kernel also treats an oops as a panic and has no uevent helper (datel-linux pull request 31).

What ran before this release, on 23 November 2026: the image built from this version's sources, the version number apart. It was written into the second slot, started as a counted trial with the bootloader's watchdog at 30 s, passed the 23 checks of `tools/release-test-checks.py` with zklippy ready, and was kept. **No print has run on it, nor on its kernel.** On a printer with the stock bootloader this image has not run at all: the reference printer has had the open one since that day.

## 1.0.0

Version 1.0.0 is 0.10.0 with **the screen**. The kernel drives the K1's display controller, its panel and the touch controller (datel-linux pull request 34), and GuppyScreen, which was in the image all along waiting for a framebuffer, now starts on it: the printer can be used from its own screen again, as with the stock firmware. The backlight is on or off (no dimming yet), and only the panel the reference printer has (`lcm_id=3`) is known; a K1 with another panel shows the boot logo and then stays dark. On 28 November 2026 the kernel of this release was booted on the reference printer with the system of 0.10.0's sources: the console and then GuppyScreen on the panel, upright, and touches landing on its buttons. **No print has run with the screen on.**

## 1.0.1

Version 1.0.1 is 1.0.0 with the start of the system on the screen:
* **The kernel's messages on the panel** while the system starts, under two Datel OS birds (one per CPU, where other machines show penguins), between the boot logo and GuppyScreen (datel-linux pull request 35). The serial console stays the system console.
* **No cursor or login prompt under GuppyScreen.** The console's blinking cursor showed through the UI; tty1 is now in graphics mode while GuppyScreen runs, and there is no login on it.
* `tools/rtos-splash.py`, which puts the Datel OS logo into the RTOS's boot picture by hand, keeps each picture's format.
* The README says what Datel OS is, what it does and how to install it; the rest moved into `docs/`. The website is at <https://datel-os.github.io/datel-os/>.

What ran before this release, on 28 November 2026: the image of these sources, the version number and the documentation apart, in both slots of the reference printer: a trial boot with the bootloader's watchdog at 30 s, the 23 release checks passed, and kept. On the screen: the boot logo, the kernel's messages under the birds, then GuppyScreen without a cursor. **No print has run with the screen on.**

## 1.1.0

Version 1.1.0 is 1.0.1 with Datel OS's own touch screen and the board's buzzer:
* **datel-ui in place of GuppyScreen.** The screen is now Datel OS's own (datel-os/datel-ui, Zig on LVGL 9.3): the print in progress one touch away, files with thumbnails, control, guided filament loading, calibration, Wi-Fi and settings. Its source comes with every release, as zklippy's does.
* **The buzzer.** The board's piezo buzzer on PC20 (datel-linux pull request 37) sounds when a print finishes or fails; `M300`, `BEEP` and `BUZZER_*` work in macros, `k1os-beep` over SSH ([docs/BUZZER.md](BUZZER.md)). A printer configured by an earlier version needs one include line for the macros.
* The release runner fetches each private repository with its own read-only key.

What ran before this release, on 28 and 29 November 2026: the image of these sources, the version number apart, in the second slot of the reference printer: a trial boot with the bootloader's watchdog at 30 s, the 23 release checks passed, datel-ui up on the panel with no restart, and kept; the buzzer heard through `k1os-beep`, `M300` and Moonraker. datel-ui was clicked through on the printer (every page of Settings, Print with 64 files, Control); three faults found that way are fixed in it (a crash opening Print, wrong colours, a crash with more files than thumbnail slots). **No print has run with the screen on.**

## 1.2.0

Version 1.2.0 is 1.1.0 with updates from the touch screen:
* **System update on the screen.** Settings > System update shows the running version and the latest release, downloads the kernel and the system, checks them against the release's `SHA256SUMS` and writes them into the slot that is not running (Moonraker component `k1os_update`, writer `k1os-update`). Restart, and the new system starts as a trial; the screen asks whether to keep it. Nothing is downloaded or written during a print, and a system that is itself on trial does not install. From this version on, the next ones can be installed without a computer ([docs/INSTALL.md](INSTALL.md#updating-from-the-screen)).
* `k1os-slot switch` points the next boot at the other slot and leaves the keep as it is, so a failed trial returns to the kept system for good.

What ran before this release, on 29 November 2026: the update path itself, from the 1.1.0 system with the component added for the test and the version made to read 1.0.1: the release v1.1.0 downloaded, checked and written into slot 2 from the screen in about 50 s, both partitions equal to `SHA256SUMS`, a trial start with the 23 release checks passed, and a restart back to the kept slot. Then the image of these sources in slot 2: a trial boot with the bootloader's watchdog at 30 s, the 23 release checks passed, the screen asked on its own whether to keep Datel OS 1.2.0, and Keep on the screen kept it; System update said it is up to date. **No print has run with the screen on**, and the update from the screen has not yet installed a release newer than the one running: the first that can show it is the next one.

## 1.3.0

Version 1.3.0 is 1.2.0 with a first-start guide, the input shaper calibration on the printer and a more finished screen:
* **First-start guide** on the screen, like the stock firmware's: network, then a self-check that homes, levels the bed, calibrates the input shaper and tunes the nozzle's PID (about 11 minutes), and saves the results. Settings > Setup guide runs it again.
* **SHAPER_CALIBRATE** works: zklippy has Kalico's frequency analysis without numpy (results equal to Kalico's on its test data). `PID_CALIBRATE ... METHOD=quick` is Klipper's classic relay tuning, 4 minutes for the nozzle; the bed's PID (about 25 minutes even so) is on the Calibrate page, not in the guide.
* **The screen:** a start-up page while Moonraker and Klipper come up, temperature graphs in the tiles, a progress ring around the print's picture, a dial to set temperatures, smooth presses and pages, and Back by a swipe from the left edge.
* **Camera:** only whole JPEG pictures are passed on; when the camera sends nothing but broken frames for 3 s it is opened again. A print's timelapse lost its last third to such frames on 29 November 2026.

What ran before this release, on 29 and 30 November 2026: the guide's self-check with this zklippy (bed mesh, SHAPER_CALIBRATE: X 2hump_ei 46.6 Hz and Y zv 53.4 Hz, quick PID of nozzle and bed, all saved), a 3 h 39 min print on it, the camera change and the screen's new parts on the printer from a bind mount. Then the image of these sources in slot 2: a trial boot with the bootloader's watchdog at 30 s, the start-up screen, the 23 release checks passed, the keep question; it was not kept and the printer went back to 1.2.0, to take 1.3.0 from the screen's System update. **No print has run with the new PID values beyond that one**, and the camera's broken frames were not reproduced.

## 1.4.0

Version 1.4.0 is 1.3.0 with current software underneath and metrics:
* **Linux 6.18.66**, kernel.org's latest stable 6.18 (from 6.18.63), with the fix to the X2000's MMC driver among its changes.
* **Yocto scarthgap brought up to date and pinned:** poky 5.0.22 and meta-openembedded at scarthgap's head of 4 December 2026, 69 CVE fixes and tzdata 2026f. The layers are now pinned to a commit, so every build tree builds the same ones; before, each kept the scarthgap of its first clone.
* **Moonraker, Kalico and the screen** at their latest: Moonraker's PrusaSlicer metadata fixes, Kalico's stepcompress fixes (the fallback host), datel-ui re-listing the G-code folder only for its own changes.
* **Prometheus metrics**, off by default: Settings on the screen or Mainsail switch on `k1os-metrics` on port 9101, the printer from zklippy and the system from /proc.
* **Timelapse frames** outside Moonraker's watched folder: deleting the last print's frames at a print's start no longer stalls Moonraker during homing.

What ran before this release, on 4 December 2026: the image of these sources in slot 1 as a trial: the 23 release checks passed (kernel 6.18.66 untainted, Klipper ready with all three MCUs, clean klippy.log, camera, Mainsail), then back to the kept 1.3.0. The MCU firmware is unchanged. **No print has run on it.**

## 1.5.0

Version 1.5.0 is 1.4.0 with phase correction:
* **Phase correction of the X and Y motors** (zklippy's port of [klipper-phase-correction](https://github.com/tetsu97/klipper-phase-correction)): `PHASE_CORRECTION_CALIBRATE` measures each motor's periodic microstep error with the toolhead's accelerometer, about 12 minutes, and from then on the timing of the steps cancels it. Nothing changes until a printer is calibrated. A configuration from an older release gets the include by itself at the first start.
* **The release build** compiles gcc and Python one at a time, so the build machine no longer runs out of memory.

What ran before this release, on 5 December 2026, with this zklippy on 1.3.0 from a bind mount: the calibration of X and Y (in-run estimate X -97 %, 4.65 -> 0.13 um; Y -94 %, 3.30 -> 0.20 um; a first attempt ran the host out of memory and was fixed), then 57 minutes of a print with the correction on, without a stall, zklippy at about a quarter of one core; the print was cancelled from the screen. The image of these sources was built; **it has not booted before the release, and no print has run to its end with the correction.**

## 1.6.0

Version 1.6.0 is 1.5.0 with an easter egg and a lower first layer:
* **Tones on the extruder motor** (zklippy's `[stepper_tone]`): the MCU switches the extruder driver's enable pin at the tone's frequency, so the motor sings without moving. API `stepper_tone/play` and G-code `STEPPER_TONE`; refused while a print runs; nothing runs unless the configuration has the section.
* **Doom from Settings**: when Doom is on the printer (`/usr/data/k1os/doom/doom-tone`, not part of the image), Settings > Device starts it on the screen; the screen comes back however the game ends.
* **Probe `z_offset` -0.16** (was -0.21): the first layer 0.05 mm lower. Only a new configuration gets it; an existing printer keeps its own value.

What ran before this release, on 6 December 2026, from files under /usr/data on 1.5.0: tones, Doom's sound effects and level music on the extruder with the printer idle; the Doom row's start and the screen's return; the probe offset after a Klipper restart. The image of these sources was not built before the release. **No print has run with this zklippy.**

## 1.6.1

Version 1.6.1 is 1.6.0 with one fix:
* **The extruder's driver stays off after a tone.** In 1.6.0 any tone (Doom, `STEPPER_TONE`) left the extruder driver enabled while Klipper reported the motor off: it held current at rest, heard as a faint hiss. The level between and after notes is now worked out under the pin's cycle of the moment.

What ran before this release, on 7 December 2026, with this zklippy on 1.6.0 from a /run drop-in: tones with the extruder's driver off and on, the TMC2209's IOIN read after each (enn=1 and enn=0 as they should be; enn=0 in both before the fix), no shutdown. The image of these sources was not built before the release.

## 1.6.2

Version 1.6.2 is 1.6.1 with the same first layer on every print:
* **Z from a probe tap.** `ACCURATE_HOME_Z` (and with it `ACCURATE_G28`) now ends with `PROBE SAMPLES=3 HOME=Z` at the bed's centre, as Kalico advises for load cells. The homing tap of `G28 Z` differed from the probe's taps by -0.15 to +0.18 mm from print to print, and the mesh's zero reference passed that difference on to the first layer.
* **The mesh keeps its own heights** (no `zero_reference_position`), and the probe's `z_offset` is -0.01: the first layer at Z sits Z + 0.01 above the probed contact.
* Only a new configuration gets it: a printer converted by an earlier version keeps its own `k1os_kalico.cfg`. Take the `[load_cell_probe]` `z_offset`, the `[bed_mesh]` section and the `ACCURATE_HOME_Z` macro from `/etc/k1os/k1os_kalico.cfg`.

What ran before this release, on 7 December 2026, from the printer's own configuration on 1.6.1: a first-layer test over the whole bed (nine 40 mm squares): the three taps of `PROBE HOME=Z` within 0.004 mm, all nine squares alike and right. The image of these sources was not built before the release.

## 1.6.3

Version 1.6.3 is 1.6.2 with a faster line to the main MCU, so that phase correction no longer starves the steppers:
* **The main MCU runs at 921600 baud** instead of 230400 (firmware version 224). Phase correction moves every X and Y step by a little, so the host's step compression packs about 9 steps into a command where it packed 27, and the steps of a 200 mm/s move need 20 to 25 KB/s: as much as 230400 baud carries (23 KB/s). On 10 December 2026 a print on 1.6.1 died with `Timer too close` when the queue for that MCU had grown to 26 KB. 921600 baud carries about 92 KB/s; the dividers of both ends give exactly 923077 baud.
* **`[mcu] fallback_baud`.** zklippy tries a second rate when the MCU does not answer at `baud`, and a converted configuration includes `/usr/share/k1os/mcu_baud*.cfg` (921600, falling back to 230400). The system therefore still reaches a main MCU that runs an older firmware, and an older system in the other slot, which has no such file, keeps reaching it at 230400 until the MCU is flashed.
* **MCU firmware updates reach the MCUs again.** Creality's bootloaders listen only for about 15 s after power-on, and since the open bootloader `k1os-mcu-update` comes too late for that: no MCU firmware change had reached the reference printer by a power cycle. The firmware now names its version in its data dictionary (`BOARD_FW_VERSION`), and `k1os-mcu-update` asks the running application for it; when it differs from the release's image, or is missing, the application gets Klipper's `reset` command and the bootloader takes the new image. The nozzle and bed firmware went up to 228 and 223 for that, with no other change.

What ran before this release, on 10 December 2026, on a local build of 1.6.2 with the new main MCU rate and `fallback_baud` (the update's `reset` path apart): the MCU was flashed by hand (reset command, then `mcu-flash`), connected at 921600, and a print of 2 h 34 min with phase correction on X and Y **completed**: 129 MB to the main MCU, 0 invalid bytes and 185 retransmitted (0.0001 %), no stall and no error line. The same file had died at its third layer on 1.6.1. The update by `reset` was tested against zklippy's fake MCU (dictionary read, an older version reset, a current one left alone), not on the printer: the release test on the printer is its first run there.

## 1.7.0

Version 1.7.0 is 1.6.3 with a new kernel, WPA3, and prints that survive the end of the filament:
* **Filament runout.** Own `PAUSE`, `RESUME`, `LOAD_MATERIAL` and `QUIT_MATERIAL` in `/usr/share/k1os/pause_resume.cfg` replace the stock ones, also in a configuration converted earlier. The print uses up the filament in the tube, pauses with a dialog, and the new filament pushes the rest out. A second `RESUME` while the nozzle heats does nothing; it ended the prints of 9 and 10 December 2026. After loading there are 20 s to clean the nozzle, and a print does not start without filament unless told to. See [KALICO.md](KALICO.md).
* **Phase correction** fades out when the line to the MCU cannot carry its steps, and the first batch of steps after a standstill is short: 1.6.3 could end a start from a standstill with `Timer too close`.
* **Linux 7.3.10** (from 6.18.66).
* **WPA3.** wpa_supplicant 2.12.2, and the screen saves a network that offers WPA3 for it, with WPA2 to fall back on where the access point has both.
* **The screen** draws without tearing and scrolls twice as fast (61 to 32 ms a frame).
* **The extruder** is back on its run current at the start of a print; loading filament left it at 0.28 A.
* zklippy has two fixes Kalico made on 22 November 2026, for the step queue and for trsync timeouts.

What ran before this release:
* A print of 2 h 21 min on Linux 7.3.10 (22 December 2026), and an earlier image with WPA3 passed the release checks and connected with WPA3 alone.
* A real runout, with the filament used up, loaded and resumed to the end of the print (13 December 2026, on 1.6.3). The check at the start of a print and the time to clean the nozzle came after it and ran against the fake MCUs only.
* The link guard on the printer in cold moves (20 December 2026).

**No print has run on these sources together.** Their image was not built before the release; the release test on the printer is its first start.

## 1.8.0

Version 1.8.0 is 1.7.0, which was built but never published, with two more printers and four fixes, both from [K1C-Next-Gen](https://github.com/peva3/K1C-Next-Gen), peva3's fork of 1.6.3:
* **K1C and K1 SE, experimental.** The kernel drives the K1 SE's panel (a GC9503CV, `lcm_id=1`); which panel is there it learns from the bootloader. The load cells' zero is measured on the first start instead of taken from the reference K1, with whose value homing stopped on both printers. The wipe pad's place comes from the printer's own stock configuration. Pause and filament runout work without the side fan, which the K1 SE does not have.
* **A long upload** is not cut off after a minute.
* **An update** does not start while a calibration or a macro runs.
* **A filament sensor's contact** that opens for less than a second is no runout.
* **Moonraker's errors** reach the browser with their text; with Tornado 6.4.2's security patch such an answer broke and the browser waited for nothing.

A printer that already runs Datel OS keeps its configuration: its tare and its wipe pad stay as they are.

What ran before this release, on 31 December 2026:
* The stock configurations of the K1, K1C and K1 SE through the converter and zklippy against simulated MCUs with a simulated bed: the tare measured and saved, homing, the start of a print with wiping and mesh, pause, resume, a runout with loading, cancel.
* The new panel's commands, bytes and pauses against Creality's own module for it: equal.
* On K1C-Next-Gen, by peva3: homing, mesh, input shaper, PID, screen and touch on a K1C and a K1 SE.

**Datel OS has not run on a K1C or a K1 SE, no print has run on either, and none has run on these sources on the K1.** The release test on the K1 is their first start.

## 1.9.0

Version 1.9.0 is 1.8.0 with a configuration for two more printers, **the K1 Max and the K1 Max SE, experimental**. Nobody has started Datel OS on either.
* The mesh and the point where Z is probed follow the printer's own bed, 300 mm instead of 220 mm.
* Z homes at the probe's 3 mm/s. The K1 Max's stock file has a Z homing speed of its own, 10 mm/s, which won over it: with 1.8.0 a K1 Max would have come down on its bed three times as fast.
* No probing move aims more than 5 mm below the bed; the K1 Max's stock file allows 10.

What Creality's stock firmware 1.3.x says about the two: the same MCU firmware as the K1, K1C and K1 SE, the same wiring of the four strain gauges in another order, thresholds for the probe two to three times as high, and a lidar that is a USB device of its own, which Datel OS does not use. Which panel they have it does not say: the bootloader asks the panel.

Nothing changes on a K1, a K1C or a K1 SE, and a printer that already runs Datel OS keeps its configuration.

What ran before this release, on 31 December 2026:
* The stock configurations of the K1, K1C, K1 SE, K1 Max (both gearings) and K1 Max SE through the converter and zklippy against simulated MCUs with a simulated bed: the tare measured and saved, homing, the start of a print with wiping and mesh; and, except for the second gearing, pause, resume, a runout with loading, cancel.
* The converter alone on all eleven stock configurations of these printers.

**The simulation says nothing about how a K1 Max's load cells answer,** so the first homing there is a test: see [INSTALL.md](INSTALL.md#k1-max-and-k1-max-se).

## 1.10.0

Version 1.10.0 is 1.9.0 with Linux 7.3.11, a watch over two fans, and work from peva3's [K1C-Next-Gen](https://github.com/peva3/K1C-Next-Gen), which now arrives as pull requests here.
* **A fan that stops pauses the print.** The hotend fan and the mainboard fan report their speed. Below 1,000 rpm for about 7 s the print pauses, the nozzle goes off, a dialog names the fan and the buzzer sounds; see [KALICO.md](KALICO.md#fan-speed).
* **Diagnostics** (peva3): `DIAG_STATUS` in the console, or `k1os-diag` over SSH, sums up temperatures, MCUs, motor drivers, input shaper and bed mesh.
* **The data partition is checked** before it is mounted (peva3). It has no journal, so a power cut can leave it damaged.
* **The main MCU's shutdown after a warm restart** from stock is cleared by itself (peva3).
* **Network** (peva3): names are resolved through systemd's stub resolver, and connections skip address families the printer does not have.
* **For the K1C** (peva3): a profile for Cura, not yet printed on Datel OS, and notes on what the CFS would need. It is not supported.

A printer that already runs Datel OS gets the fan watch by itself, unless the fans in its `printer.cfg` were changed.

**The configuration is shared by both slots.** After a start of 1.10.0, an older Datel OS in the other slot still works, but its Moonraker warns about an unknown section `[k1os_diagnostics]`.

What ran before this release, on 1 January 2027, on the K1, with an image of the same sources under the number 1.9.0:
* A print of about 16 minutes, complete, with no invalid byte from any MCU. During it the limit for the mainboard fan was raised above its real speed, so that it counted as stopped: the print paused after 5.8 s, the nozzle went off, the dialog named the fan, and `RESUME` went on with the print. No fan was really stopped, and the hotend fan's turn was only simulated.
* `DIAG_STATUS`, the name resolution and the check of the data partition.
* The fan watch also against simulated MCUs with the configurations of the K1, K1C and K1 Max.

**Nothing of this has run on a K1C, K1 SE, K1 Max or K1 Max SE with Datel OS.**

## 2.0.0

Version 2.0.0 is 1.10.0 on a new base: every part of the system that had a newer version was moved to it. It also brings three more contributions from peva3.
* **Yocto 6.0** (wrynose, supported until April 2030) in place of 5.0: Python 3.14, gcc 15, glibc 2.43, systemd 259, OpenSSH 10.3. Python is still built with a profile of what the printer runs.
* **Mainsail 2.20.0**, a current **Moonraker**, and the screen on **LVGL 9.6.1**. Linux 7.3.11, zklippy and the firmware of the MCUs are those of 1.10.0.
* **A safety supervisor** (peva3) watches the chamber, the main MCU and the heaters, and warns in the console and with the buzzer. It only warns; turning the heaters off by itself is an option that is off.
* **Profiles for the chamber** (peva3): the exhaust fan and a heat soak by material, off until turned on. There is no chamber heater; nothing here heats it.
* **Uploads** (peva3): an upload is answered without waiting for the file's metadata.
* **On the screen**, a finished print shows the model's picture again, and the number at the bell is no longer cut off.

**If you open the printer under a name of your own, read this.** The new Moonraker refuses a request (401) to a host name it does not know. An IP address, the printer's own name, `*.local` and `*.lan` work as before. Any other name, for example behind a reverse proxy, has to be added in `moonraker.conf`:

```
[authorization]
cors_domains:
    *://printer.example.com
```

**The configuration is shared by both slots.** After a start of 2.0.0, an older Datel OS in the other slot still works, but its Moonraker warns about the sections `[k1os_safety]` and `[k1os_chamber]`. Moonraker's database keeps its format.

What ran before this release, on 1 January 2027, on the K1, with an image of the same versions under the number 1.10.0:
* A print of about 17 minutes, complete, without a stall and without an invalid byte from any MCU. During it the mainboard fan was made to count as stopped: the print paused after 4.8 s, the nozzle went off, and `RESUME` went on with it. On the camera the part is whole and flat; one thin string of filament leads from it to where the head parked.
* The screen during the print, the camera, the timelapse, Mainsail, and the supervisor, which had nothing to warn about.
* The start showed one failed unit, systemd-networkd's persistent storage, which ran before its directory was there. The network was not affected. The fix is in this release and was not in that image.
* A build of 2.0.0 itself then ran the same print without an interruption: complete, no stall, no invalid byte, no failed unit, and the part whole and flat. That build differs from the released one in the build machine and in two repairs of the emulator (QEMU) that the build uses; nothing of QEMU is in the image.

**Nothing of this has run on a K1C, K1 SE, K1 Max or K1 Max SE with Datel OS.**

## 2.1.0

Version 2.1.0 is 2.0.0 with a screen that speaks 13 languages and knows the time zone, more metrics, and repairs. Kernel, zklippy and the firmware of the MCUs are those of 2.0.0.

* **Metrics**: the Prometheus page gained the temperature supervisor's state (`datel_safety_*`), processes killed for lack of memory (`datel_oom_kills_total`), the start time of each process, which shows restarts (`datel_process_start_seconds`), the phase correction and how much of its link it uses (`klipper_phase_correction_*`), the bed mesh's lowest and highest point, the last probe, and the totals of the job history (`klipper_history_*`).
* **The safety supervisor** sees a bad link to an MCU: it warns when many bytes arrive damaged or have to be sent again within a minute. In 2.0.0 it looked for the two counters in the wrong place and never warned.
* **The screen in 13 languages**: besides English, Czech, German, Spanish, French, Italian, Polish, Portuguese, Turkish, Russian, Chinese, Japanese and Korean, chosen in Settings > Display or on the first page of the setup guide. All but the Czech one still need a native speaker to read them. Messages from Klipper, Moonraker, the macros and the system update stay in English.
* **The time zone** is chosen in the same two places. The printer's clock runs in UTC and the screen showed that, so the time and "Done at" were off.
* **The setup guide** offers the firmware restart when Klipper shuts down during the self-check. Before, there was no way on but to turn the printer off. It and the start screen show the Datel OS logo.
* **systemd no longer waits for a firewall the kernel does not have.** In 2.0.0 `systemctl daemon-reload` took 16 to 18 s, and once so long that the watchdog restarted the printer. It takes 2.2 s again, and the printer is ready 3 to 5 s sooner after a start. Nothing in Datel OS runs it by itself. On 2.0.0, do not run it by hand.
* **A choice on the screen counts at the first touch**: the time after which the screen goes off and the order of the files took the choice made before.

What ran before this release, on 2 January 2027, on the K1, with an image of the same sources under the number 2.0.0: it started from slot 2, 24 of 24 release checks passed, and the screen came up in the chosen language and time zone. The languages, the time zone and the setup guide were gone through with simulated touches, without the self-check. **No print has run on this version**, and the guide's firmware restart was seen only in the simulator.

**Nothing of this has run on a K1C, K1 SE, K1 Max or K1 Max SE with Datel OS.**

## 2.2.0

Version 2.2.0 is 2.1.0 with the G-code in 3D on the screen, the Z offset saved by a tap, and the filament change a slicer puts into a print. Kernel, zklippy and the firmware of the MCUs are those of 2.1.0.

* **The print in 3D on Home.** The print card shows the model, drawn from its G-code: what is printed in the accent colour, the rest grey. It took the place of the ring of progress. The slicer's picture stays when the file cannot be read or less than 64 MB of memory is free.
* **A 3D preview of any file**, opened from its details or by the model on Home: a finger turns it, buttons zoom, a slider picks the layer, and during its print the unprinted part can be hidden. Of a very long file only the beginning is shown.
* **Save the Z offset**: when a print has ended and the Z offset was changed during it, the screen offers to keep it for all prints. Klipper restarts for that. The probe's `z_offset` moved to the part of `printer.cfg` that Klipper writes, where `SAVE_CONFIG` can change it; the value stays.
* **M600**, the filament change a slicer puts into a print, pauses and offers Unload, Load and Resume. Before, it was an unknown command and the print went on. An `M600` of your own takes its place.
* **K1C and K1 SE**: the nozzle is scrubbed on the brush these printers have, in place of five slow strokes over it. It is on by default there. A `#` before the include of `nozzle_brush` in `k1os_kalico.cfg` switches it off.
* **A Grafana dashboard** for the Prometheus metrics is in the [documentation](DIAGNOSTICS.md#prometheus-metrics), and the bootloader's source has a repository of its own. No image contains the bootloader.

What ran before this release, on 2 January 2027, on the K1:
* The new screen on 2.1.0 during a real print, a 31 MB file of 4 h 18 min: read in 3.7 s, a picture on Home in 0.2 to 0.4 s, 43 ms a picture while a finger turned the model. The steps stayed 3.9 s or more ahead, without a stall. When this was written, a fifth of the print was done.
* The Z offset was saved with simulated touches, without a print, and put back.

**Not tried:** M600 and the brush have run in simulation only, on no printer. A file of 100 MB in the preview. **With a K1C or a K1 SE, watch the first start of a print with a hand at the power switch:** how stiff and how high the real brush is was guessed.

**Nothing of this has run on a K1C, K1 SE, K1 Max or K1 Max SE with Datel OS.**
