# Datel OS: instructions for AI agents

Datel OS is firmware for Creality's K1 printers. This repository holds the Yocto layer (`meta-creality-k1/`), the build and release tools, the documentation and the website. What it builds runs a machine that heats and moves by itself: a mistake ends somebody's print or drives the nozzle into the bed.

[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) explains the layer and why things are as they are, [docs/README.md](docs/README.md) lists the other documents. `docs/NOTES.md` and the older sections of `docs/HISTORY.md` describe the system of their day, not today's.

## Where a change goes

Paths in the right column are below `meta-creality-k1/`.

| Change | Place |
|---|---|
| Touch screen | [datel-ui](https://github.com/datel-os/datel-ui), then `SRCREV_ui` in `recipes-printer/datel-ui/` |
| Klipper host: G-code commands, motion, probing, sensors | [datel-zklippy](https://github.com/datel-os/datel-zklippy), then `SRCREV` in `recipes-printer/zklippy/` |
| Kernel, device tree, drivers, `k1_defconfig` | [datel-linux](https://github.com/datel-os/datel-linux), then `SRCREV` in `recipes-kernel/linux/`. The layer adds no kernel patches |
| Firmware of the three microcontrollers | [datel-kalico-firmware](https://github.com/datel-os/datel-kalico-firmware), then `SRCREV` in `recipes-printer/k1-mcu-firmware/` |
| Macros, conversion of the stock configuration | `recipes-printer/kalico/files/` |
| Boot slots, updates, first start, services | `recipes-core/k1os-base/files/` |
| Everything else | the table in [DEVELOPMENT.md](docs/DEVELOPMENT.md#layer-layout) |

* A pin names a commit that is already on the branch the recipe follows. The change is merged there first.
* The Klipper host is zklippy, a Zig program. Python extras for Klipper do not load in it.
* Kalico's Python host, with the patches in `recipes-printer/kalico/files/`, and `guppyscreen` are recipes that are not in the image. A change to them changes nothing on a printer.

## On a printer

* Do nothing on a printer without its owner's word: no movement, heat, restart or write. Reading is fine.
* Right before every step that moves, heats, restarts, writes or loads the CPU, ask for the print's state, and stop at `printing` or `paused`. A check from a few minutes ago says nothing, because a slicer can start a print at any moment.

  ```bash
  curl -s 'http://<ip>/printer/objects/query?print_stats=state'
  ```

* Write a system with `tools/flash-slot2.sh`, not by hand, and only into the slot that is not running. The script refuses during a print; `IDLE=1` is the owner's word that none runs, not yours.
* Keeping a system (`k1os-slot keep`, `SLOT_KEEP`) is the owner's decision. Until then a power cycle brings the previous one back.
* Never write `mmcblk0p9`, the RTOS, the bootloader or stock's files in `/usr/data`. Datel OS's place is `/usr/data/k1os`.
* Copy no large files to the printer during a print. A burst of writes to the eMMC stalls what runs there for seconds.

## Checking a change

This repository has no CI: nothing checks a pull request by itself. Run what covers your change and say what you ran.

**Script tests** sit beside the code (`*_test.py`, `*-test.py`, `*-test.sh`) and need neither a printer nor Yocto. The recipe runs them in `do_compile`, which shows each one's arguments; one that fails there stops the image. From the repository's root, for example:

```bash
export PYTHONDONTWRITEBYTECODE=1    # or they leave __pycache__ in files/
base=meta-creality-k1/recipes-core/k1os-base/files
sh $base/k1os-slot-test.sh $base/k1os-slot
python3 $base/k1os_slot_test.py $base/k1os_slot.py $base/k1os-slot
```

**Zig tests** need the Zig version of `recipes-devtools/zig/`. The camera's program is put together from three directories:

```bash
(cd meta-creality-k1/recipes-printer/k1os-helix/files && zig test helix_codec.zig -lc)
(cd meta-creality-k1/recipes-printer/k1os-metrics/files && zig test metrics.zig -lc)
dir=$(mktemp -d)
cp -R meta-creality-k1/recipes-printer/{k1os-camera,k1os-stream,k1os-helix}/files/. "$dir"
(cd "$dir" && zig test main.zig -lc && zig test camera.zig -lc && zig test h264-to-mp4.zig -lc)
```

**The build** needs Docker and an SSH key of a GitHub account, see [DEVELOPMENT.md](docs/DEVELOPMENT.md#building). The first one takes hours and more than 30 GB, so ask before you start it. Two cannot run at once on one machine. A recipe that did not change comes from the cache, and then its tests do not run: a green build is no proof that they did.

```bash
./build.sh k1os-base    # one recipe
./build.sh              # the image
# the log; the directory is TREE in build.sh
docker run --rm -v k1yocto-work:/work:ro busybox tail -n 100 /work/k1-yocto-6.0/build-last.log
```

## Rules for the code

**Print safety**

* `G28` goes to the middle of the bed and touches it with the nozzle. Never send it while a part may be on the bed. Its Z differs from the probe's by up to 0.18 mm; `ACCURATE_HOME_Z` sets the one a first layer needs.
* A macro that measures, saves or restarts Klipper (a tare, a calibration, `SAVE_CONFIG`) refuses to run unless the printer is idle.
* A wait with the heaters on has its limit inside the macro. A timeout in Moonraker does not count, because Moonraker may restart meanwhile.
* G-code that a Moonraker component sends waits until the running macro has ended. What a macro needs has to be in Klipper before it starts.

**Defaults and the user's files**

* New behaviour is off until real prints have shown that it works. What stops a print or turns heaters off by itself stays opt-in.
* The configuration in `/usr/data/k1os/printer_data/config` is made on the first start and is the user's from then on. A change to `k1os_kalico.cfg` or `moonraker.conf` reaches existing printers only through a step in `k1os-kalico-config` or `k1os-datadir-setup`. Such a step leaves alone what the user has changed, and a test shows that it does.
* Both slots share that configuration, so an older Datel OS has to start with it too. Include a new file by a wildcard, `[include /usr/share/k1os/<name>*.cfg]`: Klipper refuses a missing file by its plain name.
* There are five printers. Take sizes and positions from the printer's configuration, not from the K1.

**Load**

* The printer has two CPUs at 912 MHz and about 209 MiB of RAM, and a Klipper host that must not be late. Measure what a new service costs.
* Nothing slow runs in Moonraker's event loop: use `run_in_thread` or a process.
* No regular `fsync` to the eMMC during a print.
* No unit may hold up the boot or the mount of `/usr/data`. A check is wanted (`Wants=`), not required, and what waits for Klipper is `Type=simple`.

## Commits and pull requests

* Branch from `main` and name the branch by the type of change and what it does: `fix/screen-tearing`, with `feat/`, `docs/`, `refactor/`, `test/` and `chore/` for the others. One topic per pull request, as small as it goes.
* The subject says in plain words what changes (`kalico-config: keep the probe's z_offset in the SAVE_CONFIG block`), the body says why. No attribution or "generated with" line of any tool, in commits, pull requests, code or documents.
* The pull request says what was **tested**, on which printer and version, and what was **not tested**. Never write that something ran when it did not, and call a guess a guess.
* Fix the cause. A timer that restarts a leaking service, or a retry around a bug, is not a fix. Patch the component in its recipe, also when it is somebody else's.
* The document of the area changes in the same pull request. Everything is in English, in short sentences, with numbers in place of adjectives.
* A patch has an `Upstream-Status:` line, or the build stops. Code from elsewhere keeps its licence header and gets a row in [docs/LICENSES.md](docs/LICENSES.md). The image holds no prebuilt binaries except the Wi-Fi chip's firmware and its calibration data.
* This repository is public. Leave out bytecode, build outputs, addresses, keys, serial numbers and Wi-Fi settings.
* Only when you are asked to: merging, pushing to `main`, tags, the release workflow, `tools/publish-site.sh --push`.
