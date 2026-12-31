<img src="docs/logo.svg" width="96" align="right" alt="Datel OS">

# Datel OS

**Open firmware for the Creality K1, K1C, K1 SE, K1 Max and K1 Max SE.** Datel OS replaces the printer's stock system with one built entirely from source: a current Linux kernel, Klipper with open firmware on every microcontroller, the touch screen, Mainsail, and a camera that streams from the printer's own video encoder. Stock stays on the printer as the way back.

Website: **[datel-os.github.io/datel-os](https://datel-os.github.io/datel-os/)** · Download: **[Releases](https://github.com/datel-os/datel-os/releases)**

## Features

- **Linux 7.3** for the K1's Ingenic X2000, maintained in the open at [datel-os/k1-linux](https://github.com/datel-os/k1-linux).
- **Klipper** with the K1's own MCU firmware built from source on all three microcontrollers, the load-cell probe and input shaping, `SHAPER_CALIBRATE` on the printer. The host is zklippy, Klipper's host as one native program.
- **Touch screen** with datel-ui, Datel OS's own: the print in progress one touch away with a progress ring, temperature graphs, files with thumbnails, control, guided filament loading, calibration, Wi-Fi and settings, all on the printer.
- **First-start guide** like the stock firmware's: network, then a self-check that levels the bed, calibrates the input shaper and tunes the nozzle (about 11 minutes).
- **Mainsail and Moonraker** in the browser, set up with the printer's name and camera on the first start.
- **Camera** as snapshots and low-latency WebRTC video, encoded by the X2000's hardware encoder; works in Mainsail and OrcaSlicer.
- **Timelapse** rendered on the printer by the same hardware encoder.
- **Twitch live stream** with print status, temperatures and statistics in the picture, controlled from Mainsail.
- **Buzzer** on the mainboard (`gpio-leds` on `PC20`): automatic print-finished and error beep rhythms, `M300` / `BEEP` macros, and `k1os-beep` over SSH.
- **Safe updates.** Two system slots: a new version starts as a trial, and a power cycle brings the previous one back until you keep it (on the screen, or `SLOT_KEEP` in Mainsail's console).
- **Updates from the screen.** Settings > System update downloads the latest release, checks it and writes it into the other slot; restart, and keep it once it runs.
- **Beeps.** The board's buzzer sounds when a print finishes or fails, and `M300` and `BEEP` work in macros.
- **Phase correction** of the X and Y motors: `PHASE_CORRECTION_CALIBRATE` measures each motor's periodic microstep error with the toolhead's accelerometer (about 12 minutes), and from then on the timing of the steps cancels it: smoother walls, quieter motion. A port of [klipper-phase-correction](https://github.com/tetsu97/klipper-phase-correction).
- **Prometheus metrics**, off by default: one switch on the screen or in Mainsail, and port 9101 serves the printer (temperatures, MCU load, step lead, print progress) and the system.
- **Stays up.** Hardware watchdog, compressed swap, a flight recorder of the last minutes before Klipper stops, the journal kept across a reboot.

## The screen

datel-ui on the K1's 800×480 panel:

<table>
<tr>
<td><img src="site/screenshots/home-printing.png" width="400" alt="Home while printing"><br>Home while printing</td>
<td><img src="site/screenshots/home.png" width="400" alt="Home, ready to print"><br>Home, ready to print</td>
</tr>
<tr>
<td><img src="site/screenshots/print.png" width="400" alt="Print: the files"><br>Print: the files</td>
<td><img src="site/screenshots/control.png" width="400" alt="Control"><br>Control</td>
</tr>
<tr>
<td><img src="site/screenshots/filament.png" width="400" alt="Filament"><br>Filament</td>
<td><img src="site/screenshots/settings.png" width="400" alt="Settings"><br>Settings</td>
</tr>
<tr>
<td><img src="site/screenshots/temperature.png" width="400" alt="Setting a temperature"><br>Setting a temperature</td>
<td><img src="site/screenshots/setup.png" width="400" alt="First-start guide: the self-check"><br>First-start guide: the self-check</td>
</tr>
<tr>
<td><img src="site/screenshots/update.png" width="400" alt="System update"><br>System update</td>
<td></td>
</tr>
</table>

## Printers

| Printer | Mainboard | Screen (`lcm_id`) | State |
|---|---|---|---|
| **K1** | CR4CU220812S11, S12 | 3 | Every release starts on it before it is published, and it prints with Datel OS |
| **K1C** (2023) | CR4CU220812S12 | 3 | **Experimental.** Ran on [K1C-Next-Gen](https://github.com/peva3/K1C-Next-Gen), a fork of Datel OS 1.6.3; no print there yet |
| **K1 SE** | CR4CU220812S12 | 1 | **Experimental.** Same as the K1C |
| **K1 Max** | CR4CU220812S11, S12 | not known | **Experimental, never started on one.** Only simulated; the lidar is not used |
| **K1 Max SE** | CR4CU220812S12 | not known | **Experimental, never started on one.** Only simulated |

On the K1C and the K1 SE, peva3 confirmed homing, bed mesh, `SHAPER_CALIBRATE`, PID and the screen with touch on that fork. Datel OS itself has not run on either: there is neither here. Its configuration for both, made from their stock files, passes homing, a print's start, pause and filament runout against simulated MCUs.

**On a K1 Max or a K1 Max SE nobody has started Datel OS yet,** neither here nor on the fork. What it does there was worked out from Creality's stock firmware and tried in the same simulation. How hard the nozzle presses on that bed before the probe stops is not measured, and a wrong value can damage the build plate: do the [first start with a hand at the power switch](docs/INSTALL.md#k1-max-and-k1-max-se).

If you try any of the four, stay at the printer for the first prints, and [tell us how it went](https://github.com/datel-os/datel-os/issues).

The printer is recognised by itself: the panel by what the bootloader reports, the rest from its own stock configuration.

## Before you install

- One of the printers above on stock firmware 1.3.x, and root access over SSH (Creality's rooting guide gives the password).
- Read [the limitations](docs/LIMITATIONS.md) first. With a panel other than those two the screen stays dark after the boot logo, and Mainsail works as usual.
- Back up the stock eMMC, see [docs/INSTALL.md](docs/INSTALL.md#back-up-the-emmc).

## Install

Datel OS goes into the system slot that stock is not running from; stock stays in the other. On a K1C or K1 SE stock usually runs from the second slot, so follow [docs/INSTALL.md](docs/INSTALL.md#k1c-and-k1-se) there, and [its part on the K1 Max](docs/INSTALL.md#k1-max-and-k1-max-se) on those two; the steps below were tried on a K1.

1. Download `datel-os-v1.9.0.ota.img` from the [latest release](https://github.com/datel-os/datel-os/releases/latest).
2. Copy it to the printer under the name the stock updater expects (version `1.9.0` becomes `V9.1.9.0`):

   ```bash
   scp datel-os-v1.9.0.ota.img root@<printer-ip>:/usr/data/tmp/CR4CU220812S11_ota_img_V9.1.9.0.img
   ```

3. Let the stock updater write it:

   ```bash
   ssh root@<printer-ip> /etc/ota_bin/local_ota_update.sh /usr/data/tmp/CR4CU220812S11_ota_img_V9.1.9.0.img
   ```

4. Power the printer off and on. Datel OS starts as a trial. Open `http://<printer-ip>/`; if Klipper reports that the MCU is shut down, run `FIRMWARE_RESTART` once. Leave the bed empty: the first start measures the zero of its load cells and restarts Klipper.
5. When you are happy, tap Keep when the screen asks (or type `SLOT_KEEP` in Mainsail's console). Until then, a power cycle returns to stock. Later versions install from the screen: Settings > System update.

Installing over SSH from a checkout of this repository (`tools/flash-slot2.sh`), Datel OS in both slots, going back to stock and recovery: [docs/INSTALL.md](docs/INSTALL.md).

## More

- [Documentation](docs/README.md): installation, Klipper and calibration, camera, Twitch, diagnostics, hardware, building.
- [What each version brought](docs/HISTORY.md).
- Build it yourself: Docker and `./build.sh`, see [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
- Licensing: our code is MIT; the image contains Linux, Klipper, Moonraker, Mainsail, LVGL and more under their own licenses, see [docs/LICENSES.md](docs/LICENSES.md).
