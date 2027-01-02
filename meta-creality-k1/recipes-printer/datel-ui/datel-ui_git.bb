SUMMARY = "datel-ui: the touch screen of Datel OS"
DESCRIPTION = "The printer's touch screen in Zig on LVGL 9.6 (fbdev and evdev): \
home with the print in progress, file grid with thumbnails, control, guided \
filament loading, calibration, settings with Wi-Fi through wpa_supplicant. \
One thread over Moonraker's websocket, a typed printer model."
HOMEPAGE = "https://github.com/datel-os/datel-ui"
# datel-ui GPL-3.0, LVGL MIT, Montserrat and Source Han Sans OFL-1.1 (from the LVGL tarball),
# Material Symbols Apache-2.0 (assets/fonts)
LICENSE = "GPL-3.0-only & MIT & OFL-1.1 & Apache-2.0"
LIC_FILES_CHKSUM = "file://COPYING;md5=1ebbd3e34237af26da5dc08a4e440464 \
                    file://assets/fonts/LICENSE-source-han-sans;md5=28010d6596196c21d55c40589bac441f \
                    file://assets/fonts/LICENSE-material-symbols;md5=175792518e4ac015ab6696d16c4f607e \
                    file://${UNPACKDIR}/lvgl-9.6.1/LICENCE.txt;md5=4570b6241b4fced1d1d18eb691a0e083"

# datel-ui from its repository (SSH, as zklippy); LVGL as the release tarball
# that build.zig.zon pins (its unpacked tree has the package hash
# N-V-__8AAAJATwm_u9vWK-i1Z6iwOj8nKhQbtDs79ToWn6Si).
SRC_URI = "git://git@github.com/datel-os/datel-ui.git;protocol=ssh;branch=main;name=ui \
           https://github.com/lvgl/lvgl/archive/refs/tags/v9.6.1.tar.gz;name=lvgl;downloadfilename=lvgl-9.6.1.tar.gz \
           file://datel-ui.service \
           file://datel-ui-vt \
          "
# LVGL publishes no release file, only GitHub's archive of the tag, and that is
# what build.zig.zon names by its contents. The checksum here pins it.
ERROR_QA:remove = "src-uri-bad"
SRC_URI[lvgl.sha256sum] = "5ceff62b9d773b9c7b6e4f5ff062433c38283a5cc902ebff31dcc8ff19d9d7b8"
# main of datel-os/datel-ui: the fixes found on the K1 itself (structs by
# value through C, the thumbnail cache, the console), the README's
# screenshots, the G-code folder re-listed only for its own changes, the
# switch for the Prometheus metrics export and drawing into the page of the
# framebuffer that is not shown (no tearing; it needs the kernel's two pages,
# and with one page it draws as before), a scrolled list in half the time,
# networks set up for WPA3, the texts in 13 languages, the Z offset saved
# after a print, and the G-code in 3D: a preview of any file, and the print in
# progress on Home
SRCREV_ui = "8f09e1fd2f8f8884e9c9860c6e4214bcea1c552c"
SRCREV_FORMAT = "ui"
PV = "0.5+git"

GIT_SSH_COMMAND = "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes \
    -o UserKnownHostsFile=${CREALITY_K1_LAYERDIR}/recipes-printer/zklippy/files/github_known_hosts \
    ${@'-o IdentitiesOnly=yes -i /run/k1-deploy/datel-ui' if os.path.exists('/run/k1-deploy/datel-ui') else ''}"

inherit systemd

SYSTEMD_SERVICE:${PN} = "datel-ui.service"

DEPENDS = "zig-native"

do_configure[noexec] = "1"

# Zig builds without the network: `zig fetch` of the unpacked LVGL tree puts
# the package where `zig build` looks for it (the hash must match
# build.zig.zon). -Dk1: mipsel MIPS32r2, fp64, NaN 2008, static musl, LVGL's
# evdev driver, the K1's defaults (display rotation 3), stripped.
# The unit tests run first, on the build host (static, musl).
do_compile() {
    export ZIG_GLOBAL_CACHE_DIR=${WORKDIR}/zig-global-cache
    export ZIG_LOCAL_CACHE_DIR=${WORKDIR}/zig-local-cache
    cd ${S}
    zig fetch ${UNPACKDIR}/lvgl-9.6.1
    # against Zig's own musl: the build container's glibc is not where Zig
    # looks for it
    zig build test -Dtarget=native-linux-musl
    zig build -Dk1 -Doptimize=ReleaseSafe -Dversion=datel-ui-g${@d.getVar('SRCREV_ui')[:8]} --prefix ${B}/out
}

# The config (/usr/data/k1os/ui/config.json) is optional: the binary has the
# K1's defaults and writes the file when a setting is changed on the screen.
do_install() {
    install -d ${D}${bindir} ${D}${systemd_system_unitdir} ${D}${libexecdir}/datel-ui
    install -m 0755 ${B}/out/bin/datel-ui ${D}${bindir}/datel-ui
    install -m 0644 ${UNPACKDIR}/datel-ui.service ${D}${systemd_system_unitdir}/datel-ui.service
    install -m 0755 ${UNPACKDIR}/datel-ui-vt ${D}${libexecdir}/datel-ui/datel-ui-vt

    # tty1 is the screen, and the screen is the UI's: no login prompt
    # under it. The serial console (ttyS2) and SSH are not touched.
    install -d ${D}${sysconfdir}/systemd/system
    ln -sf /dev/null ${D}${sysconfdir}/systemd/system/getty@tty1.service
    # The image enables what systemd's preset files name, getty@ among them, and
    # systemctl ends with an error at a masked unit: take it off that list.
    install -d ${D}${systemd_unitdir}/system-preset
    echo "disable getty@.service" > ${D}${systemd_unitdir}/system-preset/20-datel-ui.preset
}

FILES:${PN} += "${systemd_system_unitdir} ${libexecdir}/datel-ui ${sysconfdir}/systemd/system/getty@tty1.service ${systemd_unitdir}/system-preset"
RDEPENDS:${PN} += "k1os-base python3-core"
# the screen package it takes the place of in the image
RCONFLICTS:${PN} = "guppyscreen"
RREPLACES:${PN} = "guppyscreen"
# static and stripped by Zig, which takes no LDFLAGS
INSANE_SKIP:${PN} += "already-stripped ldflags"
