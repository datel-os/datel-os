SUMMARY = "Datel OS on-board buzzer CLI, Moonraker component, and Klipper macros"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = "file://k1os-beep \
           file://k1os_buzzer.py \
           file://k1os_buzzer.cfg \
           file://k1os-buzzer-moonraker.conf \
           file://k1os_buzzer_test.py"
S = "${UNPACKDIR}"

inherit allarch

do_compile() {
    python3 ${UNPACKDIR}/k1os_buzzer_test.py ${UNPACKDIR}/k1os-beep ${UNPACKDIR}/k1os_buzzer.py
}

do_install() {
    install -D -m 0755 ${UNPACKDIR}/k1os-beep ${D}${bindir}/k1os-beep
    install -D -m 0644 ${UNPACKDIR}/k1os_buzzer.py ${D}${datadir}/moonraker/moonraker/components/k1os_buzzer.py
    install -D -m 0644 ${UNPACKDIR}/k1os-buzzer-moonraker.conf ${D}${sysconfdir}/k1os/moonraker.d/k1os-buzzer.conf
    install -D -m 0644 ${UNPACKDIR}/k1os_buzzer.cfg ${D}${datadir}/k1os/buzzer.cfg
}

FILES:${PN} += "${bindir}/k1os-beep ${datadir}/k1os ${datadir}/moonraker ${sysconfdir}/k1os"
RDEPENDS:${PN} += "python3-core"
