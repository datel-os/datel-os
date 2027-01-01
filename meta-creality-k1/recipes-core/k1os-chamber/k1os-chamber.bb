SUMMARY = "Datel OS opt-in material-aware chamber/heat-soak profiles, macros and CLI"
DESCRIPTION = "Opt-in chamber and heat-soak profiles for the passively heated K1C \
enclosure: Moonraker component, Klipper macros, material profiles, and k1os-chamber CLI. \
Off by default (no fan target changes, no waiting, no macro action until enabled)."
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = "file://k1os-chamber \
           file://k1os_chamber_cli.py \
           file://k1os_chamber.py \
           file://k1os_chamber.cfg \
           file://k1os-chamber-profiles.json \
           file://k1os-chamber-moonraker.conf \
           file://k1os_chamber_test.py"
S = "${UNPACKDIR}"

inherit allarch

do_compile() {
    sh -n ${UNPACKDIR}/k1os-chamber
    python3 ${UNPACKDIR}/k1os_chamber_test.py ${UNPACKDIR}
}

do_install() {
    install -D -m 0755 ${UNPACKDIR}/k1os-chamber ${D}${bindir}/k1os-chamber
    install -D -m 0755 ${UNPACKDIR}/k1os_chamber_cli.py ${D}${libexecdir}/k1os/chamber-cli
    install -D -m 0644 ${UNPACKDIR}/k1os_chamber.py ${D}${datadir}/moonraker/moonraker/components/k1os_chamber.py
    install -D -m 0644 ${UNPACKDIR}/k1os-chamber-moonraker.conf ${D}${sysconfdir}/k1os/moonraker.d/k1os-chamber.conf
    install -D -m 0644 ${UNPACKDIR}/k1os_chamber.cfg ${D}${datadir}/k1os/chamber.cfg
    install -D -m 0644 ${UNPACKDIR}/k1os-chamber-profiles.json ${D}${datadir}/k1os/chamber-profiles.json
    install -D -m 0644 ${THISDIR}/README.md ${D}${datadir}/doc/k1os-chamber/README.md
}

FILES:${PN} += "${bindir}/k1os-chamber ${libexecdir}/k1os/chamber-cli ${datadir}/k1os ${datadir}/moonraker ${datadir}/doc ${sysconfdir}/k1os"
RDEPENDS:${PN} += "python3-core python3-json python3-netclient"
