# Datel OS documentation

## Documents

| Document | Contents |
|---|---|
| [INSTALL.md](INSTALL.md) | Backup, flashing, trial boot, both slots, going back to stock, recovery |
| [BOOTLOADER.md](BOOTLOADER.md) | How the stock bootloader starts the printer, and an open one with a boot counter: what ran on the reference printer, how it was written and the way back |
| [KALICO.md](KALICO.md) | The Klipper host (zklippy) and the MCU firmware: configuration conversion, probe and input shaper calibration, fans |
| [CAMERA.md](CAMERA.md) | Camera settings, OrcaSlicer, timelapse |
| [BUZZER.md](BUZZER.md) | The on-board buzzer: print notifications, `M300` and `BEEP`, `k1os-beep` |
| [TWITCH.md](TWITCH.md) | Twitch live stream: setup, Mainsail dialog, overlay, automatic title |
| [DIAGNOSTICS.md](DIAGNOSTICS.md) | Watchdog, the journal after a hang and on another machine, the health line, the flight recorder, the CPU clock and floating point, what happens out of memory |
| [FAN-FEEDBACK.md](FAN-FEEDBACK.md) | Fan telemetry: commanded outputs vs. missing tachometer feedback and future options |
| [DEVELOPMENT.md](DEVELOPMENT.md) | Layer layout, build, kernel and image internals, design decisions |
| [HARDWARE.md](HARDWARE.md) | K1 hardware as found on the stock system: partitions, pins, peripherals |
| [RELEASE.md](RELEASE.md) | Release files, the build runner, cutting a release |
| [NOTES.md](NOTES.md) | Engineering log: findings and measurements by date |
| [LIMITATIONS.md](LIMITATIONS.md) | What to know before installing |
| [HISTORY.md](HISTORY.md) | What each version brought, and what ran before each release |
| [LICENSES.md](LICENSES.md) | Licences of the components in the image |
| [SLICER-PROFILES.md](SLICER-PROFILES.md) | The Creality K1C Cura profile in `profiles/`: what was tested and the profile values |
| [CFS-SUPPORT.md](CFS-SUPPORT.md) | CFS (Creality Filament System) on the K1: known hardware and RS485 protocol, references, missing pieces in Datel OS |

## Repository layout

| Path | Contents |
|---|---|
| `meta-creality-k1/` | The Yocto layer: machine and distro, kernel recipe with the K1 device tree, printer software, Datel OS services |
| `kas-creality-k1.yml` | kas configuration of the build |
| `build.sh` | Builds in Docker |
| `tools/` | `flash-slot2.sh` (install over SSH), `release.sh`, `shaper-fit.sh`, `rtos-splash.py`, `usbboot/`, `fptest/` (floating point consistency tests and a tool that changes the CPU clock) |
| `hardware/` | Stock device tree, module parameters, live GPIO state and the display of the reference printer |
| `docs/` | Documentation |
| `site/` | The website, published to GitHub Pages |
