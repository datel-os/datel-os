<img src="docs/logo.svg" width="96" align="right" alt="Datel OS">

# Datel OS

**Open firmware for the Creality K1, K1C, K1 SE, K1 Max and K1 Max SE.** Datel OS replaces the printer's stock system with one built entirely from source: a current Linux kernel, Klipper with open firmware on every microcontroller, the touch screen, Mainsail, and a camera that streams from the printer's own video encoder. Stock stays on the printer as the way back.

Website: **[datel-os.github.io/datel-os](https://datel-os.github.io/datel-os/)** · Download: **[Releases](https://github.com/datel-os/datel-os/releases)**

## Features

- **A current system built from source:** Linux 7.3 ([datel-os/datel-linux](https://github.com/datel-os/datel-linux)), Klipper with open firmware on all three microcontrollers, Moonraker and Mainsail. The Klipper host is zklippy, one native program.
- **Touch screen** of its own, datel-ui: the print in 3D as far as it is done, a 3D preview of any G-code file, temperatures, filament loading, calibration, Wi-Fi and settings, in 13 languages.
- **First-start guide** that connects the network, levels the bed, calibrates the input shaper and tunes the nozzle, in about 11 minutes.
- **Camera** as snapshots and low-latency WebRTC video from the hardware encoder, in Mainsail and OrcaSlicer; [timelapse](docs/CAMERA.md) and a [Twitch stream](docs/TWITCH.md) with the print's status in the picture.
- **Phase correction** of the X and Y motors for smoother walls and quieter motion, measured on the printer with `PHASE_CORRECTION_CALIBRATE`. A port of [klipper-phase-correction](https://github.com/tetsu97/klipper-phase-correction).
- **Safe updates from the screen.** A new version goes into the other of two system slots and starts as a trial; a power cycle brings the previous one back until you keep it.
- **A fan that stops pauses the print.** The hotend and the mainboard fan report their [speed](docs/KALICO.md#fan-speed); when one stands still, the nozzle goes off and the screen names it.
- **Warnings:** a [supervisor](meta-creality-k1/recipes-core/k1os-safety/README.md) watches the chamber, the main MCU and the heaters and tells you in the console and with the buzzer. It only warns, unless you ask for more.
- **Small things:** [beeps](docs/BUZZER.md) when a print finishes or fails, [chamber profiles](meta-creality-k1/recipes-core/k1os-chamber/README.md) by material (off by default), [Prometheus metrics](docs/DIAGNOSTICS.md#prometheus-metrics) (off by default), a hardware watchdog and [logs that survive a crash](docs/DIAGNOSTICS.md).

## The screen

datel-ui on the printer's 800×480 panel, recorded on a K1:

<img src="site/screenshots/datel-ui.gif" width="640" alt="Going through the screens: files, control, the nozzle's temperature, filament, calibration, settings">

<table>
<tr>
<td><img src="site/screenshots/home-printing.png" width="400" alt="Home while printing: the model in 3D, green as far as it is printed"><br>Home while printing (simulator)</td>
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
<td><img src="site/screenshots/setup.png" width="400" alt="First-start guide: the self-check"><br>First-start guide: the self-check (simulator)</td>
</tr>
<tr>
<td><img src="site/screenshots/update.png" width="400" alt="System update"><br>System update</td>
<td><img src="site/screenshots/file.png" width="400" alt="A file's details"><br>A file's details (simulator)</td>
</tr>
<tr>
<td><img src="site/screenshots/calibrate.png" width="400" alt="Calibrate"><br>Calibrate</td>
<td><img src="site/screenshots/preview.gif" width="400" alt="3D preview of a G-code file, turned with a finger"><br>3D preview, turned with a finger (simulator)</td>
</tr>
</table>

## Printers

| Printer | Screen (`lcm_id`) | State |
|---|---|---|
| **K1** | 3 | **Works.** Every release starts on one before it is published |
| **K1C** (2023) | 3 | **Experimental.** Homing, mesh, calibration and the screen were confirmed by peva3 on [K1C-Next-Gen](https://github.com/peva3/K1C-Next-Gen), a fork of Datel OS 1.6.3; no print yet |
| **K1 SE** | 1 | **Experimental,** same as the K1C |
| **K1 Max**, **K1 Max SE** | not known | **Experimental, never started on one,** only simulated. The lidar is not used |

The mainboard is a CR4CU220812S11 or S12. The printer is recognised by itself.

**On a K1 Max or K1 Max SE a wrong probe value can damage the build plate:** how hard the nozzle presses on that bed is not measured. Do the [first start with a hand at the power switch](docs/INSTALL.md#k1-max-and-k1-max-se).

On any of the four experimental ones, stay at the printer for the first prints, and [tell us how it went](https://github.com/datel-os/datel-os/issues).

## Install

You need stock firmware 1.3.x and root access over SSH (Creality's rooting guide gives the password). Read [the limitations](docs/LIMITATIONS.md) and [back up the eMMC](docs/INSTALL.md#back-up-the-emmc) first.

**These steps are for a K1.** For the others follow [INSTALL.md](docs/INSTALL.md): [K1C and K1 SE](docs/INSTALL.md#k1c-and-k1-se), [K1 Max and K1 Max SE](docs/INSTALL.md#k1-max-and-k1-max-se).

1. Download `datel-os-v2.1.0.ota.img` from the [latest release](https://github.com/datel-os/datel-os/releases/latest).
2. Copy it to the printer under the name the stock updater expects, and let the updater write it. Stock stays in the other slot.

   ```bash
   scp datel-os-v2.1.0.ota.img root@<printer-ip>:/usr/data/tmp/CR4CU220812S11_ota_img_V9.2.1.0.img
   ssh root@<printer-ip> /etc/ota_bin/local_ota_update.sh /usr/data/tmp/CR4CU220812S11_ota_img_V9.2.1.0.img
   ```

3. Leave the bed empty, because the first start measures the zero of its load cells. Power the printer off and on.
4. Open `http://<printer-ip>/`. After a restart without switching the power off Klipper first reports an MCU that is shut down; Datel OS clears that by itself.
5. Happy with it? Tap Keep on the screen, or type `SLOT_KEEP` in Mainsail's console. Until then a power cycle returns to stock.

Later versions install from the screen: Settings > System update. Going back to stock and recovery are in [INSTALL.md](docs/INSTALL.md#going-back-to-stock).

## More

- [Documentation](docs/README.md) and [what each version brought](docs/HISTORY.md)
- [Building it yourself](docs/DEVELOPMENT.md) with Docker and `./build.sh`
- Licence: our code is MIT; the image contains Linux, Klipper, Moonraker, Mainsail, LVGL and more under [their own licences](docs/LICENSES.md)
