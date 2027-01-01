SUMMARY = "Datel OS safety supervisor (Moonraker component, CLI, macros) and fan status"
DESCRIPTION = "Out-of-box safety supervisor for Datel OS: watches chamber and MCU \
temperature, heater overshoot/stuck conditions, sensor health, Klipper \
availability and MCU serial statistics through Moonraker, logs to the journal \
and /usr/data/k1os/log/safety.log, warns with the buzzer and console, and on a \
sustained critical condition runs TURN_OFF_HEATERS once per episode by default. \
Also provides FAN_STATUS/FAN_HEALTH showing commanded fan outputs, with no fake \
RPM (tachometer feedback is unavailable in zklippy). Tests run on the build host."
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = "file://k1os_safety.py \
           file://k1os-safety \
           file://k1os_safety.cfg \
           file://k1os-safety-moonraker.conf \
           file://k1os_safety_test.py"
S = "${WORKDIR}"

inherit allarch

do_compile() {
    python3 ${WORKDIR}/k1os_safety_test.py ${WORKDIR}/k1os_safety.py \
        ${WORKDIR}/k1os-safety ${WORKDIR}/k1os_safety.cfg \
        ${WORKDIR}/k1os-safety-moonraker.conf
}

do_install() {
    install -D -m 0755 ${WORKDIR}/k1os-safety ${D}${bindir}/k1os-safety
    install -D -m 0644 ${WORKDIR}/k1os_safety.py ${D}${datadir}/moonraker/moonraker/components/k1os_safety.py
    install -D -m 0644 ${WORKDIR}/k1os-safety-moonraker.conf ${D}${sysconfdir}/k1os/moonraker.d/k1os-safety.conf
    install -D -m 0644 ${WORKDIR}/k1os_safety.cfg ${D}${datadir}/k1os/safety.cfg
    install -D -m 0644 ${THISDIR}/README.md ${D}${datadir}/doc/k1os-safety/README.md
    install -D -m 0644 ${THISDIR}/../../../docs/FAN-FEEDBACK.md ${D}${datadir}/doc/k1os-safety/FAN-FEEDBACK.md
}

FILES:${PN} += "${bindir}/k1os-safety ${datadir}/k1os ${datadir}/moonraker ${datadir}/doc ${sysconfdir}/k1os"
RDEPENDS:${PN} += "python3-core"
