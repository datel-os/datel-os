# Diagnostics and staying alive

What Datel OS does so that a printer in trouble recovers by itself and leaves a trace of what happened. For a summary of the printer's state (`DIAG_STATUS`, `k1os-diag`) see the [diagnostics component](../meta-creality-k1/recipes-core/k1os-diagnostics/README.md), for warnings about temperatures the [safety supervisor](../meta-creality-k1/recipes-core/k1os-safety/README.md).

## Hardware watchdog

systemd pings the X2000's watchdog (`RuntimeWatchdogSec=30s`). When the system stops, the SoC resets after 30 s and boots again. Ten seconds before the reset the watchdog's pre-timeout panics the kernel (`RuntimeWatchdogPreSec=10s`), and the panic with the kernel's last lines is in `/sys/fs/pstore` after the restart; removing a file there frees its place for the next record. A print that was running is lost either way; what the watchdog saves is the trip to the power switch.

The watchdog watches systemd only. A system that is merely very slow keeps pinging; that case is what the memory settings below are for.

## The journal survives a reboot

The journal lives in RAM (`/run/log/journal`) and keeps at most 16 MiB there, at least 14 hours of it; older lines are dropped. `k1os-bootlog` writes this boot's journal to `/usr/data/k1os/log/journal-last.txt` 30 s and 5 min after boot (later lines go to the log server and to `k1os-trace`), and on its first run after a boot moves the previous file to `journal-prev.txt`:

```bash
ssh root@<ip> tail -n 50 /usr/data/k1os/log/journal-prev.txt
```

The last minute before a hang can be missing from it. For the last seconds, send the journal away.

## Sending the journal to another machine

`k1os-logstream` pipes the journal to a syslog server over TCP, one line per message. It starts when `/usr/data/k1os/logstream.env` exists:

```bash
ssh root@<ip> 'echo LOG_REMOTE=\"192.168.1.10 514\" > /usr/data/k1os/logstream.env && systemctl restart k1os-logstream'
```

On the receiving side anything that takes plain lines over TCP will do. With rsyslog (`/etc/rsyslog.d/10-remote.conf`):

```
module(load="imtcp")
template(name="RemotePerHostFile" type="string" string="/var/log/remote/%fromhost-ip%/%$year%-%$month%-%$day%.log")
template(name="RemoteLine" type="string" string="%timegenerated:::date-rfc3339% %rawmsg-after-pri%\n")
ruleset(name="remote") { action(type="omfile" dynaFile="RemotePerHostFile" template="RemoteLine") }
input(type="imtcp" port="514" ruleset="remote")
```

When the connection drops the service reconnects after 10 s and sends the last 2000 lines again, so the file can hold duplicates. `klippy.log` and `moonraker.log` are files in `/usr/data/k1os/printer_data/logs` and are not part of the stream; Moonraker's messages are, because it also writes to the journal.

## The health line

Once a minute `k1os-health` writes one line to the journal:

```
load=1.11 1.23 1.27 mem_avail=89M swap=0M mem_psi=0.00 tmpfs=3M top=python3:48M,zklippy:17M,systemd:10M,wpa_supplicant:9M wifi=-36dBm print=standby mcu=37.72C chamber=21.78C bed=23.25C nozzle=24.66C tmc=ok retx=63/0/9
```

| Field | Meaning |
|---|---|
| `load` | load average over 1, 5 and 15 minutes (two cores) |
| `mem_avail`, `swap` | memory still available, swap in use |
| `mem_psi` | share of the last 10 s in which some process waited for memory |
| `tmpfs` | RAM held by tmpfs (the journal is in there) and other shared memory, `Shmem` in `/proc/meminfo`; tmpfs pages pushed out to swap count under `swap` |
| `top` | the four biggest processes by resident memory |
| `wifi` | signal of the link; below about -80 dBm the camera stream starts to suffer |
| `print` | Klipper's print state |
| `mcu`, `chamber`, `bed`, `nozzle` | temperatures from Klipper; `mcu` is the MCU on the mainboard, the nearest reading to the SoC, which has no sensor the kernel exposes |
| `tmc` | `ok`, or the stepper drivers that report a flag beyond the normal ones. `ola`/`olb` (open load) show up at standstill and low speed without anything being wrong; `otpw`, `ot` and `s2ga`/`s2gb` deserve attention |
| `retx` | serial retransmits to the three MCUs since Klipper started; a number that keeps growing points at interference or power |

To read only these lines: `journalctl -t k1os-health`, or `grep k1os-health` on the machine the journal is sent to.

## The flight recorder

`k1os-trace` answers "what was the system doing when the print died". Once a second it samples how late its own 10 ms wake-ups come, the CPU split, CPU time and run-queue wait of Klipper, Moonraker, the camera and nginx, Klipper's move buffer and stall count, and the Wi-Fi traffic. The last 900 s stay in memory. When `klippy.log` says "Transition to shutdown state", they are written to `/usr/data/k1os/trace/<time>/`:

| File | Contents |
|---|---|
| `samples.txt` | one line a second, the column names in the second line |
| `klippy-tail.log` | the end of `klippy.log` with Klipper's own dump |
| `journal.txt` | the last ten minutes of the journal |
| `top.txt` | the processes at that moment |

`kill -USR1 $(pidof k1os-trace)` writes a recording at any time. A second in which a wake-up came more than 50 ms late or Klipper waited more than 200 ms for a CPU is also noted in the journal (`journalctl -t k1os-trace`).

Two things to know when reading it. `klippy_wait` is the sum over all of Klipper's threads in that second, not one stall. And `buffer_s` is Klipper's planning buffer of moves, not the steps already at the MCU: those go out 3 s ahead ([KALICO.md](KALICO.md#known-behaviour)).

## CPU clock and floating point

The stock boot loader runs the X2000 at 1200 MHz. At that speed the reference printer computes wrong floating point results now and then. Klipper turns one into a step that lies before the previous one and shuts down in the middle of a print:

```
stepcompress o=3 i=-19732 c=1 a=0: Invalid sequence
Internal error in stepcompress
```

`tools/fptest/fptest.c` repeats a fixed double calculation in several threads and compares every result bit for bit with the first; `tools/fptest/cpuclk.c` changes the clock on a running system. Four threads on both CPUs with the bed at 60 °C, 11 November 2026:

| CPU clock | Wrong results |
|---|---|
| 1200 MHz | about 83 rounds a minute (1 in 1000) |
| 1008 MHz | 7 in 3 minutes |
| 912 MHz | none in 25 minutes (1.28 million rounds) |
| 750 MHz | none, and a print of 127 minutes without a step error |

The search was repeated on 15 November 2026 under the 6.18 kernel, from the top down: the bed at 60 °C, the board at 37 to 41 °C, `fptest` in pieces of 30 s, and a clock was left at its first piece with a wrong result.

| CPU clock | Wrong results |
|---|---|
| 1008 MHz | 43 in 37,641 rounds, in the first 30 s |
| 984 MHz | 16 in 37,152 rounds, in the first 30 s |
| 960 MHz | 2 in 35,583 rounds, in the first 30 s |
| 936 MHz | 1 in 69,874 rounds, in the second 30 s |
| 912 MHz | none in 25 minutes (1,701,154 rounds) |

The kernel therefore reprograms the PLL at boot: the board's device tree assigns it 912 MHz, the highest clock that stayed clean, one 24 MHz step of the PLL below a clock that failed within a minute. Both searches heated the bed only; a printer that has just printed gave more wrong results than that on 11 November, so the one step of margin is thin and a print is what decides. The kernel says what it set:

```bash
ssh root@<ip> 'dmesg | grep "CPU clock"'
```

What is known and what is not: integer tests pass at 1200 MHz; a kernel without MSA and a kernel that uses the FPU on one CPU only behave the same, so it is not the kernel's FPU context code; the errors are more frequent on a warm printer and right after a print. Other X2000 boards do it too. NebulaOS measured a Nebula Pad (10 minutes per clock, warm board, both threads): 2,302 wrong results in 626,603 rounds at 1200 MHz, 174 in 519,484 at 1008 MHz, 10 in 482,619 at 960 MHz and none in 450,358 at 912 MHz. It runs at 864 MHz, because it expects about one in 750,000 at 912 MHz on that pad ([commit 86702d82](https://github.com/NebulaOS-KE/NebulaOS-kernel/commit/86702d82)). A K1C on Linux 7.3.10 gave 1 wrong result in 34,174 warm two-thread rounds at 1200 MHz (26 December 2026); lower clocks were not tested on it. A stock K1C on Linux 4.4.94 stopped in the middle of prints with the same `Invalid sequence` error ([Kalico issue 1111](https://github.com/KalicoCrew/kalico/issues/1111)), but its clock was never changed, so the cause there is open. The evidence fits a marginal silicon/board timing path in the XBurst2 double-precision FPU at 1200 MHz on the fixed 0.9 V VCORE rail as the likely explanation, worsened by heat and by both hardware threads, rather than a kernel version; the exact failing path was not found and there is no public Ingenic erratum. We know of no software-only way to keep 1200 MHz reliable.

To test a printer, build the tools with any MIPS cross compiler (`mipsel`, `-mips32r2 -mfp64 -mnan=2008 -static`, link `-lm -lpthread`) and run them for at least 25 minutes on a warm printer; a short run on a cold one gives zero at any clock and misleads:

```bash
./fptest 4 1500
```

## Out of memory

Linux has about 209 MiB of RAM on the printer. Three things keep a shortage from freezing it:

- **Swap in zram**, half the size of the RAM (`k1os-zram-swap`). Data that is not in use is compressed in place instead of program code being dropped and read back from the xz-compressed root.
- **The kernel kills a process instead of thrashing.** The multi-gen LRU's `min_ttl_ms` is 1000: when what was used in the last second cannot be kept in memory, the OOM killer runs.
- **The print is the last to go.** `OOMScoreAdjust`: Twitch stream 700, a timelapse render 500, the camera daemon 300, Moonraker -300, Klipper -900.

Tested by a process that takes 8 MB a second: it was killed after 19 s, the printer answered every second in between and Klipper stayed ready.

## Prometheus metrics

`k1os-metrics` serves the printer's and the system's values at `http://<ip>:9101/metrics`: temperatures, fans, print progress, the links to the MCUs, motor drivers, CPU, memory, disks and Wi-Fi. It is off by default. Switch it on with Settings > Metrics export on the screen, or with `METRICS_ON` in Mainsail's console (`METRICS_OFF`, `METRICS_STATUS`). The port has no password; it is meant for the local network. For Prometheus:

```yaml
scrape_configs:
  - job_name: k1
    static_configs:
      - targets: ["<ip>:9101"]
```

A dashboard for Grafana is in [grafana/datel-os.json](grafana/datel-os.json): print, temperatures, motion and MCUs, the system, the supervisor. In Grafana, open Dashboards > New > Import and upload the file, then choose the Prometheus data source and the printer at the top. It is written for Datel OS 2.1.0; on an older version some panels stay empty. Panels about a running print, such as the step lead and the motor drivers, are empty while the printer is idle.

## A look at the processes

`htop` is in the image. Over SSH it shows what each process takes of the two CPUs and of the memory at this moment; `H` lists the threads of a process one by one. The health line and the flight recorder say what happened earlier, `htop` what happens now. Its settings are kept in `/usr/data/k1os/htoprc` (`HTOPRC`, set at login), because root's home directory is on the read-only root file system.
