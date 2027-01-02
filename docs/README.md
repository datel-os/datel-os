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
| [DIAGNOSTICS.md](DIAGNOSTICS.md) | Watchdog, the journal after a hang and on another machine, the health line, the flight recorder, the CPU clock and floating point, what happens out of memory, Prometheus metrics |
| [DEVELOPMENT.md](DEVELOPMENT.md) | Layer layout, build, kernel and image internals, design decisions |
| [HARDWARE.md](HARDWARE.md) | K1 hardware as found on the stock system: partitions, pins, peripherals |
| [RELEASE.md](RELEASE.md) | Release files, the build runner, cutting a release |
| [NOTES.md](NOTES.md) | Engineering log of November 2026: findings and measurements by date |
| [LIMITATIONS.md](LIMITATIONS.md) | What to know before installing |
| [HISTORY.md](HISTORY.md) | What each version brought, and what ran before each release |
| [LICENSES.md](LICENSES.md) | Licences of the components in the image |
| [Safety supervisor](../meta-creality-k1/recipes-core/k1os-safety/README.md) | Warnings about the chamber, the main MCU and the heaters: limits, macros, settings |
| [Diagnostics component](../meta-creality-k1/recipes-core/k1os-diagnostics/README.md) | `DIAG_STATUS`, `DIAG_MESH` and `k1os-diag`: the printer's state, bed mesh, resonances |
| [Chamber profiles](../meta-creality-k1/recipes-core/k1os-chamber/README.md) | Exhaust fan and heat soak by material, off by default |
| [Cura profile](../profiles/README.md) | A Cura profile for the K1C |
| [CFS-SUPPORT.md](CFS-SUPPORT.md) | CFS (Creality Filament System) on the K1: how to switch it on (simulated only), the hardware and the RS485 protocol, what nobody has checked |

## Repository layout

| Path | Contents |
|---|---|
| `AGENTS.md` | Instructions for AI agents; `CLAUDE.md` includes it for Claude Code |
| `meta-creality-k1/` | The Yocto layer: machine and distro, kernel recipe with the K1 device tree, printer software, Datel OS services |
| `kas-creality-k1.yml` | kas configuration of the build |
| `build.sh` | Builds in Docker |
| `tools/` | `flash-slot2.sh` (install over SSH), `release.sh`, `release-test.sh`, `publish-site.sh`, `shaper-fit.sh`, `rtos-splash.py`, `usbboot/`, `fptest/` (floating point consistency tests and a tool that changes the CPU clock) |
| `hardware/` | Stock device tree, module parameters, live GPIO state and the display of the reference printer |
| `profiles/` | The Cura profile |
| `docs/` | Documentation |
| `site/` | The website, published to GitHub Pages |
