# Engineering log

Findings and measurements by date, kept for reference. The current procedures are in the other documents.

## 5 November 2026: verified without flashing

Learned from the bootloader backup and by reading the live stock system; nothing on the printer changed.

**Bootloader**
- The SPL selects the slot by the text in `mmcblk0p1` (`ota:kernel` or `ota:kernel2`), loads the RTOS of that slot (p3 or p4), the kernel (p5 or p6) and starts it with `root=/dev/mmcblk0p7` or `p8`.
- It has no boot counter and no automatic return to stock; NebulaOS confirms this for the same bootloader on the KE.
- A full U-Boot 2013.07 is in the image with `bootdelay=1`. Whether the SPL runs it on a normal boot is only visible on the J1 console.
- The stock kernel has no kexec.

**Wi-Fi pins (live stock, `hardware/stock-gpio-live.txt`)**

| Signal | Stock | Datel OS |
|---|---|---|
| Power PA01 | output, 0 (on) | regulator active low, always on |
| WL_REG_ON PE02 | output, 1 | `wlan-reg-on-gpios`, the driver sets 1 |
| Host wake PD05 | input with IRQ | interrupt over SDIO, PD05 in the bcmdhd node |
| 32 kHz PE23 | function clk32k | state `enable` when Wi-Fi turns on |
| SDIO msc1 PD08–13 | msc1, 4 bits | `msc1-4bit` |

**Device tree against stock**
- UARTs 1, 2, 3, 5, 7 and 9, I2C2, I2C4, msc0 and msc1 have the same pin groups as stock.
- Fixed to match stock: GPE bank voltage 1.8 V, PWM without the PC01/PC03 mux, I2C3 disabled (it sits on the console pins).
- Touch: the reference printer's display is physically disconnected, so Goodix (0x14) and tlsc6x (0x2e) could not be verified.

**Rescue without J1:** [ballaswag/ingenic-usbboot](https://github.com/ballaswag/ingenic-usbboot) loads its own SPL and U-Boot over USB in mask-ROM mode and can swap p1 or read partitions. Not yet verified on S12; a risk-free read-only test is in [tools/usbboot/README.md](../tools/usbboot/README.md).

## 7 November 2026: first starts

Datel OS started from slot 2 on the first try: kernel 6.6.157-rt79, eMMC, Wi-Fi with the stock MAC, trial mode returning the marker to stock. What failed afterwards and the fixes:

| What failed | Cause | Fix |
|---|---|---|
| SSH refused the key | poky starts sshd with `sshd_config_readonly`; sshd takes the first value of a keyword | the Datel OS block is at the top of both files (`openssh_%.bbappend`) |
| Different IP | systemd-networkd identifies itself with a generated ID, not the MAC | `[DHCPv4] ClientIdentifier=mac` |
| nginx did not run | `listen [::]:80`, the kernel has no IPv6 | line removed |
| Moonraker crashed on import | `streaming-form-data` imports `smart_open` | recipe `python3-smart-open` |
| Klipper restarted every 5 s | Creality's `klipper_mcu` does not know `-I`; `Requires=` stopped Klipper with it | `klipper_mcu -r`, `Wants=` |
| GuppyScreen crashed parsing JSON | it opens the theme for writing, which fails on a read-only root | themes copied to `/usr/data/k1os/guppyscreen/themes`; `ConditionPathExists=/dev/fb0` |

**First print and the FPU.** The first attempt died on a bug in Creality's `virtual_sdcard.py` (variables without defaults when `user_print_refer.json` is missing; fixed in the recipe). The second attempt printed for a few seconds, then the MCU shut down with "Missed scheduling of next digital out event": the host Klipper spent 90 % of its time in the kernel and `/sys/kernel/debug/mips/fpuemustats` showed 1.7 billion emulated FPU instructions. The poky `mips32r2el` tune builds the o32 FP32 ABI with legacy NaN, which the XBurst2 cannot run natively; the stock userspace is `-mfp64 -mnan=2008`. Fix: the own tune `mips32r2el-fp64` and gcc with `--with-fp-32=64 --with-nan=2008`. Side finding: `clock_gettime` costs 12 µs (OST clocksource under a spinlock, no vDSO) against 1.2 µs for a plain syscall.

**Camera.** The Creality camera (UVC 0c45:6366) delivers MJPEG and H.264 straight from the hardware. Upstream uStreamer 6.67 forwards the MJPEG; the NebulaOS fork is not needed.

## 8 November 2026: Kalico in both slots

Slot 1 was overwritten with Datel OS as well; stock is gone from the reference printer and its partitions are in the backup. Slot 1 booted and Klipper was ready without `FIRMWARE_RESTART`, which was only needed after a warm restart from stock.

## 8 November 2026: Helix video codec

Stock Creality recorded its timelapse with the X2000's Helix block: its Klipper called `capture 0` at each layer change, `cam_app` pushed the MJPEG frame through the hardware and `ffmpeg -vcodec copy` wrapped the result into MP4. The NebulaOS kernel tree carries the vendor driver in `module_drivers/`, compiled out.

- Enabled with a 32 MiB DMA pool at 0x0e000000; Linux RAM drops from 243 to 216 MiB. `helix-venc` registers as `/dev/video1`; the UVC camera moves to video0 and 2 to 4.
- Rate control: the vendor offers a prebuilt `librc.a_shipped` or a netlink server that neither NebulaOS nor stock ships. Datel OS adds a third Kconfig choice without rate control (fixed QP), later with the QP taken from V4L2 controls so that userspace can regulate the bitrate.
- The first job ever sent to the Helix, a JPEG decode, stopped the whole SoC without a panic. Clocks and memory were in order (`power_helix` is a power gate on `div_ahb0` at 300 MHz; there is no separate VPU clock). The hang did not reproduce on the kernel with patch `0003`, in thousands of frames since, with the hardware watchdog armed (`/dev/watchdog0`). Its cause is unknown, so the timelapse render decodes JPEG in software by default and `HELIX_JPEG=1` enables the hardware decoder.
- Measured: JPEG decode 10 ms and H.264 encode 10 ms a frame at 1280×720, both waiting on the hardware; software JPEG decode 49 ms. 12 frames at QP 28 give 35 KB of H.264 (Main 3.1); the same frames as MJPEG in an MP4 are 2.1 MB. A render through Moonraker takes 2.7 s.
- The V4L2 M2M core runs one job at a time per device: three timelapse renders during a running stream finished at their usual speed while the stream kept its frame rate.

## 8 November 2026: Twitch stream

- Live on the channel: 1280×720 at 8 fps, 2968 kbps download bitrate including the 32 kbit/s audio track, keyframes every 16 frames, 0 skipped frames, 6.8 s latency, codec `avc1.4D401F`.
- On the printer: 26 % of both cores busy with the stream against 13 % without (ffmpeg 4 %, `k1os-stream` 1 %); Mainsail's MJPEG camera kept its 8 fps; 2.3 Mbit/s on the Wi-Fi link at −72 dBm.
- The graph panel costs 0.5 to 0.7 % of one core on top of the text bar's 2 %.
- Controls: Start in the dialog started the service in 1 s, the first title update followed 1 s later; the device-code login completed 37 s after the code was shown; Stop took 1 s.
- Found on the way: Moonraker's service control needs `sudo` in the image even as root, and a static unit that was never started is not listed, so it needs an ordering reference from a started unit. The Twitch player embeds only into HTTPS pages from listed hosts, so the iframe webcam stays black with Mainsail on HTTP.
- An early crash of the streamer when a timelapse render started was its own JPEG parser bug, fixed; it was not a codec conflict.

## 9 November 2026: Mainsail stalls on connect

- Every time Mainsail connected, Moonraker logged `EVENT LOOP BLOCKED` for 6-9 s and the UI looked dead, worst during the start of a print when Klipper keeps one of the two cores busy. Cause: `server.files.list` and `server.files.get_directory` build the listing on the event loop thread (`os.walk`, a `stat()` per file, the in-memory metadata cache); with 273 files in `gcodes` since December 2023 that took 2.0 s and 2.7 s on the X2000 (0.3 s and 0.4 s with 34 files). Moonraker v0.11.0 upstream.
- Fix in the Moonraker recipe: `0001-file_manager-build-file-listings-off-the-event-loop.patch` runs both listings through `event_loop.run_in_thread`, the way the move and copy handlers already do. Nothing else in the handlers touches state that needs the loop thread.
- The old files were moved to `/usr/data/gcode-archive` on the printer (outside Moonraker's roots).
- Unrelated, same day: the bed `max_temp` of the stock S12 config is 115 and the ASA profile asked for exactly 115; a 0.1 degree overshoot shut the MCU down. The printer now runs with 120 (stock S11 ships 120, S10 125, same heater and thermistor).

## 9 November 2026: boot time

- Measured on v0.3.1 from the journal (`systemd-analyze` is not in the image; `systemctl show` gives the same stamps). Seconds from the kernel start, the stock bootloader before it is not measured (J1 console): root mounted 1.3, systemd 2.6, `basic.target` 11.6, `k1os-wifi` 12.5 (wlan0 existed from 9.3), Wi-Fi associated 16.2 and DHCP 16.9, Klipper start 13.8 with "Start printer" at 25.8, Moonraker start 17.3 with the HTTP server up at 45.6, Klippy ready in Mainsail at 47.
- Two findings. `sshd_check_keys` generated an RSA host key into `/var/run/ssh` on every boot, 42 s of one core from 12 s to 54 s, right under the two Python start-ups: poky's `sshd_config_readonly` ends with `HostKey /var/run/ssh/...` lines that the Datel OS block in front of it does not override (HostKey is cumulative). Moonraker blocks its event loop for 7 to 9 s between the component post-inits and `start_server`, since 7 November afternoon (restarts that morning took 9 s end to end, since then 19 to 21 s); the stall is not in the `component_init` of `timelapse` or `k1os_stream`, both are non-blocking, and still needs a stack dump during a restart to name it.
- Changes: the bbappend drops the `/var/run/ssh` HostKey lines and `k1os-datadir.service` is ordered before `sshdgenkeys.service`, so sshd finds the persistent keys and generates nothing. `k1os-datadir.service` and `k1os-wifi.service` run with `DefaultDependencies=no` right after `usr-data.mount` and the wlan0 device instead of after `basic.target`. `moonraker.service` no longer waits for `network-online.target` (6.6 s of `systemd-networkd-wait-online`); it listens on 0.0.0.0 and its own start-up is longer than the Wi-Fi association.
- Result on the first boot with the changes (10 November, a warm `reboot` into slot 2): `sshdgenkeys` took 1.3 s and `/var/run/ssh` stays empty; Moonraker went from service start to a listening HTTP server in 20.4 s instead of 28.3 s and logged no `EVENT LOOP BLOCKED` at start-up (post-inits to `start_server` 3.2 s instead of 9.2 s; whether the freed core or the file-listing patch in the same build did that is not separated); Moonraker starts 2.3 s after `basic.target` instead of 5.7 s and listens 22.7 s after it instead of 34.0 s. No failed units, no ordering cycle, Klipper ready.
- The absolute times of that boot do not compare with the cold boot above: after a warm reboot the MCUs run their application, `k1os-mcu-update` waits for the bootloaders from 5.1 s to 30.5 s and, being `Before=sysinit.target`, holds `basic.target` until 30.9 s (11.6 s after power-on). Moonraker listened at 53.6 s, Klippy was ready at 61.4 s. The earlier Wi-Fi start cannot show there either, `k1os-datadir.service` is ordered after the update. A cold-boot measurement of the new image is still missing.
- Warm reboots fixed the same night: `k1os-mcu-update` passes `--quick` to `k1os-mcu-flash` when the kernel log has no `ingenic_rtc: rtc power on reset` line (printed only when the RTC scratch register lost its value, that is after a power-on), and the probe then runs two rounds with a 0.5 s reply timeout instead of 20 s with 2 s. A bootloader that is there after all still answers the first round. Tried from `/tmp` with Klipper stopped: 3.5 s for the three ports against 20.4 s for one. Next warm reboot (slot 1): the update ran from 5.1 s to 11.8 s instead of 30.5 s, `basic.target` at 12.2 s, Moonraker listening at 33.7 s instead of 53.6 s, Klippy ready at 42.1 s instead of 61.4 s; from the `reboot` command to an answer on port 7125 it took 45 s instead of 71 s. Wi-Fi came up at the old time (DHCP at 16.8 s): `k1os-datadir.service` still follows the update, which now ends about when `basic.target` would be reached anyway.
- What is left is Python: Moonraker needs 19 s from start to listening (7 s of it imports) and Klipper 12.5 s to "Start printer" plus 15.5 s until it is ready.

## 10 November 2026: a hang in the middle of a print

- The printer stopped answering 50 minutes into a print, on a build with go2rtc and the Twitch stream running; klippy.log and moonraker.log simply end. Nothing told why: the journal was in RAM and the copy on disk was overwritten 30 s into the next boot. The cause of that hang is not proven.
- What was then seen live, twice the same evening: with Wi-Fi at -85 to -89 dBm go2rtc grew from 30 to 62 MB in five minutes and available memory fell from 70 to 30 MB. go2rtc queues up to 4096 packets for a WebRTC viewer; from the Helix encoder a packet is a whole frame of 40 kB. A reader of `stream.mp4` that stalls (the Twitch path) only makes it drop frames. Reproduced off the printer with the network limited by `tc tbf` (not netem, which does not make UDP sends block): 35 -> 64 MB in three minutes; with a 2 MiB limit on the queue it stops at 36 MB. go2rtc is built from source for that patch.
- Why short memory froze the printer instead of killing something: no swap, so the kernel dropped program code and read it back through xz from the squashfs with a single decompressor, and that still counted as progress. klippy, go2rtc and Moonraker had the same OOM score within 3 %. Now: zram swap, the multi-gen LRU with `min_ttl_ms=1000`, `OOMScoreAdjust` on the units. A process taking 8 MB a second is killed after 19 s and the printer answers every second in between.
- The Helix codec was the other suspect (its first job once stopped the SoC, 8 November). Ten boots in which a hardware JPEG decode was the first job of the codec all passed, 15 to 35 ms.
- uStreamer: a snapshot request hung when nobody else was watching, 1 in 40 on an idle printer and 25 in 150 with both cores busy. The JPEG thread exposed the frame (waking the HTTP thread) before it counted the snapshot as processed. With the order swapped: 0 in 300.
- `iw` reports `rx bitrate 1.0 MBit/s` and 69 000 failed transmissions on the bad evening; a 75 MB upload to the printer took 19 minutes until go2rtc was stopped, then under one. With the regulatory database in the kernel the domain is the country from `wpa_supplicant.conf` instead of the world default.

## 11 November 2026: wrong floating point results at 1200 MHz

- Three prints on Kalico `nov2026` ended after 18 to 33 minutes with `stepcompress ... Invalid sequence`: a step computed a few hundred microseconds before the previous one, on a different stepper each time. The flight recorder showed no overload at those moments.
- A test that repeats a fixed double calculation gave wrong results in about 2.5 % of the rounds with two threads and none with one. The first reading, "floating point on two CPUs at once", led to a kernel that uses the FPU on CPU 0 only. It made the errors about 25 times rarer, not zero, and a print still died of one.
- Further readings that measurements disproved one by one: the kernel's MSA handling (a kernel without MSA behaves the same), the mainboard temperature (errors continued at 32 °C with the board fan running), the bed heater switching, Klipper running next to the test, floating point emulation on the other CPU.
- What held every time: the CPU clock. Same kernel, same binary, switched back and forth on a running system: errors at 1200 and 1008 MHz, none at 912 and 750. The numbers are in [DIAGNOSTICS.md](DIAGNOSTICS.md#cpu-clock-and-floating-point). The kernel now sets 816 MHz at boot; the FPU restriction was removed again.
- Lesson: several conclusions that day came from tests of 15 to 30 seconds on a cold printer, which give zero at any clock. The error rate differs by a factor of sixty between a printer after a print and one with only the bed heated.
- With less CPU, Klipper's stalls became the next failure: `Timer too close` after stalls of 0.6 to 2.1 s. Kalico sends steps only 0.45 s ahead; the 2 s it reports as its buffer is planned moves, not steps. Patched to 3 s, see [KALICO.md](KALICO.md#known-behaviour).
- Load that was found on the way and removed: Moonraker's `systemctl show` every two seconds (14 to 17 % of a CPU in systemd), `k1os-bootlog` writing the whole journal every minute (3.4 MB after six hours), a camera viewer on a weak link asking for 93 000 packets again.

## 12 November 2026: timelapse decodes JPEG on the Helix

- The render decoded its JPEG frames in software since the freeze of 8 November and kept one CPU at 100 % for as long as it ran. Measured at 816 MHz on 150 frames of 1280×720: software 64 to 67 ms a frame and 12 s for the render, the Helix 11 ms and 4.1 s.
- Twenty renders of the same frames gave the same H.264 file each time, no failed frame. The decoded pictures differ from libjpeg-turbo's by 0.5 on average and 3 at most (of 255).
- The Helix decoder is now the default. When it cannot be set up or refuses a frame, the run goes on in software; `HELIX_JPEG=0` asks for software from the start. A JPEG cut off after 20 kB is not refused: the Helix returns a picture for it without an error.

## 13 November 2026: the Helix without the vendor's driver

A kernel without PREEMPT_RT (6.6.162) stopped without a message within two seconds of the first WebRTC viewer, three times out of three, and the watchdog reset it. The same kernel ran the camera alone and the codec alone.

- The kernel log sent to the syslog server showed three warnings right before the stop, all from `jpeg_decoder_decode()` in the vendor's driver: a picture whose data came out zero bytes long. Its JPEG header parser checks no length. With a header that runs past the end of the frame the length of the data becomes negative, and the `memcpy` that follows runs across kernel memory, which fits a stop without a message. The freeze of 8 November was most likely the same.
- The camera itself delivers whole frames on that kernel (180 from a stream, four stream starts of 60 frames). What reached the decoder was a short frame from the path through k1os-stream; where it came from was not found.
- The driver was replaced, not patched: the kernel keeps only the codec's power, interrupt and memory (`k1os-helix.c`, `/dev/helix`), and the parser, the H.264 headers and the codec's jobs are Zig in `k1os-helix`. Reference data came from the vendor's C compiled on a computer: 400 encoder configurations agree word for word, and on the printer 60 pictures came out bit for bit as from the vendor's driver.
- The vendor's driver maps its buffers uncached. A copy of 128 kB into such memory takes 3.8 ms on this SoC, into cached memory 0.17 ms. `/dev/helix` maps cached and does the cache work for the ranges a job names. A test that writes on one CPU and starts the job on the other, and the reverse for what the codec wrote, found no stale byte in 100 rounds each way.
- The codec's power gate takes 742 µs to open and the clock framework waits for it with interrupts off. The vendor's driver switched the power for every job: sixty times a second under a stream. With the power kept for half a second after a job, the kernel's CPU time per job fell from 0.79 ms to 0.06 ms.
- Through the new driver a 1280×720 decode takes 6.8 ms and an encode 8.9 ms. The camera daemon with one WebRTC viewer at 30 fps uses 7 % of a core without the overlay and 20 % with the graph panels; the panels are the rest, composed on the CPU byte by byte.
- The software JPEG decoder (libjpeg-turbo) left the timelapse: it was there because the hardware decoder was not trusted. A damaged frame is now refused by the parser and left out.

## 15 November 2026: the printer on the far access point

- The network the printer is tested in has two access points with one name: a near one that is 802.11g only (heard at -30 dBm, 54 Mbit/s at most) and a far one with 802.11n (heard at -68 to -77 dBm). On 14 November the printer was found on the far one twice after a boot, and it stays where it is: the chip's own roaming is off, and wpa_supplicant stopped scanning once it was connected.
- 30 starts of wpa_supplicant 2.10 as the image had it: 19 took the near one, 11 the far one, each time at the first attempt. In those 11 the far one was heard at -69 or -70 dBm.
- Why: `wpa_scan_result_compar()` caps both signal-to-noise ratios at 25 dB and, when the capped values are less than 7 dB apart, sorts by the estimated throughput. The near one's 59 dB count as 25, the far one's 19 dB (-70 dBm) are within 7 of that, and its estimate (55,250 kbit/s for 802.11n at 19 dB) is above the 54,000 of 802.11g. At -71 dBm the difference is 7 and the signal decides. Upstream's code of this day does the same.
- With the patch (a BSS that is at least 7 dB weaker needs an estimate at least 20 % higher) the near one stood first in the sorted results of all 54 starts, with the far one in the results every time. In 2 of them, and in one start later, the near access point refused the association (status 16 from the driver), each time within seconds of the printer having left it, and wpa_supplicant went on to the far one.
- For that, and for an access point that is still starting when the printer looks for it, the image sets a background scan: `bgscan="simple:300:-65:86400"` in `/etc/k1os/wpa_supplicant.conf`. Sent to the far access point by hand, the printer scanned after 300 s and moved back ("Allow reassociation due to difference in signal level (39 >= 6)"). brcmfmac cannot tell wpa_supplicant about signal changes ("Failed to enable signal strength monitoring"), so the interval follows the signal at the moment of connecting.
- What a scan costs while connected: of 450 echoes to the gateway, one every 20 ms with a scan in the middle, none was lost; in six stretches of about 60 ms within one second the answers took up to 95 ms (2 ms otherwise). Measured twice.
- A move from the far access point to the near one left the printer unreachable from a computer on the network for five minutes (5 min 3 s), while it was connected and its own log shows nothing; moves the other way did not. Presumably the access point it left keeps it as its own station for that long. Nothing the printer can change, and one more reason to take the right access point the first time.
- Restarting wpa_supplicant about 100 times for these measurements gave 11 warnings from brcmfmac (`brcmf_remove_interface`, `core.c:970`), each when the P2P device that wpa_supplicant creates beside wlan0 was removed. With `p2p_disabled=1` in the image's settings no such device is made, and 19 stops in a row gave none.

## 15 November 2026: invalid bytes after a connect

- After two of six boots under the kernel's new serial driver Klipper counted 19 and 18 invalid bytes on the main MCU's link, where the boots before had read 0. The driver was the suspect and was not the cause: with Klipper stopped and its own connect sequence run on the port, 4 of 150 connects under the new driver and 3 of 150 under the old one had such bytes.
- The cause is Klipper's way of connecting. On every connect `stk500v2_leave()` holds the port at 115200 baud for 150 ms, and the main MCU, which a reboot of the host does not reset, goes on sending four ADC reports every 300 ms at 230400 baud. A report that lands between that function's last read and the change of the rate back stays in the buffer as five or six bytes of noise, and the session skips them together with the report after it, up to its sync byte: 5 + 14 = 19. With 20 ms more at that point, which is what a busy host does during a boot, 21 to 24 of 100 connects had them.
- Kalico is patched to read the port until it has been quiet for 3 ms before the session starts. The line is busy 0.8 % of the time, so a flush at a fixed moment would still have cut a report in two in about one connect of a hundred; waiting for a quiet line does not. Measured with the patch: 0 of 400 connects, 0 of 100 with the 20 ms added, 0 of 100 beside two processes that burn CPU, and 20 restarts of Klipper with `bytes_invalid` 0 on all three links. The wait took 3.5 ms as a rule and 11 ms at most.
- The 9 retransmitted bytes that most connects show were there before the patch and are there after it. Their cause was not looked for.
- The figures above are from the old serial driver. Under the new one the same 400 connects were run once: 0 with invalid bytes, the wait 3.5 ms as a rule and 9 ms at most.

## 15 November 2026: the CPU clock, searched again

- Under the 6.18 kernel, with the clocks on upstream's framework, the search of 11 November was run again, this time from the top down in the PLL's steps of 24 MHz: bed at 60 °C, four `fptest` threads in pieces of 30 s, the clock set with `cpuclk` in between, a clock left at its first piece with a wrong result. 1008 MHz: 43 wrong in 37,641 rounds; 984 MHz: 16 in 37,152; 960 MHz: 2 in 35,583, each in the first 30 s; 936 MHz: 1 in 69,874, in the second 30 s; 912 MHz: none in 25 minutes, 1,701,154 rounds. No oops and no trace in the kernel's log at any of them.
- At 1008 MHz wrong results were about thirty times as frequent as on 11 November (1 in 875 rounds against 1 in 25,000). The board was about 7 °C warmer at that clock this time (40.8 against 33 to 34 °C); the kind of error is the same, a result off in its last bits.
- The CPU now runs at 912 MHz, which the board's device tree in datel-os/datel-linux assigns. It is the highest clean clock with one step of margin, where 816 MHz had four, and it was chosen for speed: the CPU is what limits a fast print with the camera streaming. What decides is a print: both searches heated the bed only, and on 11 November a printer that had just printed gave far more wrong results at 1200 MHz than that.
- `fptest` does more rounds a minute under this kernel than it did on 11 November under the SDK kernel 6.6 with PREEMPT_RT: about 68,000 at 912 MHz against 51,000. The build of the program may differ between the two days, so this is not a measurement of the kernels.
- The kernel built with that device tree says "CPU clock set to 912 MHz" at boot and leaves the clock unit's two registers exactly as the search's `cpuclk` had them at that clock (CPCCR 0x9a094410, CPAPCR 0x0250086d).

## 17 November 2026: the journal filled /run

- After 39 hours of uptime on Datel OS 0.7.0, `systemctl daemon-reload` refused to run: "not enough space available on /run/systemd/. Currently, 6.0M are free, but a safety buffer of 16.0M is enforced." `/run` is the tmpfs that systemd mounts at 20 % of the RAM, 43,040 KiB. The journal in `/run/log/journal` held 35.4 MiB of it in six files, everything else 0.5 MiB. So no unit file or drop-in could be loaded until the next boot.
- Nothing in the layer set the journal's size. poky's `systemd-conf` installs `/usr/lib/systemd/journald.conf.d/00-systemd-conf.conf` with `RuntimeMaxUse=64M`, more than all of `/run`. journald then makes each file 8 MiB (an eighth of the limit) and stops only at its default keep-free of 5 % of the file system, 2.1 MiB: "Runtime Journal (...) is 8.0M, max 39.9M, 31.9M free" at boot. Without poky's line journald would have kept to 10 % of `/run`, 4.2 MiB.
- What goes in: about 1,500 lines an hour at rest and up to 2,700 an hour in the prints of 16 November, 0.6 to 1 MiB of journal files an hour. At rest nearly all of them are two lines every 5 s: k1os-stream's statistics and, since 16 November 02:13 CET, `klipper_mcu`'s "Got error -1 in write: (11)Resource temporarily unavailable". Why the second is there is in the next section.
- Reading all of it is not free: an SSH session that ran `journalctl -b` over those 35 MiB into `grep` used 17.7 s of CPU.
- The image's own drop-in, whose name sorts after poky's, now sets `RuntimeMaxUse=16M`; journald's files are then 2 MiB. By journald's arithmetic `/run` keeps about 25 MiB free, 9 MiB more than a reload needs.
- The same setting tried on the running 0.7.0 (a drop-in in `/run/systemd/journald.conf.d/`, journald restarted, the journal rotated): "Runtime Journal (...) is 8.0M, max 16.0M, 8.0M free", nothing vacuumed, the new file 2 MiB, the archived one shrunk from 8 MiB to 3.3 MiB, and `/run` 36.2 MiB free. The stream to the log server went on.

## 17 November 2026: a host MCU nobody read

- At rest half of the journal was one line every 5 s: `klipper_mcu[1117]: Got error -1 in write: (11)Resource temporarily unavailable`. It was not new. The log server, which keeps the printer's journal since 10 November, has it in all eleven boots that lasted longer than two hours, from then until the boot's end: it started 7,481 to 7,491 s after the kernel in the ten boots from 11 to 16 November, and 8,104 s after it in the one of 10 November.
- `klipper_mcu` is Klipper's Linux host MCU. It made a pseudo-tty, linked its other side to `/tmp/klipper_host_mcu` and kept that side open itself. No one else had it open: stock Creality used the host MCU only for its EEPROM module (`[mcu rpi]` with `[bl24c16f]`), and `k1os-kalico-config` has removed both from the configuration since the first Kalico image. The image still started the service at every boot.
- Like every Klipper MCU it sends a `stats` report every 5 s (5.06 s on average). Framed, it is 14 bytes: two for its message number (129 in the host MCU's dictionary), one for the 50 wake-ups in 5 s, and, by the timing below, three for each of the two sums. Unread, the reports stay in the tty: 4,095 bytes in the line discipline, then the kernel's buffers for the pty's input, which `pty.c` limits to 8,192 bytes counted in pieces of 256 that hold 512 bytes each. A model of that code fits 1,477 reports of 14 bytes, 7,477 s (13 or 15 bytes would give 8,100 or 7,062 s); this boot started the service 15 s after the kernel and logged the first error at 7,482 s. From then on the pty took nothing, and each report was a refused non-blocking write and a line.
- Read on the printer: the process's descriptors 3 and 4 were `/dev/ptmx` and `/dev/pts/0`, no other process had `/dev/pts/0` open, and `FIONREAD` on it gave 4,095 bytes waiting. Once, at 07:29:40 UTC on 16 November, a script that collected the four MCUs' dictionaries for a profile of Klipper read the pty; the errors stopped for 7,331 s and came back.
- The image no longer builds or starts a host MCU, and `k1os-trace` no longer samples one.

## Phases

0. **Rescue:** eMMC backup and USB mask-ROM boot. Backup done; USB boot described, not verified on S12.
1. **First boot:** kernel and minimal system in the inactive slot, console, SSH, Wi-Fi, `/usr/data`. Done, 7 November 2026.
2. **Printing:** Klipper, Moonraker, Mainsail. Done. Creality's Klipper served as the fallback during bring-up and was dropped on 8 November 2026; Kalico is the only system.
3. **Display:** K1 panel driver and GuppyScreen. Missing.
4. **MCUs:** open firmware for all three MCUs and flashing through the Creality serial bootloader. Done.
5. **Updates:** A/B writes and trial boot work; an updater on the printer and an open bootloader with a boot counter (`feat/uboot`) remain.
