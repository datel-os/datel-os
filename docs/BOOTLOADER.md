# An open bootloader for the K1

The stock bootloader has no boot counter: a kernel that hangs before its first service is started again on every power-up, and only the USB mask-ROM boot gets the printer back ([Limitations](LIMITATIONS.md), number 2). This one counts the starts of a new slot and returns to the other slot by itself.

**It runs on the reference printer from the eMMC since 23 November 2026,** and on no other printer. No release contains it and nothing installs it; how to do it by hand is [below](#writing-it-to-the-emmc). The build on the printer was made with the layer's gcc 13; one made with the gcc 15 of Yocto 6.0 has not been started.

What was tried there:

| What | Result |
|---|---|
| Restarts and a start after the power was off | Datel OS comes up, both CPUs, `lcm_id=3`, the MCUs' bootloaders answer after a power-on |
| The boot counter | A counted start raises `k1_bootcount`; a system that comes up clears it |
| A kernel that panics | Three starts, then U-Boot points the marker at the other slot and starts it: 79 s after the restart was asked, with `k1_fallback_from=1` |
| A kernel that hangs, watchdog at 30 s | Three resets by the watchdog, then the other slot: 104 s |
| A damaged environment | The next start takes the backup copy and writes a valid first copy again |
| The stock system | Started with Creality's system in slot 1 on 29 November 2026; the bootloader survived stock's own update |

**The watchdog** is off unless it is asked for (`k1os-slot arm 30`, or `WATCHDOG=30 tools/flash-slot2.sh --switch`; the update from the screen asks for 30 s). Without it a kernel that hangs is counted only when somebody switches the power off and on. It needs a kernel that leaves a running watchdog alone, which Datel OS's does since version 0.10.0 ([datel-linux pull request 33](https://github.com/datel-os/datel-linux/pull/33)); an older one is reset within a second, three times, and the printer falls back. The watchdog's clock is the 24 MHz crystal divided by 512 and by 1024, 45 counts a second.

**The environment** has a second copy right behind the first (sectors 914 to 977), because U-Boot falls back to its built-in defaults, silently, whenever its one copy cannot be read:
* At every start a valid first copy that differs from the backup is copied over it. `fw_setenv` in Linux writes the first copy only, so the backup is at most one change behind.
* When U-Boot runs on its defaults, `k1slot` reads the first copy again; if it is still not valid, a valid backup is imported and written back. The defaults are saved only where the first copy is blank, as the stock bootloader leaves it. A first copy that holds anything else is left alone.

**No wait for a key.** U-Boot does not wait on a console nobody has connected. A key held on J1 when it starts still stops it, and `fw_setenv bootdelay 3` brings the wait back. `k1_ubms=` on the kernel command line says how long U-Boot took.

## Source and licence

| What | Where from | Licence |
|---|---|---|
| The bootloader we build | [datel-os/datel-uboot](https://github.com/datel-os/datel-uboot), `main`, at the commit `u-boot-k1_2013.07.bb` pins | GPL-2.0 (`COPYING`) |
| Under it: U-Boot 2013.07 for the Ingenic X2000 (SPL and U-Boot) | that repository's first commit, taken from [NebulaOS-KE/NebulaOS-kernel](https://github.com/NebulaOS-KE/NebulaOS-kernel), directory `u-boot/`, commit `d86790d2`; the directory has not changed there since the repository's first commit (21 December 2025, the "initial release" of Ingenic's SDK). A few files we may not pass on or have no source for are left out; the commit names them | GPL-2.0 |
| The K1 board (`board/ingenic/creality_k1`, `include/configs/creality_k1.h`, the `k1slot` command) and the changes to the SPL and to `common/main.c` | our own, the commits on top of it | GPL-2.0 |
| The USB boot tool [ballaswag/ingenic-usbboot](https://github.com/ballaswag/ingenic-usbboot) | commit c65eaa3; its `spl.bin` and `uboot.bin` are the "burner_x2000" binaries of the same SDK (September 2023), without source | GPL-2.0 (`usbboot.c`) |

What was not found: mainline U-Boot knows neither the X2000 nor XBurst2 (only the T series, through OpenIPC); NebulaOS does not change the bootloader; the boards `k1mbv01/02/04` in Ingenic's tree are another company's board with an M200 chip, not the Creality K1.

**The stock bootloader of the K1 is the same tree.** The prompt `x2000_base#`, the line `Board: halley5 (Ingenic XBurst2 X2000-V12 SoC)`, built on `Apr 26 2023` with Ingenic's gcc 7.2.0. The `INGE` parameter header in sector 0 and in the SPL is byte for byte the output of `tools/ingenic-tools/spl_params_fixer_x2000_v12.c` (PLL 624 MHz, CPCCR 0x95073310). Creality added only two things to the SPL: reading the `sn_mac` partition and the `lcm_id` parameter (below).

## How stock starts and how this bootloader starts

The first MiB of the eMMC:

| Bytes | Sectors | Contents |
|---|---|---|
| 0x0000–0x01FF | 0 | 256 bytes of `INGE` parameters for the boot ROM, and the protective MBR |
| 0x0200–0x43FF | 1–33 | GPT (10 partitions, `ota` to `userdata`; none for the bootloader) |
| 0x4400–0xA3FF | 34–81 | SPL: the `MSPL` header and block count, parameters at +0x100, code from +0x800 (runs in TCSM at 0xb2401000), padded to 24 KiB |
| 0xA400– | 82– | U-Boot (`CONFIG_SYS_TEXT_BASE` 0x80100000); stock 170 049 bytes, ours 133 496 |
| 0x6A400–0x723FF | 850–913 | U-Boot's environment, 32 KiB; all zeros on a stock printer |
| 0x72400–0x7A3FF | 914–977 | the open bootloader's backup of its environment, 32 KiB; zeros on a stock printer |

**Stock:** boot ROM → SPL. The SPL itself reads the marker in `ota` (p1), loads the RTOS of that slot (p3 or p4, 500 KiB at 0x86000000), copies the `sn_mac` partition into the RTOS's heap, starts the RTOS on the second XBurst2 core, waits until the RTOS overwrites the first word of its image (done), reads `lcm_id` from it, resets the second core, loads the slot's `xImage` (a legacy U-Boot image, load = entry = 0x80F00000) and jumps into it with argv `{0, cmdline}`. The full U-Boot in sector 82 **never runs** in a normal start (`bootcmd` is empty); it is there for Ingenic's cloner. No counter, no way back.

**`lcm_id`**, from the disassembly of the stock SPL: after detecting the panel the RTOS writes the panel's number into the word that `mapped_rtosdata_size` in the RTOS header points at (0x86085400 for `rtos`). The SPL remembers that word before it starts the RTOS, compares it afterwards and puts a changed value into `lcm_id=`. When the RTOS writes nothing, stock passes `lcm_id=0`.

**This bootloader:** boot ROM → SPL (the same SDK code with the board `creality_k1`: msc0 with 8 bits, the K1's partition table built in, the RTOS as stock does it, with `sn_mac` and with `lcm_id`, which it leaves at 0xa0000f00 as `"K1LC", id`) → U-Boot from sector 82 → `bootcmd=run k1_boot`:

```
k1slot select                 # marker in p1 + counter -> k1_slot, k1_root, k1_mem, k1_lcm
k1slot load ${loadaddr}       # the slot's xImage to 0x81000000; the other slot on a bad header or CRC
setenv bootargs console=${k1_console} mem=${k1_mem} lcm_id=${k1_lcm} init=/linuxrc \
       root=/dev/mmcblk0p${k1_root} rootwait rootfstype=squashfs ro ${k1_extra_args}
bootm ${loadaddr}
```

The kernel command line is the one the stock SPL passes (`console=ttyS2,115200n8 mem=256M@0x0 lcm_id=3 init=/linuxrc root=/dev/mmcblk0p7|8 rootwait rootfstype=squashfs ro`), so the stock kernel 4.4 and Datel OS's kernel start from it alike. Datel OS's `xImage` has the same header as stock's: an uncompressed image with load and entry address 0x80F00000. `k1_lcm_id=auto` takes the RTOS's value and, when that is 0, `k1_lcm_default` (3, this printer's panel); a fixed number in `k1_lcm_id` goes first. The result is in the run-time variable `k1_lcm`.

What it adds to stock:

- **A boot counter.** The variables `k1_trial`, `k1_bootcount` and `k1_bootlimit` (3). While `k1_trial=1`, every start raises `k1_bootcount` and saves the environment; past the limit U-Boot points the marker in p1 at the other slot, clears `k1_trial` and starts from there. See the next section for who arms and who clears it.
- **A console.** The hush shell behind a key held on J1 at the start (no wait by default; `bootdelay` in the environment sets one), `mmc`, `md`, `loadb`, `k1slot status|marker|confirm`, `saveenv`. Recovery without USB: a cable on J1 and `k1slot marker 1`.
- **A net under an empty environment.** The first start saves the built-in defaults (`k1_env_saved=1`), and even if a tool in Linux wrote an environment without `bootcmd`, U-Boot uses the compiled-in one (`common/main.c`).
- **A time limit for the RTOS.** Stock waits for the RTOS's signal for ever; our SPL goes on without it after 10 s.
- **A slot that is being written is never started.** `tools/flash-slot2.sh` zeroes the first 4 KiB of a slot's kernel while it writes; `k1slot load` finds no image header there and loads the other slot.

## The counter and Datel OS's trial boot

Datel OS already boots as a trial without this bootloader ([INSTALL.md](INSTALL.md#trial-boot-and-keeping-a-slot)): its first service points the marker back at the other slot, and `k1os-slot keep` makes the new slot stay. That protects from the first service on. The counter covers what is before it, a kernel that never gets that far. The two do not depend on each other.

| Who | What it does with the counter |
|---|---|
| `tools/flash-slot2.sh --switch` | after pointing the marker at the new slot it runs `k1os-slot arm` on the printer: `k1_bootcount=0`, `k1_trial=1`. With `WATCHDOG=<seconds>` also `k1_wdt`, the watchdog's time for every counted start |
| `k1os-slot arm [seconds]` | the same by hand, for the slot the marker names; without the seconds the watchdog is off (`k1_wdt=0`) |
| U-Boot, every start with `k1_trial=1` | counts; at the fourth start of a slot that never confirmed it writes the other slot into the marker |
| `k1os-slot confirm` (every Datel OS boot, once `/usr/data` is up) and `k1os-slot keep` | `k1_trial=0`, `k1_bootcount=0`. It writes only when one of them is set |
| `k1slot marker 1\|2` on the console | sets the marker and arms the counter |

With the stock bootloader the environment area is zero, `fw_printenv` reports a bad CRC, and `k1os-slot` does all of the above by the marker alone; `k1os-slot status` says `u-boot:  stock (no environment)`. The script's test (`k1os-slot-test.sh`, run by the recipe on the build host) covers both cases with stand-ins for `fw_printenv` and `fw_setenv`.

**Never arm the counter for the stock slot.** Stock firmware confirms nothing, so after three starts the bootloader would send the printer back. `k1os-slot release` therefore does not arm it. Without `k1_trial=1` nothing is counted and stock starts as it always did.

What nobody presses a button for: a kernel that hangs before the first service does not restart by itself unless the watchdog was asked for when the counter was armed (above). Without it the counter needs the three starts to come from somewhere, the power switch.

## What the recipe builds

`meta-creality-k1/recipes-bsp/u-boot-k1/u-boot-k1_2013.07.bb`, built with `./build.sh u-boot-k1`. An image build leaves it out; `K1OS_BUILD_UBOOT = "1"` builds it along with `k1-image`. The sizes are those of the build of 17 November 2026. Output in `build/tmp/deploy/images/creality-k1/`:

| File | What it is |
|---|---|
| `u-boot-k1-spl.bin` | the SPL as it lies from sector 34 (`MSPL` header, parameters, code), 18 024 bytes |
| `u-boot-k1.bin` | U-Boot, sector 82; also stage 2 for usbboot |
| `u-boot-k1-with-spl.bin` | the SPL padded to 24 KiB, then U-Boot: the eMMC's bytes from 0x4400 |
| `u-boot-k1-sector0.bin` | sector 0: boot ROM parameters and the protective MBR (equal to stock's) |
| `u-boot-k1-mbr-gpt.bin` | the whole first MiB as the SDK puts it together; its GPT has new GUIDs, **never write it** to a stock eMMC |
| `u-boot-k1-usb-stage1.bin` | the SPL built with `RUN_FIRMWARE_VIA_USB_BOOT`: it returns to the boot ROM after the DDR init (stage 1 for usbboot), 12 276 bytes |

The configuration `creality_k1` in `boards.cfg`: `SPL_JZMMC_SUPPORT, ENV_IS_IN_MMC, GPT_CREATOR, JZ_MMC_MSC0, SPL_PARAMS_FIXER`; `creality_k1_usb` adds `RUN_FIRMWARE_VIA_USB_BOOT`. Compiled by the layer's gcc (`-msoft-float`); the SDK's host tools (`gpt_creator`, `spl_params_fixer`, `ddr_params_creator`) by the native gcc. Changed in the SDK's own files: the SPL (`common/spl/spl_jzsdhci.c`) picks `rtos` or `rtos2` by the marker without `SPL_OS_OTA_BOOT`, reads `lcm_id` from the RTOS and limits the wait; `common/main.c` has the fallback `bootcmd`.

In the image, `k1os-base` installs `/etc/fw_env.config` (the environment's place) and pulls in `libubootenv-bin` for `fw_printenv` and `fw_setenv`.

## Compared with the stock bootloader

The build of 17 November 2026 against the reference printer's stock bootloader:

- Sector 0 (the `INGE` parameters and the MBR) is **equal**. The SPL's first 0x800 bytes are **equal**: the `MSPL` header with 36 blocks and the 256 bytes of parameters at +0x100. So are the first 64 bytes of the SPL's code (the same `start.S`). The GPT made from our `partitions.tab` has the same 10 partitions with the same sectors as stock's.
- The binaries say which source they are: `U-Boot 2013.07-k1-gd86790d2e`. The recipe writes the commit itself. Since 2 January 2027 it is one of [datel-os/datel-uboot](https://github.com/datel-os/datel-uboot).
- The DDR table (`supported_ddr_reg_values`; three chips, W97BV6MK, W63AH6NKB-BI, NK6CL256M16DKX-H1) has the same timing, mapping and sizes; stock's version of the structure is 28 bytes shorter (without the fields `phy_drvodt` and `phy_deskew`, which a newer SDK added with a "do not use" flag). Three values differed. `MR11` of LPDDR3: stock 0x02 (DQ ODT RZQ/2), the SDK 0 (off); the recipe sets stock's value, the one the board was tuned with. `DDRC_CTRL` bit 15 (`ACTPD`): stock leaves banks open in power-down, the SDK closes them first; the SDK's is kept. `DDRC_REFCNT` bit 1 for LPDDR3 (the refresh counter's divider): stock 1, the SDK 0 with the same constant 0xb6; a lower divider refreshes at least as often as stock, so the SDK's is kept.
- The SPL fits its 24 KiB and U-Boot its 384 KiB (the environment starts at 384 KiB); the recipe checks both and stops the build when one is exceeded.

## The test from RAM over USB (writes nothing)

The way to try a build without writing it: the chip's USB boot ROM (the BOOT button and micro USB) loads it into RAM. The same way leads back after a write that went wrong. It was skipped for the build on the reference printer, so **our SPL and U-Boot have not been sent through it yet**; Ingenic's own binaries have, on 14 November 2026.

Needed: usbboot built by [tools/usbboot/README.md](../tools/usbboot/README.md), a USB-UART adapter on J1 (115200; GND, RX and TX; the board supplies its own 3.3 V), micro USB to the computer, the board in mask-ROM mode (BOOT + RESET). Copy the files from `build/tmp/deploy/images/creality-k1/` to `~/k1-usbboot/`.

```bash
cd ~/k1-usbboot && sudo ./usbboot --cpu x2000 --stage1 u-boot-k1-usb-stage1.bin
```

The console should show `U-Boot SPL 2013.07 (...)`, the lines `Current Version`, `DDR: ... LPDDR3` and `run start1 firmware finished, return to bootrom!`. Then:

```bash
sudo ./usbboot --cpu x2000 --stage2 u-boot-k1.bin
```

and on the console `U-Boot 2013.07`, `Board: Creality K1 mainboard`, a countdown of 1 s. Press a key, stay at the `k1os#` prompt and try **reads only**:

```
k1slot status          # the marker, the counter, lcm_id (without the RTOS: "not reported")
mmc info               # eMMC 7.3 GiB, bus width, speed
k1slot select          # careful: saves the environment to the eMMC (k1_env_saved), the first write, see below
k1slot load            # the slot's xImage to 0x81000000, its length, CRC
bootm ${loadaddr}      # Datel OS has to come up as it does from the stock SPL
```

`k1slot select` and `saveenv` write 32 KiB at 0x6A400, in the empty part of the bootloader area. That is the first and only write the test makes, and zeros undo it (`dd if=/dev/zero of=/dev/mmcblk0 bs=512 seek=850 count=64`). To avoid even that, run only `k1slot status`, `k1slot load` and `bootm`; the kernel then gets no `bootargs`, so set them by hand first as `k1_boot` does.

What this test does not show: the SPL of `u-boot-k1-spl.bin` reading U-Boot from the eMMC (in USB mode usbboot supplies it), and the RTOS start (stage 1 returns to the ROM before it). Both are the SDK's code unchanged, which runs in the stock SPL.

If our stage 1 does not initialise the DDR on the S12: `sudo ./usbboot --uboot` loads Ingenic's `spl.bin` and burner U-Boot; our `u-boot-k1.bin` can then be sent as stage 2 in its place.

## Writing it to the eMMC

A mistake here leaves a printer that only the USB boot can bring back. Write it from the running Linux over SSH, never during a print, best after the test from RAM and with the console on J1 open.

1. Save the first MiB of the eMMC and keep the file off the printer: `ssh root@<printer> 'dd if=/dev/mmcblk0 bs=512 count=2048' > first-mib.bin`.
2. Write the SPL and U-Boot: `u-boot-k1-with-spl.bin` from sector 34 (`dd of=/dev/mmcblk0 bs=512 seek=34`, then `sync`; BusyBox's `dd` has no `conv=fsync`). It ends at sector 342, far before the environment (850) and `ota` (2048).
3. **Do not write sector 0:** our parameters equal stock's, and the MBR and GPT stay.
4. Read it back, compare the MD5, then restart.

The way back to the stock bootloader:

```bash
dd if=first-mib.bin bs=512 skip=34 count=400 | ssh root@<printer> 'dd of=/dev/mmcblk0 bs=512 seek=34; sync'
```

Stock's U-Boot is the longer one and ends in sector 414, so 400 sectors from 34 cover both. When the printer does not start at all, USB is left: `usbboot --uboot` (Ingenic's burner) and writing the backup with `--download` and `burn`, which is not tried on this board.

## What is left

- The test from RAM over USB.
- A start of the build made with gcc 15.
- `lcm_id` for other panels: `fw_setenv k1_lcm_default N`.
