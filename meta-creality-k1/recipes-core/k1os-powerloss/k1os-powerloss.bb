SUMMARY = "Datel OS power-loss recovery: checkpoint Moonraker component, resume CLI and Klipper macros"
DESCRIPTION = "Saves a small checkpoint of the running print to /usr/data/k1os/powerloss \
from Moonraker (k1os_powerloss), announces an interrupted print after a power-up \
(console, log, buzzer), and on POWERLOSS_RESUME / k1os-powerloss resume builds a \
resume G-code file from the original at the next complete layer and starts it with \
SDCARD_PRINT_FILE. Includes macros, a CLI and host tests."
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = "file://k1os-powerloss \
           file://k1os_powerloss.py \
           file://k1os_powerloss.cfg \
           file://k1os-powerloss-moonraker.conf \
           file://k1os_powerloss_test.py"
S = "${WORKDIR}"

inherit allarch

# Syntax check and host-side unit tests (no Moonraker needed) before install.
do_compile() {
    python3 -m py_compile ${WORKDIR}/k1os_powerloss.py ${WORKDIR}/k1os-powerloss
    python3 ${WORKDIR}/k1os_powerloss_test.py \
        ${WORKDIR}/k1os_powerloss.py ${WORKDIR}/k1os-powerloss ${WORKDIR}/k1os_powerloss.cfg
}

do_install() {
    install -D -m 0755 ${WORKDIR}/k1os-powerloss ${D}${bindir}/k1os-powerloss
    # Moonraker auto-discovers components in moonraker/components by section name.
    install -D -m 0644 ${WORKDIR}/k1os_powerloss.py ${D}${datadir}/moonraker/moonraker/components/k1os_powerloss.py
    # k1os-datadir-setup appends this fragment once to the user's moonraker.conf.
    install -D -m 0644 ${WORKDIR}/k1os-powerloss-moonraker.conf ${D}${sysconfdir}/k1os/moonraker.d/k1os-powerloss.conf
    # Macros, included from k1os_kalico.cfg through /usr/share/k1os/powerloss*.cfg.
    install -D -m 0644 ${WORKDIR}/k1os_powerloss.cfg ${D}${datadir}/k1os/powerloss.cfg
    install -D -m 0644 ${THISDIR}/README.md ${D}${datadir}/doc/k1os-powerloss/README.md
}

FILES:${PN} += "${bindir}/k1os-powerloss ${datadir}/k1os ${datadir}/moonraker ${datadir}/doc ${sysconfdir}/k1os"
RDEPENDS:${PN} += "python3-core"
