# Limitations

What to know before installing, ordered by how much it hurts.

1. **One panel only.** The stock firmware knows six panels and picks one by the `lcm_id` its bootloader reports; Datel OS knows the one of `lcm_id=3`. On another one the screen stays dark after the boot logo; Mainsail, OrcaSlicer and SSH work as before. The backlight cannot be dimmed.
2. **No automatic fallback from a kernel that does not boot, with the stock bootloader.** The stock SPL has no boot counter. The trial boot protects from the first systemd service on; a kernel that hangs before that needs the USB mask-ROM boot ([tools/usbboot/README.md](../tools/usbboot/README.md)). That way back was needed once on the S12 board, on 14 November 2026 with the first Linux 6.18 kernel, and it worked. The open bootloader has the counter ([docs/BOOTLOADER.md](BOOTLOADER.md)), but it is installed by hand and tried on one printer only; with it, a kernel that panics is counted by itself, and one that hangs is too when the watchdog was asked for with the new slot (`WATCHDOG=30 tools/flash-slot2.sh --switch`, for kernels from k1-linux pull request 33 on).
3. **Installation needs root over SSH on stock.** Creality publishes the stock root password in its rooting guide. Datel OS keeps the same root password, so it opens both slots.
4. **MCU firmware changes only on a cold start.** When moving between stock and Datel OS, power the printer off and on.
5. **Verified on one printer:** board CR4CU220812S11, panel `lcm_id=3`.
6. **Wi-Fi is 2.4 GHz only.** The camera stream can saturate a weak link; the default is 8 fps.
7. **The CPU is slower than on stock.** At 1200 MHz the reference printer computes wrong floating point results and Kalico shuts down in the middle of a print, so the kernel runs it at 912 MHz, the highest clock that stayed clean in the test (816 MHz up to version 0.6.0). The margin is thin: at 936 MHz, the next step, the test gave a wrong result within a minute ([the measurements](DIAGNOSTICS.md#cpu-clock-and-floating-point)). Prints at 912 MHz since 16 November 2026 finished, the longest 3 h 40 min; one at five times the sliced speed stopped with "Timer too close", for a reason not settled. A print at several times the sliced speed with two camera viewers and the Twitch stream at once can use both CPUs up; the Klipper host is set to tolerate stalls of up to three seconds.
8. **zklippy is new.**
   * On the reference printer it heats, homes, probes and meshes, and two prints completed under it: one of 89 minutes, and one of 18 minutes on version 0.8.0's image.
   * Its first long print stopped after 131 s, when 40 MB written to the eMMC stalled the host for 2.4 s. Since then zklippy locks its memory and reads the G-code a megabyte ahead in a thread of its own; the 89-minute print ran so.
   * A print at several times the sliced speed, the reason for zklippy, has not run under it yet.
   * Kalico's Python host is not in the image. The way back to it is the other slot, or version 0.7.0.
   * Writing large files on the printer while it prints can still stall Moonraker for seconds.
