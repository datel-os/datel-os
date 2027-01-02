# Point /etc/resolv.conf at systemd-resolved's stub resolver. The default
# upstream resolv.conf lists the Ethernet and Wi-Fi DHCP servers separately
# (duplicate entries) and triggers "Too many DNS servers configured"; the
# stub merges and caches them. This recipe variable is how systemd's
# update-alternatives link is told to use stub-resolv.
RESOLV_CONF = "stub-resolv"

# systemd 259 opens a netfilter socket for every unit. The kernel has no
# netfilter, so each try runs modprobe and PID 1 waits for it: daemon-reload
# took 16 to 18 s where systemd 255 took 2, close to the 20 s after which the
# watchdog restarts the printer, and once over them.
FILESEXTRAPATHS:prepend := "${THISDIR}/files:"
SRC_URI += "file://0001-core-Open-netfilter-socket-only-when-needed.patch"
