# Point /etc/resolv.conf at systemd-resolved's stub resolver. The default
# upstream resolv.conf lists the Ethernet and Wi-Fi DHCP servers separately
# (duplicate entries) and triggers "Too many DNS servers configured"; the
# stub merges and caches them. This recipe variable is how systemd's
# update-alternatives link is told to use stub-resolv.
RESOLV_CONF = "stub-resolv"
