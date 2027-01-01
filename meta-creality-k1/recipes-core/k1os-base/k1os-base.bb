SUMMARY = "Datel OS base system files"
DESCRIPTION = "Mounts the shared /usr/data partition and prepares the Datel OS namespace on it. \
Datel OS never mounts mmcblk0p9, the stock firmware's overlay partition."
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = "file://after-volatile-lib.conf file://usr-data.mount file://k1os-datadir.service file://k1os-datadir-setup \
           file://k1os-fsck-data file://k1os-fsck-data.service \
           file://k1os-wifi.service file://80-wlan.network file://80-wired.network.d/10-k1os.conf \
           file://k1os-wpa_supplicant.conf file://k1os-wifi-modprobe.conf \
           file://serial-autologin.conf file://k1os-wifi-mac \
           file://k1os-slot file://k1os-slot-test.sh file://k1os-trial-boot.service file://k1os-slot-confirm.service \
           file://k1os-bootlog.service file://k1os-bootlog.timer file://10-watchdog.conf file://k1os-logstream.service \
           file://k1os-health file://k1os-health.service file://k1os-health.timer file://10-k1os-journald.conf \
           file://k1os-zram-swap file://k1os-zram-swap.service file://60-k1os-memory.conf file://k1os-memory-tmpfiles.conf \
           file://k1os-serial-tmpfiles.conf \
           file://k1os-seed-webcam file://k1os-seed-webcam.service \
           file://fw_env.config"
SRC_URI += "file://k1os-first-tare file://k1os-first-tare.service file://k1os-first-tare-test.py"
SRC_URI += "file://k1os-mcu-recovery file://k1os-mcu-recovery.service file://k1os-mcu-recovery-test.py"
SRC_URI += "file://k1os-htop.sh"
SRC_URI += "file://k1os_slot.py file://k1os_slot.cfg file://k1os-slot-moonraker.conf file://k1os_slot_test.py"
SRC_URI += "file://k1os-update file://k1os-update-test.py file://k1os_update.py file://k1os-update-moonraker.conf file://k1os_update_test.py"
S = "${UNPACKDIR}"

inherit systemd allarch

SYSTEMD_SERVICE:${PN} = "usr-data.mount k1os-datadir.service k1os-wifi.service \
                         k1os-trial-boot.service k1os-slot-confirm.service k1os-bootlog.timer k1os-seed-webcam.service k1os-first-tare.service k1os-mcu-recovery.service k1os-logstream.service k1os-health.timer k1os-zram-swap.service"

# k1os-slot decides which system the next power-up starts: its test runs
# against files in place of the eMMC, on the build host.
do_compile() {
    sh ${UNPACKDIR}/k1os-slot-test.sh ${UNPACKDIR}/k1os-slot
    # the load cells' tare after the installation
    python3 ${UNPACKDIR}/k1os-first-tare-test.py ${UNPACKDIR}/k1os-first-tare
    # warm-reboot main MCU shutdown recovery
    python3 ${UNPACKDIR}/k1os-mcu-recovery-test.py ${UNPACKDIR}/k1os-mcu-recovery
    # the Moonraker component that runs it for SLOT_STATUS and SLOT_KEEP
    python3 ${UNPACKDIR}/k1os_slot_test.py ${UNPACKDIR}/k1os_slot.py ${UNPACKDIR}/k1os-slot
    # the update from the touch screen: the slot writer, and the Moonraker
    # component that downloads a release and runs it
    python3 ${UNPACKDIR}/k1os-update-test.py ${UNPACKDIR}/k1os-update ${UNPACKDIR}/k1os-slot
    python3 ${UNPACKDIR}/k1os_update_test.py ${UNPACKDIR}/k1os_update.py ${UNPACKDIR}/k1os-update ${UNPACKDIR}/k1os-slot
}

do_install() {
    install -d ${D}${systemd_system_unitdir} ${D}/usr/data ${D}${libexecdir}/k1os ${D}${sysconfdir}/k1os
    install -m 0644 ${UNPACKDIR}/usr-data.mount ${UNPACKDIR}/k1os-datadir.service ${UNPACKDIR}/k1os-fsck-data.service ${D}${systemd_system_unitdir}/
    install -m 0755 ${UNPACKDIR}/k1os-fsck-data ${D}${libexecdir}/k1os/fsck-data
    install -m 0755 ${UNPACKDIR}/k1os-datadir-setup ${D}${libexecdir}/k1os/datadir-setup
    install -m 0755 ${UNPACKDIR}/k1os-wifi-mac ${D}${libexecdir}/k1os/wifi-mac
    install -m 0755 ${UNPACKDIR}/k1os-slot ${D}${libexecdir}/k1os/slot
    install -d ${D}${sbindir}
    ln -sf ${libexecdir}/k1os/slot ${D}${sbindir}/k1os-slot
    install -m 0644 ${UNPACKDIR}/k1os-trial-boot.service ${UNPACKDIR}/k1os-slot-confirm.service ${D}${systemd_system_unitdir}/
    install -m 0644 ${UNPACKDIR}/k1os-bootlog.service ${UNPACKDIR}/k1os-bootlog.timer ${D}${systemd_system_unitdir}/
    install -m 0755 ${UNPACKDIR}/k1os-seed-webcam ${D}${libexecdir}/k1os/seed-webcam
    install -m 0644 ${UNPACKDIR}/k1os-seed-webcam.service ${D}${systemd_system_unitdir}/
    install -m 0755 ${UNPACKDIR}/k1os-first-tare ${D}${libexecdir}/k1os/first-tare
    install -m 0644 ${UNPACKDIR}/k1os-first-tare.service ${UNPACKDIR}/k1os-mcu-recovery.service ${D}${systemd_system_unitdir}/
    install -m 0755 ${UNPACKDIR}/k1os-mcu-recovery ${D}${libexecdir}/k1os/mcu-recovery
    install -m 0644 ${UNPACKDIR}/k1os-wifi.service ${D}${systemd_system_unitdir}/
    install -m 0644 ${UNPACKDIR}/k1os-wpa_supplicant.conf ${D}${sysconfdir}/k1os/wpa_supplicant.conf
    install -D -m 0644 ${UNPACKDIR}/k1os-wifi-modprobe.conf ${D}${sysconfdir}/modprobe.d/k1os-wifi.conf
    install -d ${D}${sysconfdir}/systemd/system.conf.d
    install -m 0644 ${UNPACKDIR}/10-watchdog.conf ${D}${sysconfdir}/systemd/system.conf.d/
    install -m 0644 ${UNPACKDIR}/k1os-logstream.service ${D}${systemd_system_unitdir}/
    install -m 0755 ${UNPACKDIR}/k1os-health ${D}${libexecdir}/k1os/health
    install -m 0644 ${UNPACKDIR}/k1os-health.service ${UNPACKDIR}/k1os-health.timer ${D}${systemd_system_unitdir}/
    install -m 0755 ${UNPACKDIR}/k1os-zram-swap ${D}${libexecdir}/k1os/zram-swap
    install -m 0644 ${UNPACKDIR}/k1os-zram-swap.service ${D}${systemd_system_unitdir}/
    install -D -m 0644 ${UNPACKDIR}/60-k1os-memory.conf ${D}${sysconfdir}/sysctl.d/60-k1os-memory.conf
    install -D -m 0644 ${UNPACKDIR}/k1os-memory-tmpfiles.conf ${D}${sysconfdir}/tmpfiles.d/k1os-memory.conf
    install -D -m 0644 ${UNPACKDIR}/k1os-serial-tmpfiles.conf ${D}${sysconfdir}/tmpfiles.d/k1os-serial.conf
    install -d ${D}${sysconfdir}/systemd/journald.conf.d
    install -m 0644 ${UNPACKDIR}/10-k1os-journald.conf ${D}${sysconfdir}/systemd/journald.conf.d/
    install -m 0644 ${UNPACKDIR}/fw_env.config ${D}${sysconfdir}/fw_env.config
    install -d ${D}${sysconfdir}/systemd/network/80-wired.network.d
    install -m 0644 ${UNPACKDIR}/80-wlan.network ${D}${sysconfdir}/systemd/network/
    install -m 0644 ${UNPACKDIR}/80-wired.network.d/10-k1os.conf ${D}${sysconfdir}/systemd/network/80-wired.network.d/
    install -d ${D}${sysconfdir}/systemd/system/serial-getty@ttyS2.service.d
    install -m 0644 ${UNPACKDIR}/serial-autologin.conf ${D}${sysconfdir}/systemd/system/serial-getty@ttyS2.service.d/autologin.conf
    for u in systemd-backlight@.service systemd-rfkill.service systemd-networkd-persistent-storage.service; do
        install -d ${D}${sysconfdir}/systemd/system/$u.d
        install -m 0644 ${UNPACKDIR}/after-volatile-lib.conf ${D}${sysconfdir}/systemd/system/$u.d/10-after-volatile-lib.conf
    done
    install -D -m 0644 ${UNPACKDIR}/k1os-htop.sh ${D}${sysconfdir}/profile.d/k1os-htop.sh
    # SLOT_STATUS and SLOT_KEEP from Mainsail: a Moonraker component (its section
    # is appended to an existing moonraker.conf once by k1os-datadir-setup) and
    # the macros that k1os_kalico.cfg includes
    install -D -m 0644 ${UNPACKDIR}/k1os_slot.py ${D}${datadir}/moonraker/moonraker/components/k1os_slot.py
    install -D -m 0644 ${UNPACKDIR}/k1os-slot-moonraker.conf ${D}${sysconfdir}/k1os/moonraker.d/k1os-slot.conf
    install -D -m 0644 ${UNPACKDIR}/k1os_slot.cfg ${D}${datadir}/k1os/slot.cfg
    # the update from the touch screen (k1os_update component, k1os-update)
    install -m 0755 ${UNPACKDIR}/k1os-update ${D}${libexecdir}/k1os/update
    ln -sf ${libexecdir}/k1os/update ${D}${sbindir}/k1os-update
    install -D -m 0644 ${UNPACKDIR}/k1os_update.py ${D}${datadir}/moonraker/moonraker/components/k1os_update.py
    install -D -m 0644 ${UNPACKDIR}/k1os-update-moonraker.conf ${D}${sysconfdir}/k1os/moonraker.d/k1os-update.conf
}

FILES:${PN} += "${systemd_system_unitdir} /usr/data ${datadir}/moonraker ${datadir}/k1os"
# libubootenv-bin: fw_printenv and fw_setenv for the open bootloader's boot counter
RDEPENDS:${PN} += "python3-core util-linux-mountpoint wpa-supplicant openssh-keygen iproute2 libubootenv-bin e2fsprogs-e2fsck"
