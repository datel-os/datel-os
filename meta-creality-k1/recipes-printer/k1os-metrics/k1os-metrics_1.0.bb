SUMMARY = "Prometheus metrics of the printer and its system on port 9101"
DESCRIPTION = "k1os-metrics answers GET /metrics in Prometheus' text format. Each \
scrape asks zklippy's API socket for the status of its MCUs (serial statistics), \
toolhead (planning lead, stalls), heaters, sensors, fans, TMC drivers and print, \
and reads /proc (CPU, memory, pressure, network, Wi-Fi signal, eMMC, processes) \
and the free space of the file systems. Nothing runs between scrapes, and the \
HTTP server is a process of its own, so a slow scraper cannot hold zklippy up. \
It is off until turned on from the touch screen, Mainsail (METRICS_ON) or \
k1os-metrics-switch; Moonraker's k1os_metrics component does the switching."
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = "file://metrics.zig file://k1os-metrics.service file://k1os-metrics-switch \
           file://k1os_metrics.py file://k1os_metrics_test.py file://k1os_metrics.cfg \
           file://k1os-metrics-moonraker.conf"
S = "${UNPACKDIR}"

DEPENDS = "zig-native"

inherit systemd

do_configure[noexec] = "1"

# Static against Zig's own musl, as k1os-helix. The parsers' tests run first,
# on the build host.
do_compile() {
    export ZIG_GLOBAL_CACHE_DIR=${WORKDIR}/zig-global-cache
    export ZIG_LOCAL_CACHE_DIR=${WORKDIR}/zig-local-cache
    cd ${S}
    zig test metrics.zig -target ${BUILD_ARCH}-linux-musl -lc
    zig build-exe metrics.zig -target mipsel-linux-musleabihf -mcpu=mips32r2+fp64+nan2008 \
        -lc -O ReleaseSafe -fstrip -femit-bin=${B}/k1os-metrics
    # the switch, and the Moonraker component that runs it for the screen and Mainsail
    python3 ${UNPACKDIR}/k1os_metrics_test.py ${UNPACKDIR}/k1os_metrics.py ${UNPACKDIR}/k1os-metrics-switch
}

do_install() {
    install -d ${D}${bindir} ${D}${systemd_system_unitdir}
    install -m 0755 ${B}/k1os-metrics ${D}${bindir}/
    install -m 0644 ${UNPACKDIR}/k1os-metrics.service ${D}${systemd_system_unitdir}/
    # the switch (on, off, status) and its Moonraker component, whose section
    # k1os-datadir-setup appends to moonraker.conf once; the macros are
    # included from k1os_kalico.cfg
    install -D -m 0755 ${UNPACKDIR}/k1os-metrics-switch ${D}${libexecdir}/k1os/metrics-switch
    install -D -m 0644 ${UNPACKDIR}/k1os_metrics.py ${D}${datadir}/moonraker/moonraker/components/k1os_metrics.py
    install -D -m 0644 ${UNPACKDIR}/k1os-metrics-moonraker.conf ${D}${sysconfdir}/k1os/moonraker.d/k1os-metrics.conf
    install -D -m 0644 ${UNPACKDIR}/k1os_metrics.cfg ${D}${datadir}/k1os/metrics.cfg
}

FILES:${PN} += "${libexecdir}/k1os ${datadir}/moonraker ${datadir}/k1os"

SYSTEMD_SERVICE:${PN} = "k1os-metrics.service"
# static, and stripped by Zig
INSANE_SKIP:${PN} += "already-stripped"
