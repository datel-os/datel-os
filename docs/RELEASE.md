# Datel OS releases

Development happens here, in [`datel-os/datel-os`](https://github.com/datel-os/datel-os): branches, pull requests, `main` and the tags. A release is a tag `vX.Y.Z` on `main`. It is built and published by the workflow *Release firmware* of the private repository `datel-os/datel-yocto`, which holds that workflow and nothing else of the current code: started with the name of the tag, it checks the tag out from here, builds the image, checks the files, starts them once on the printer and creates the GitHub Release here, with notes generated from the commits since the previous release. All steps are done by `tools/release.sh`, so the same can be run by hand.

**Why a second repository.** The build runs on a self-hosted runner that can log in to the printer. A runner that belongs to a public repository can be given code by anybody's pull request, so this one belongs to a private repository and only builds tags that are on `main` here.

**Token.** The workflow creates the Release with the secret `DATEL_OS_TOKEN` of `datel-os/datel-yocto`: a fine-grained personal access token (GitHub, Settings, Developer settings, Fine-grained tokens) with *Repository access* limited to `datel-os` and the permission *Contents: Read and write*. Set it with `gh secret set DATEL_OS_TOKEN -R datel-os/datel-yocto`. Without it the `publish` job stops before touching anything.

## What a release contains

| File | Contents | Where it goes |
|---|---|---|
| `datel-os-vX.Y.Z-xImage` | Linux 7.3 kernel as an `xImage` (a U-Boot image of a kernel that unpacks itself) | mmcblk0p5 / p6 |
| `datel-os-vX.Y.Z-rootfs.squashfs` | the system with zklippy (Kalico's Klipper host ported to Zig) and its own MCU firmware | mmcblk0p7 / p8 |
| `datel-os-vX.Y.Z.ota.img` | the same packed as a package for the Creality updater (7z, AES); the version inside is `9.X.Y.Z` | the inactive slot |
| `datel-os-vX.Y.Z-zklippy-src.tar.gz` | zklippy's source at the commit the recipe names (`SRCREV` in `zklippy_git.bb`), under `zklippy-<12 digits>/` | nowhere: the source the GPL asks for |
| `datel-os-vX.Y.Z-datel-ui-src.tar.gz` | the touch screen's source at the commit the recipe names (`SRCREV_ui` in `datel-ui_git.bb`), under `datel-ui-<12 digits>/` | nowhere: the source the GPL asks for |
| `SHA256SUMS` | checksums of all files | |

**zklippy.**
* zklippy comes from [datel-os/datel-zklippy](https://github.com/datel-os/datel-zklippy). It is GPL-3.0, so every release carries its source.
* `collect` makes the archive with `git archive` from bitbake's own clone in the volume, so it holds the bytes the image was built from.
* `check` requires the archive, with `COPYING`, `build.zig` and `src/main.zig` under the commit's prefix.
* The runner reads the repository with a read-only deploy key in `~zales/.ssh/k1-zklippy-deploy` on zlsnas: GitHub deploy key 170211863, "zlsnas release runner (read-only)". `build.sh` hands that key into the build container (see DEVELOPMENT.md and the datel-ui paragraph below).
* Should the key ever be lost, make a new one on the NAS with `ssh-keygen -t ed25519 -N "" -f ~/.ssh/k1-zklippy-deploy`, then add its public half with `gh repo deploy-key add ~/.ssh/k1-zklippy-deploy.pub -R datel-os/datel-zklippy`.

**datel-ui** (the touch screen, GPL-3.0) comes from [datel-os/datel-ui](https://github.com/datel-os/datel-ui) in the same way: `collect` archives the commit the recipe names from bitbake's clone, `check` requires `COPYING`, `build.zig` and `src/main.zig` in it. GitHub takes a deploy key for one repository only, so the runner needs a second key for it, and `build.sh` has to hand both into the container. Its key is `~zales/.ssh/k1-datel-ui-deploy` on zlsnas: GitHub deploy key 171445690, "zlsnas release runner (read-only)" (deploy keys had to be allowed in the organisation's settings for it, 29 November 2026). `build.sh` hands each key in as `/run/k1-deploy/<repository>`, and each recipe's `GIT_SSH_COMMAND` uses only its own (`IdentitiesOnly`): with both keys in one agent GitHub would log in with the first and refuse the other repository. Checked on zlsnas on 29 November 2026: a forced fetch of zklippy and a first fetch and build of datel-ui.

**What a release never contains:** the bootloader (neither the SPL nor U-Boot, nor the open one from branch `feat/uboot`, which is not verified on the printer), the RTOS `zero.bin` for the third core, and anything for partition `mmcblk0p9`. `tools/release.sh check` refuses every file outside the list above and additionally opens each `.ota.img` to verify that it contains only the kernel and system chunks and that `ota_update.in` installs only `kernel` and `rootfs`. The stock bootloader therefore stays in place and the way back to stock in the other slot keeps working.

The tag version has to match `DISTRO_VERSION` in `meta-creality-k1/conf/distro/k1os.conf`: it produces the OTA package version `9.X.Y.Z` (the nine so that it is higher than stock 1.3.x) and the name `CR4CU220812S11_ota_img_V9.X.Y.Z.img`. When they do not match, the workflow stops in its first step, before the build.

## The test on the printer

A release is published only after its files have started once on a real printer. The job `test` of the workflow runs `tools/release-test.sh` on the runner, which sits in the printer's network, between `build` and `publish`:

1. It finds the printer (`PRINTER=root@<ip>`, or a search of `NET`'s /24 for Moonraker's port 7125) and waits, up to 6 hours, until it is there, not printing, with no heater target and a cool nozzle. A print is never disturbed.
2. It writes the kernel and the system into the slot the printer is **not** running from, with `tools/flash-slot2.sh`, read back and compared.
3. It points the marker at that slot and restarts. The release starts as a trial: `boot-keep` still names the old slot.
4. It runs `tools/release-test-checks.py` on the release: the version in `os-release`, the trial state, systemd without a failed unit, an untainted kernel, Klipper ready with all three MCUs and no invalid bytes, G-code that only reports, a clean `klippy.log`, the host's locked memory, two different camera pictures, Mainsail.
5. It restarts again, which returns the printer to the system it ran before, and checks that this one is kept and Klipper is ready on it.

The report is the job's log and the artifact `release-test-vX.Y.Z`. Exit status: 0 passed, 1 a check failed, 2 the test could not start, 3 the write failed, 4 the printer did not come back to its own system.

**What it needs.**
* The printer runs a Datel OS that was kept (`k1os-slot keep`). Only a kept system comes back by itself, so the test refuses anything else.
* The other slot is the test's: every release overwrites it (`OVERWRITE_OTHER_SLOT=1`, which the workflow sets). After a passed test it holds the release, and taking the release into use is `k1os-slot release`, a restart and `k1os-slot keep` there.
* The runner's own SSH key for the printer, `~zales/.ssh/k1-printer-test` on zlsnas, with its public half in `/usr/data/k1os/ssh/authorized_keys` on the printer.

**What it does not cover.**
* A kernel that stops before its first service never points the marker back, and the stock bootloader counts no boots. The printer then stays down until the marker is swapped over USB ([tools/usbboot/README.md](../tools/usbboot/README.md)); the test ends with status 4 and says so.
* The restart is a warm one, so the MCUs keep the firmware of the system that ran before.
* Nothing moves and nothing heats: a print is not part of the test.

A manual run of the workflow can skip the test (*Run workflow*, `printer_test: skip`), for the day the printer is away. By hand, with the files in `release/`:

```bash
TAG=v0.3.0 OVERWRITE_OTHER_SLOT=1 tools/release-test.sh
```

`tools/release-test.sh find` only looks for the printer and prints what it runs.

## Where it is built and why

The build runs on a **self-hosted runner on the NAS `zlsnas`** (Raspberry Pi 5, Debian 13, Docker, NVMe), the same way as on the Mac: `./build.sh` in Docker with the volume `k1yocto-work`, which holds the `sstate-cache` and `downloads`. The volume was created as a copy of the Mac's; both machines build in a linux/arm64 container (`BUILD_SYS = aarch64-linux`), so the sstate is portable between them and a release from a tag takes minutes. The exact tagged tree is built, not a working copy. Publishing is done by an ordinary GitHub runner (`ubuntu-latest`), which only checks and uploads.

The NAS is always on, the Mac is not; that is why the runner lives there. GitHub's own runner is not enough for the build: a clean Yocto build takes several hours on 4 cores (the job limit is 6 hours), needs more than 30 GB of space (the runner has 14 GB) and the `sstate-cache` does not fit the 10 GB Actions cache. Larger runners cost money.

Without a running runner nothing breaks: the job waits in the queue (up to 24 hours) until the runner comes up, then runs.

### The runner on zlsnas

It is installed in `~zales/actions-runner` as the systemd service `actions.runner.zales-k1-yocto.zlsnas`, name `zlsnas`, label **`k1-yocto`** (the workflow asks for it with `runs-on: [self-hosted, k1-yocto]`). It runs as user `zales` in the `docker` group.

```bash
ssh zlsnas.local 'cd actions-runner && sudo ./svc.sh status'
```

`./build.sh` takes the number of bitbake threads and `make -j` from the host's core count (4 on the Pi; `JOBS=` overrides it) and starts the container with `--cpu-shares 512`, so under contention it yields to the other containers on the NAS (Home Assistant and friends). A cache hit takes minutes; compiling the kernel or gcc after a tune change takes several times longer on the Pi than on the Mac, but it completes.

A new runner elsewhere (or again on the NAS): GitHub → `datel-os/datel-yocto` (never the public repository) → *Settings* → *Actions* → *Runners* → *New self-hosted runner*, give the label `k1-yocto` during `./config.sh`, then `sudo ./svc.sh install <user> && sudo ./svc.sh start`. The runner stores the `PATH` from configuration time in `.path`; `docker` has to be in it. Before the first build copy `sstate-cache` and `downloads` from an existing volume, otherwise it builds from scratch (hours):

```bash
docker run --rm -v k1yocto-work:/work:ro busybox tar cf - -C /work/k1-yocto-6.0/build sstate-cache downloads | ssh <host> 'docker run --rm -i -v k1yocto-work:/work busybox sh -c "mkdir -p /work/k1-yocto-6.0/build && tar xf - -C /work/k1-yocto-6.0/build && chown -R 30000:30000 /work/k1-yocto-6.0"'
```

The runner and a manual `./build.sh` on the same machine use one volume; bitbake locks it, so two builds do not start at once. The Mac keeps its own volume for development; changes in the `sstate-cache` are not synchronised between machines, each fills its own.

## How to cut a release

1. Bump `DISTRO_VERSION` in `meta-creality-k1/conf/distro/k1os.conf` (and `DISTRO_CODENAME` if you like), commit to `main`.
2. Tag `main` and push the tag:

```bash
git tag -a v0.3.0 -m "Datel OS 0.3.0"
```

```bash
git push origin v0.3.0
```

3. Start the release. Nothing starts by itself when a tag is pushed:

```bash
gh workflow run release.yml -R datel-os/datel-yocto -f tag=v0.3.0
```

4. Watch it in *Actions* of `datel-os/datel-yocto`. The job `build` builds the image, `test` starts it on the printer, and `publish` checks the files and creates the Release `Datel OS v0.3.0` here. A tag with a hyphen (`v0.3.0-rc1`) becomes a *pre-release*; the version before the hyphen still has to match `DISTRO_VERSION`.

A release can be repeated in the same way with the name of an existing tag; the files in the Release are overwritten and the notes regenerated. With `-f publish=skip` the workflow does everything except creating the Release.

### By hand without the runner

The same thing the workflow does, on the Mac or on the NAS (needs `7zz`, on the Mac `brew install sevenzip`):

```bash
TAG=v0.3.0 tools/release.sh build
```

```bash
TAG=v0.3.0 tools/release.sh check
```

```bash
TAG=v0.3.0 tools/release.sh notes > /tmp/notes.md && gh release create v0.3.0 release/* --verify-tag --title "Datel OS v0.3.0" --notes-file /tmp/notes.md
```

`build` builds the image, copies the files from the Docker volume into `release/` (the directory is in `.gitignore`) and writes `SHA256SUMS`. `collect` only does the copying from whatever is in the deploy directory right now; useful when the build is already done.

## Installing on the printer

Datel OS is written into the slot the printer is not running from: from stock (slot 1) into slot 2 (`mmcblk0p6` + `mmcblk0p8`), from a running Datel OS into the other slot according to `SLOT=`. The full procedure with backup, trial boot and recovery is in [INSTALL.md](INSTALL.md); this section is the short form with files from the Release.

**Prerequisite:** root over SSH on the printer with the key `~/.ssh/k1_printer_ecdsa`. On stock the key is copied once with `ssh-copy-id -i ~/.ssh/k1_printer_ecdsa.pub root@<ip>` (Creality gives the stock root password in its rooting guide; Datel OS keeps the same root password); Datel OS then takes the key over from `/usr/data/k1os/ssh/authorized_keys`. The printer must not be printing.

1. Download the release files and verify the checksums:

```bash
gh release download v0.3.0 -R datel-os/datel-os -D dl/ && (cd dl && shasum -a 256 -c SHA256SUMS)
```

2. Write, verify and switch the marker. From stock into slot 2 (`PRINTER=root@<ip>`; `IDLE=1` because stock without Moonraker cannot tell the script that nothing prints):

```bash
IDLE=1 KERNEL=dl/datel-os-v0.3.0-xImage ROOTFS=dl/datel-os-v0.3.0-rootfs.squashfs PRINTER=root@192.168.1.102 tools/flash-slot2.sh --write
```

```bash
KERNEL=dl/datel-os-v0.3.0-xImage ROOTFS=dl/datel-os-v0.3.0-rootfs.squashfs PRINTER=root@192.168.1.102 tools/flash-slot2.sh --switch
```

   From a running Datel OS into the other slot add `SLOT=1` or `SLOT=2` (the one the printer is not running from; the script checks this and refuses to write into the running one). Without `--write` the script only checks and writes nothing.

3. Restart (from stock power off and on, from Datel OS a `reboot` is enough). The new system comes up in trial mode: the first thing after start points the marker in p1 at the other slot, so a hang or a power cycle brings the previous system back. Once you are happy, run `k1os-slot keep` on the printer; `k1os-slot status` shows where it runs from and where the next boot goes. A `keep` from before belongs to the slot it was said in (`boot-keep` holds that slot's name), so every new system starts as a trial.

4. On the first start after a warm restart from stock into Datel OS the main MCU stays in shutdown and Klipper reports a configuration error; one `FIRMWARE_RESTART` sorts it out. Between two Datel OS slots this does not happen.

Datel OS loads its own firmware into all three MCUs on the first cold start (about 10 s); on the way back stock reflashes the MCU firmware itself. Details on probe calibration and input shaping are in [KALICO.md](KALICO.md).

**Datel OS in both slots.** Once you overwrite the second slot too, stock disappears from the printer and A/B serves Datel OS alone. Back up the stock partitions p1–p5 and p7 first (`ssh root@<ip> dd if=/dev/mmcblk0pN bs=1M > mmcblk0pN.bin`, about 330 MB, compare the MD5 with `md5sum /dev/mmcblk0pN` on the printer); the way back to stock is writing those files back from a running Datel OS. Datel OS drives the display itself since 1.0.0, for the panel of `lcm_id=3` only (see the README's limitations).

**The `.ota.img` package** is the format installed by the stock Creality updater and by the future own updater (phase 5). The updater expects a file named like the directory inside it, so rename it to `CR4CU220812S11_ota_img_V9.X.Y.Z.img` before use (the exact name is in the release notes). The stock updater's script installed such a package on the reference printer on 23 November 2026 ([INSTALL.md](INSTALL.md#the-otaimg-package)); the touchscreen's way of starting it has not been tried, and `tools/flash-slot2.sh` remains the path the releases are tested by.
