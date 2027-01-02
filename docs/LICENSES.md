# Licensing

Our code, recipes, scripts, documentation and artwork are under the MIT license ([LICENSE](../LICENSE)). The image contains third-party software under its own licenses; every recipe in `meta-creality-k1` names its license and exact source.

| Component | License | Source |
|---|---|---|
| Linux 7.3 with the K1's support | GPL-2.0 | [datel-os/datel-linux](https://github.com/datel-os/datel-linux); what mainline lacks for the X2000 is written there from [NebulaOS-KE/NebulaOS-kernel](https://github.com/NebulaOS-KE/NebulaOS-kernel) (Ingenic's SDK kernel 6.6), and a file written from one of the SDK's names it at its top |
| Kalico (its example configs and docs, in the image) and the MCU firmware | GPL-3.0 | [pellcorp/kalico](https://github.com/pellcorp/kalico), [datel-os/datel-kalico-firmware](https://github.com/datel-os/datel-kalico-firmware) (a fork of pellcorp/k1-kalico-firmware) |
| zklippy, Kalico's host ported to Zig | GPL-3.0 | [datel-os/datel-zklippy](https://github.com/datel-os/datel-zklippy); the source of the version in the image is in every release's files as `datel-os-vX.Y.Z-zklippy-src.tar.gz` |
| The CFS's protocol and the order of its commands in zklippy | GPL-3.0 | after `AFC_CFS.py` of [AFCProject/AFC-Klipper-Add-On](https://github.com/AFCProject/AFC-Klipper-Add-On). The material codes of spool tags are Creality's, from the lists in [DnG-Crafts/K2-RFID](https://github.com/DnG-Crafts/K2-RFID) (no licence; only code and material are taken) |
| Moonraker, Mainsail, moonraker-timelapse | GPL-3.0 | upstream |
| Mbed TLS 3.6.2 (the DTLS handshake of WebRTC, inside `k1os-camera`) | Apache-2.0 | [Mbed-TLS/mbedtls](https://github.com/Mbed-TLS/mbedtls) |
| Zig 0.17.1 (build tool only) | MIT | [ziglang.org](https://ziglang.org/) |
| Spleen bitmap font | BSD-2-Clause | [fcambus/spleen](https://github.com/fcambus/spleen) |
| datel-ui, the touch screen (LVGL 9.6, Montserrat, Material Symbols inside) | GPL-3.0 (LVGL MIT, Montserrat OFL-1.1, Material Symbols Apache-2.0) | [datel-os/datel-ui](https://github.com/datel-os/datel-ui); the source of the version in the image is in every release's files as `datel-os-vX.Y.Z-datel-ui-src.tar.gz` |
| Wi-Fi firmware `brcmfmac43430-sdio.bin` | linux-firmware license (binary) | linux-firmware |
| AP6212A NVRAM | vendor calibration data, no stated license | Ingenic SDK / stock firmware |
| Four fixes (error answers of Tornado, long uploads, updates during a calibration, bouncing filament sensors) | MIT | after [peva3/K1C-Next-Gen](https://github.com/peva3/K1C-Next-Gen), a fork of Datel OS |
| The K1 SE's panel in the kernel's st7701 driver | GPL-2.0 | peva3, [K1C-Next-Gen](https://github.com/peva3/K1C-Next-Gen), taken into [datel-os/datel-linux](https://github.com/datel-os/datel-linux/pull/42) |
| The load cells' tare on the first start (`k1os-first-tare`) | MIT | after the same project |
| The Cura printer definition of the K1C in `profiles/cura/` (not in the image) | LGPL-3.0 | after UltiMaker's definition of the K1 Max (Itay Grudev) in [Ultimaker/Cura](https://github.com/Ultimaker/Cura) |
| Yocto openembedded-core, meta-yocto, meta-openembedded | MIT and per-package licenses | upstream |

Neither the image nor a release contains the stock bootloader (SPL, U-Boot), the RTOS `zero.bin` of the third core, or the contents of partition `mmcblk0p9`. Nothing is taken from the unlicensed pellcorp/creality repository.
