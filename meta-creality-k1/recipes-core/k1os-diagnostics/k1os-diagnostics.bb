SUMMARY = "Datel OS mechanical/vibration diagnostics: Moonraker component, k1os-diag CLI, resonance analyzer, and Klipper macros"
DESCRIPTION = "Read-only status and bed mesh diagnostics (replacing BED_MESH_CHECK), \
an offline stdlib-only analyzer for Klipper resonance CSV files with SVG graphs, and a \
consent-gated TEST_RESONANCES runner, for the K1C's zklippy host (no Python extras, no numpy)."
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = "file://k1os-diag \
           file://k1os_diag_core.py \
           file://k1os_diagnostics.py \
           file://diagnostics.cfg \
           file://k1os-diagnostics-moonraker.conf \
           file://diagnostics_axis_twist.cfg.example \
           file://k1os_diag_test.py \
           file://k1os_diag_fixture_resonances_x.csv \
           file://k1os_diag_fixture_resonances_y.csv \
           file://k1os_diag_fixture_resonances_y_mismatch.csv \
           file://k1os_diag_fixture_raw_x.csv \
           file://k1os_diag_fixture_malformed.csv \
           file://k1os_diag_fixture_status.json \
           file://k1os_diag_fixture_mesh.json"
S = "${WORKDIR}"

inherit allarch

# The analyzer/mesh/status parsers, the CLI (against a fake Moonraker on
# 127.0.0.1) and the Moonraker component (against fake klippy_apis) run on the
# build host; no printer or external network is needed.
do_compile() {
    python3 ${WORKDIR}/k1os_diag_test.py ${WORKDIR}
}

do_install() {
    install -D -m 0755 ${WORKDIR}/k1os-diag ${D}${bindir}/k1os-diag
    # k1os_diag_core.py is imported by the component (as a sibling module) and
    # by the CLI (from this same directory)
    install -D -m 0644 ${WORKDIR}/k1os_diag_core.py ${D}${datadir}/moonraker/moonraker/components/k1os_diag_core.py
    install -D -m 0644 ${WORKDIR}/k1os_diagnostics.py ${D}${datadir}/moonraker/moonraker/components/k1os_diagnostics.py
    # section [k1os_diagnostics], appended once to moonraker.conf by k1os-datadir-setup
    install -D -m 0644 ${WORKDIR}/k1os-diagnostics-moonraker.conf ${D}${sysconfdir}/k1os/moonraker.d/k1os-diagnostics.conf
    # DIAG_STATUS and DIAG_MESH macros; included from k1os_kalico.cfg
    install -D -m 0644 ${WORKDIR}/diagnostics.cfg ${D}${datadir}/k1os/diagnostics.cfg
    # Reference-only example (NOT loadable in current zklippy) and README
    install -D -m 0644 ${WORKDIR}/diagnostics_axis_twist.cfg.example ${D}${datadir}/doc/k1os-diagnostics/diagnostics_axis_twist.cfg.example
    install -D -m 0644 ${THISDIR}/README.md ${D}${datadir}/doc/k1os-diagnostics/README.md
}

FILES:${PN} += "${bindir}/k1os-diag ${datadir}/moonraker ${datadir}/k1os ${datadir}/doc ${sysconfdir}/k1os"
RDEPENDS:${PN} += "python3-core"
