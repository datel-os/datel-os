# Installing Datel OS

Datel OS is written over SSH into the eMMC slot the printer is not running from. Stock runs from slot 1 (kernel `mmcblk0p5`, system `mmcblk0p7`); the first install goes into slot 2 (`mmcblk0p6`, `mmcblk0p8`). Nothing else on the eMMC is touched: the bootloader, the RTOS of the third core and the stock system in slot 1 stay as they are.

## Before you start

- A K1 with mainboard CR4CU220812S11 or S12 running stock firmware 1.3.x, or a K1C or K1 SE, see [below](#k1c-and-k1-se), or a K1 Max or K1 Max SE, see [below](#k1-max-and-k1-max-se). Verified on one K1; see [Limitations](LIMITATIONS.md).
- Root over SSH on stock. Creality publishes the root password in its rooting guide; Datel OS keeps the same root password, so `ssh root@<ip>` with it works on both slots. The scripts run without a prompt, so copy your key once; Datel OS takes it over from `/usr/data/k1os/ssh/authorized_keys`:

```bash
ssh-copy-id -i ~/.ssh/k1_printer_ecdsa.pub root@<ip>
```

- The release files (`gh release download vX.Y.Z -R datel-os/datel-os -D dl/`, then `shasum -a 256 -c SHA256SUMS` in `dl/`) or your own build, see [DEVELOPMENT.md](DEVELOPMENT.md).
- The printer must not be printing. `tools/flash-slot2.sh` refuses to write while a print runs or is paused, and also when it cannot find out: it asks Moonraker, which Datel OS runs and stock does not unless you added it. From such a stock, put `IDLE=1` in front of the write command to say that nothing prints.

### K1C and K1 SE

Experimental: read [Limitations](LIMITATIONS.md) first. The same files serve all these printers. The difference is the slot: stock 1.3.5.22 on these two usually runs from **slot 2**. Look:

```bash
ssh root@<ip> cat /proc/cmdline
```

- `root=/dev/mmcblk0p8`: stock runs from slot 2. Put `SLOT=1` in front of every `tools/flash-slot2.sh` command below, and back up p6 and p8 besides the partitions named below.
- `root=/dev/mmcblk0p7`: stock runs from slot 1, as on the K1. Nothing changes.

The script refuses to write the slot that is running. Where this guide says that stock is in slot 1, read the other slot. The `.ota.img` package has not been tried on these printers.

### K1 Max and K1 Max SE

Experimental, and **nobody has started Datel OS on either yet**. The files are the same. What the configuration takes from the printer's stock files: the 300 mm bed with its mesh, the wipe pad, belts, limits, the bed heater. What cannot be known from them is how the load cells of the larger bed answer. So, on the first start:

1. Find the slot as [above](#k1c-and-k1-se), back up, write, restart. Take everything off the bed: the load cells' zero is measured on the first start.
2. If the screen stays dark, the panel is one Datel OS does not know. Go on in Mainsail, and tell us the line `dmesg | grep st7701` prints: it names the `lcm_id` and the panel the kernel took.
3. In Mainsail's console run `LOAD_CELL_DIAGNOSTIC`: all four gauges have to give samples without errors. Then `LOAD_CELL_READ`, once with the bed empty and once while you press on it with a finger. The force has to change by hundreds of grams; the probe stops on a change in either direction. **If it does not change, do not home the printer.**
4. Put your hand on the power switch and run `G28`. The nozzle comes to the bed at 3 mm/s and has to stop and lift at the first touch. If it keeps pushing, switch the printer off.
5. Calibrate the load cells with a known weight, `SHAPER_CALIBRATE`, then print something small and watch the first layer ([calibration](KALICO.md#calibration)): the shaper values the printer starts with are a K1's.

A K1 Max on which 1.8.0 or older was tried keeps the configuration made then, which homes Z at 10 mm/s and takes the bed for a 220 mm one. Move it away before the first homing and restart; it is made anew from the stock files:

```bash
ssh root@<ip> mv /usr/data/k1os/printer_data/config /usr/data/k1os/printer_data/config.old
```

### Back up the eMMC

Strongly recommended before the first write. Read partitions p1 to p5 and p7 from stock, about 330 MB:

```bash
for p in 1 2 3 4 5 7; do ssh root@<ip> "dd if=/dev/mmcblk0p$p bs=1M" > mmcblk0p$p.bin; done
```

Compare each file's MD5 with `md5sum /dev/mmcblk0pN` on the printer. Going back to stock from a running Datel OS is writing these files back.

## Write the inactive slot

The script runs from the repository checkout. `PRINTER` is the SSH target, `KEY` the private key (default `~/.ssh/k1_printer_ecdsa`), `KERNEL` and `ROOTFS` the images. Without an option it only checks.

1. Check: the right slot runs, the marker is as expected, nothing prints, the images fit the partitions.

```bash
KERNEL=dl/datel-os-vX.Y.Z-xImage ROOTFS=dl/datel-os-vX.Y.Z-rootfs.squashfs PRINTER=root@<ip> tools/flash-slot2.sh
```

2. Write both partitions, read them back and compare the MD5. The marker is not touched. From stock without Moonraker the command starts with `IDLE=1` (see above).

```bash
KERNEL=dl/datel-os-vX.Y.Z-xImage ROOTFS=dl/datel-os-vX.Y.Z-rootfs.squashfs PRINTER=root@<ip> tools/flash-slot2.sh --write
```

3. Point the boot marker in `mmcblk0p1` at the new slot.

```bash
KERNEL=dl/datel-os-vX.Y.Z-xImage ROOTFS=dl/datel-os-vX.Y.Z-rootfs.squashfs PRINTER=root@<ip> tools/flash-slot2.sh --switch
```

4. Restart. From stock **power the printer off and on** (the MCU firmware changes only on a cold start). From a running Datel OS a `reboot` is enough.

## Updating from the screen

From Datel OS 1.2.0 on, Settings > System update on the touch screen asks GitHub for the latest release of datel-os/datel-os. Install downloads its kernel and system into `/usr/data/k1os/update`, checks them against the release's `SHA256SUMS` and has `k1os-update` write them into the slot that is not running, in the same order as `tools/flash-slot2.sh` (the slot reads as empty until the write was read back). Then the next boot points at that slot and, with the open bootloader, its boots are counted with 30 s on the watchdog. The printer keeps working until you restart it; the new system starts as a trial and asks on the screen whether to keep it.

Nothing is downloaded or written while a print runs or is paused, or while Klipper does not say whether one does. A system that is itself on trial does not install: the other slot holds the system its trial falls back to, so keep it first.

The same over HTTP (Moonraker component `k1os_update`): `GET /server/k1os/update`, `POST /server/k1os/update/check`, `POST /server/k1os/update/install`; progress goes out as `notify_k1os_update_changed`. Over SSH: `k1os-update install <xImage> <rootfs.squashfs>`.

Tested on 29 November 2026 from slot 1 (kept, the version made to read 1.0.1): the release v1.1.0 was downloaded and written into slot 2 in 50 s, both partitions read back equal to `SHA256SUMS`, the printer started slot 2 as a trial and passed the 23 checks of the release test, and a restart without keep went back to slot 1.

## Trial boot and keeping a slot

Datel OS boots as a trial. Its first step, before any file system is mounted, points the marker back at the other slot. If anything hangs after that, a power cycle brings the previous system back. The new slot stays only after:

```bash
ssh root@<ip> k1os-slot keep
```

Without SSH the same is `SLOT_KEEP` in Mainsail's console, and `SLOT_STATUS` there says which system runs and where a power cycle goes. A printer whose configuration was made by a version before these macros needs the line `[include /usr/share/k1os/slot.cfg]` in `k1os_kalico.cfg` once; `curl -X POST http://<ip>/server/k1os/slot/keep` works without it.

`k1os-slot status` shows the running slot, the next boot and whether keep is set; `k1os-slot release` undoes it. The keep is the slot's own: `/usr/data/k1os/boot-keep` holds the name of the slot that was kept, so a later update into the other slot starts as a trial again and needs its own `k1os-slot keep`. (Up to 0.8.1 the file only had to exist and the next system inherited it; such a file keeps the old system and no newer one.)

While `tools/flash-slot2.sh --write` writes a slot, the first block of its kernel and of its system is zero, and the trial boot does not point the marker at such a slot: if the write breaks off, the running system stays the next boot, and `k1os-slot status` says that the other slot holds no system. Run `--write` again. A Datel OS up to 0.8.1 in the running slot does not make this check.

What the trial boot does not cover: a kernel that hangs before the first service, for example because of the device tree. Then every boot goes to the new slot and only the USB mask-ROM boot swaps the marker back, see [Recovery](#recovery). A bootloader that counts the starts of a new slot and goes back by itself is built but has not run on a printer: [BOOTLOADER.md](BOOTLOADER.md).

## First start

- The IP address may change. Datel OS identifies itself to the DHCP server with the MAC address, like stock, but routers differ. Find the printer by its host name `datel` or by the Moonraker port 7125.
- Wi-Fi settings are copied from stock on the first start (`/usr/data/wpa_supplicant.conf` to `/usr/data/k1os/`). Later changes do not propagate between the systems.
- Mainsail is at `http://<ip>/`. The camera and the printer name are registered automatically.
- **Klipper:** the stock configuration is converted to Kalico once and the three MCUs get the open firmware on the first cold start, about 10 s. After a warm restart from stock the main MCU stays in shutdown; `k1os-mcu-recovery` sends the one `FIRMWARE_RESTART` that fixes it. When Klipper is ready for the first time, `k1os-first-tare` measures the zero of the load cells under the bed and saves it, which restarts Klipper once more: leave the bed empty until then. Homing before that stops with "reference_tare_counts not calibrated". Calibration and fans are described in [KALICO.md](KALICO.md).
- **Slicer:** add `TIMELAPSE_TAKE_FRAME` to the layer change G-code if you want timelapses, see [CAMERA.md](CAMERA.md). OrcaSlicer's device tab needs the camera "K1 (snapshots)".

## Datel OS in both slots

Once Datel OS runs from slot 2 and you are happy with it, the same images can go into slot 1:

```bash
SLOT=1 KERNEL=… ROOTFS=… PRINTER=root@<ip> tools/flash-slot2.sh --write
```

followed by `--switch` and a reboot. `SLOT=` names the target; the script refuses to write into the running slot. From then on A/B serves Datel OS alone: an update goes into the slot that is not running, and the trial boot falls back to the previous Datel OS. Stock is gone from the printer at that point, and with it the display, so keep the backup.

## Going back to stock

- While stock is still in the other slot: power the printer off and on before `k1os-slot keep` was run, or `k1os-slot release` and reboot afterwards. Stock reflashes the MCU firmware itself.
- When both slots hold Datel OS: write the backed-up kernel and system back from the running Datel OS into the other slot, then `k1os-slot release` and reboot. `k1os-slot status` names the running slot; never write that one. Running from slot 2 (`ota:kernel2`) the other slot is `mmcblk0p5` and `mmcblk0p7`: `ssh root@<ip> "dd of=/dev/mmcblk0p5" < mmcblk0p5.bin`, the same for p7. Running from slot 1 (`ota:kernel`) it is `mmcblk0p6` and `mmcblk0p8`, with the same two backup files (stock started from slot 2 has not been tried here).

## Recovery

If the printer no longer boots from either slot, the Ingenic mask-ROM USB boot loads a bootloader over the mainboard's micro USB port and can swap the marker (`usbboot --swap-ota`) or read and write partitions. Tool and procedure: [tools/usbboot/README.md](../tools/usbboot/README.md). It was needed once on the S12 board, on 14 November 2026: the marker swap brought the printer back from a kernel that stopped before the first service.

## The `.ota.img` package

Each release also contains the kernel and system packed in the format of the stock Creality updater (`CR4CU220812S11_ota_img_V9.X.Y.Z.img`; the release file `datel-os-vX.Y.Z.ota.img` renamed to that).

The stock updater takes it. On 23 November 2026, on the reference printer with stock 1.3.3.46 in slot 1, the updater's own script was run by hand over SSH:

```bash
/etc/ota_bin/local_ota_update.sh /usr/data/tmp/CR4CU220812S11_ota_img_V9.X.Y.Z.img
```

It unpacked the package, wrote the kernel and the system into slot 2 in 44 s (both read back equal to the build) and pointed the marker at slot 2. After a restart Datel OS came up as a trial, and `SLOT_KEEP` (there as `curl -X POST http://<ip>/server/k1os/slot/keep`) kept it without SSH. Klipper needed the one `FIRMWARE_RESTART` that a warm restart from stock always needs.

Not tried: the touchscreen's own update from a USB stick, which is what would start that script on a printer nobody has SSH on. The script does not compare versions in any way that matters (`[ 1.3.3.46 -ge 9.X.Y.Z ]` is an error in its shell and counts as "older"), so the package's version is no obstacle either way.
