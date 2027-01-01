SUMMARY = "zklippy: Kalico's Klipper host as one Zig binary"
DESCRIPTION = "A port of Kalico's host (klippy and its C helpers) to Zig, module by \
module, with the same G-code, the same messages to the MCUs and the same Moonraker \
API. One binary in place of Python and klippy: less CPU and memory per printed move \
on the K1. It is the image's Klipper host; Klipper's example configs and docs, the \
conversion of the stock configuration and the MCU firmware come from kalico-common."
HOMEPAGE = "https://github.com/datel-os/k1-zklippy"
LICENSE = "GPL-3.0-only"
LIC_FILES_CHKSUM = "file://COPYING;md5=1ebbd3e34237af26da5dc08a4e440464"

# A private repository: the build fetches it over SSH with the agent of whoever
# runs build.sh (it forwards the agent into the build container), with
# GitHub's host keys pinned in files/github_known_hosts.
SRC_URI = "git://git@github.com/datel-os/k1-zklippy.git;protocol=ssh;branch=main \
           file://klipper.service \
           file://phase_correction.cfg \
           file://fan_tachometer.cfg"
SRCREV = "7dec459dedfc7daa54e01c027ede766dd4a0f16f"
PV = "0.1+git${SRCPV}"
S = "${WORKDIR}/git"

GIT_SSH_COMMAND = "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes \
    -o UserKnownHostsFile=${CREALITY_K1_LAYERDIR}/recipes-printer/zklippy/files/github_known_hosts \
    ${@'-o IdentitiesOnly=yes -i /run/k1-deploy/k1-zklippy' if os.path.exists('/run/k1-deploy/k1-zklippy') else ''}"

inherit systemd

SYSTEMD_SERVICE:${PN} = "klipper.service"

DEPENDS = "zig-native"

do_configure[noexec] = "1"

# Zig builds for the K1's ABI (mipsel, MIPS32r2, 64-bit FPU, NaN 2008, no fused
# madd4) against glibc 2.39, the image's, from its own glibc stubs: build.zig's
# -Dk1 target. ReleaseFast is what the printer tests ran; Debug is too slow to
# print with.
do_compile() {
    export ZIG_GLOBAL_CACHE_DIR=${WORKDIR}/zig-global-cache
    export ZIG_LOCAL_CACHE_DIR=${WORKDIR}/zig-local-cache
    cd ${S}
    zig build -Dk1=true -Doptimize=ReleaseFast \
        -Dversion=zklippy-g${@d.getVar('SRCREV')[:8]} --prefix ${B}/out
}

# The binary goes next to Klipper's configs and docs: zklippy reports the
# directory it runs from as klipper_path, and Moonraker serves config/ and
# docs/ from there and refuses uploads into it (read-only here anyway).
do_install() {
    install -d ${D}${datadir}/klipper ${D}${bindir} ${D}${systemd_system_unitdir}
    install -m 0755 ${B}/out/bin/zklippy ${D}${datadir}/klipper/zklippy
    ln -s ../share/klipper/zklippy ${D}${bindir}/zklippy
    install -m 0644 ${WORKDIR}/klipper.service ${D}${systemd_system_unitdir}/klipper.service
    # [phase_correction], included by k1os_kalico.cfg through a wildcard: a
    # Klipper host without the module (an older release in the other slot)
    # does not see it
    install -d ${D}${datadir}/k1os
    install -m 0644 ${WORKDIR}/phase_correction.cfg ${D}${datadir}/k1os/phase_correction.cfg
    # the fans' tachometers, included by printer.cfg in the same way
    install -m 0644 ${WORKDIR}/fan_tachometer.cfg ${D}${datadir}/k1os/fan_tachometer.cfg
}

FILES:${PN} += "${datadir}/klipper/zklippy ${systemd_system_unitdir} ${datadir}/k1os/phase_correction.cfg ${datadir}/k1os/fan_tachometer.cfg"
# Zig links by itself and takes no LDFLAGS: the binary has the classic symbol
# hash table, not GNU_HASH, which glibc reads as well. Zig has no prefix map
# for its debug information, so zklippy-dbg (not in the image) names the build
# directory.
INSANE_SKIP:${PN} += "ldflags"
INSANE_SKIP:${PN}-dbg += "buildpaths"

RDEPENDS:${PN} += "kalico-common"
# Kalico's Python host has its own klipper.service
RCONFLICTS:${PN} = "kalico"
