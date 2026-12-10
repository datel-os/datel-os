SUMMARY = "Klipper (Kalico) firmware for the three Creality K1 MCUs"
DESCRIPTION = "pellcorp's Kalico tree with Creality's GD32 port, from a fork that puts the \
scheduler back to upstream (a late timer shuts the MCU down instead of being moved), \
drops the port's debug counters and links with GCC 13. Built for the K1 main \
board (gd32f303xe, mcu0), nozzle board (gd32f303xb, noz0) and bed leveling board \
(gd32e230x8, bed0, with the load cell probe). The images carry Creality's bootloader \
header, so the stock serial bootloader accepts them."
HOMEPAGE = "https://github.com/datel-os/k1-kalico-firmware"
LICENSE = "GPL-3.0-only"
LIC_FILES_CHKSUM = "file://COPYING;md5=1ebbd3e34237af26da5dc08a4e440464"

# The fork's feat/mcu-921600: feat/nov2026 (pellcorp/k1-kalico-firmware, branch
# nov2026, plus the same fixes as its main) with the main MCU at 921600 baud and
# BOARD_FW_VERSION in the data dictionary (versions 224, 228, 223).
SRC_URI = "git://github.com/datel-os/k1-kalico-firmware.git;protocol=https;branch=feat/mcu-921600"
SRCREV = "72b044b313d097ab78ddc4f4ec43ed1313f2e70a"
PV = "nov2026+git${SRCPV}"
S = "${WORKDIR}/git"

DEPENDS = "gcc-arm-none-eabi-native python3-native"
# Firmware images for the MCUs, not host binaries.
inherit allarch
INHIBIT_DEFAULT_DEPS = "1"

K1_MCU_TARGETS = "mcu noz bed"

# The link fix for Arm's GNU toolchain 13.2 (the unwinder's exception index
# symbols) used to be patched into the Makefile here; the fork carries it.
do_configure() {
    grep -q "defsym=__exidx_start" ${S}/src/gd32/Makefile || bbfatal "the gd32 Makefile lacks the GCC 13 link fix: wrong source tree?"
}

do_compile() {
    export PATH="${STAGING_BINDIR_NATIVE}:${PATH}"
    rm -rf ${B}/fw && mkdir -p ${B}/fw
    for t in ${K1_MCU_TARGETS}; do
        cp ${S}/.config.$t ${S}/.config
        oe_runmake -C ${S} clean
        oe_runmake -C ${S} olddefconfig
        oe_runmake -C ${S} CROSS_PREFIX=arm-none-eabi-
        bin=$(ls ${S}/out/*000.bin)
        cp $bin ${B}/fw/
        echo "$t -> $(basename $bin)"
    done
}

# The host has to talk to the main MCU at the rate its firmware was built for.
# printer.cfg's [mcu] (from the stock file) says 230400; k1os-kalico-config
# includes this file after it. fallback_baud (zklippy) reaches the firmware of
# an older release, which runs until the next power-on flashes this one.
do_install() {
    install -d ${D}${datadir}/klipper/fw/K1
    install -m 0644 ${B}/fw/*.bin ${D}${datadir}/klipper/fw/K1/
    baud=$(sed -n 's/^CONFIG_SERIAL_BAUD=//p' ${S}/.config.mcu)
    [ -n "$baud" ] || bbfatal "no CONFIG_SERIAL_BAUD in .config.mcu"
    install -d ${D}${datadir}/k1os
    if [ "$baud" != 230400 ]; then
        printf '# Datel OS: the rate of the main MCU firmware in this release\n[mcu]\nbaud: %s\nfallback_baud: 230400\n' "$baud" \
            > ${D}${datadir}/k1os/mcu_baud.cfg
    fi
}

FILES:${PN} = "${datadir}/klipper/fw ${datadir}/k1os"
RDEPENDS:${PN} = "k1os-mcu-update"
