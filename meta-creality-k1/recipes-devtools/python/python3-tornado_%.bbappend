FILESEXTRAPATHS:prepend := "${THISDIR}/files:"
# Drop unsupported address families before Happy Eyeballs tries a secondary IPv6
# address on IPv6-disabled kernels (EAFNOSUPPORT in TCPClient.connect).
SRC_URI += "file://0002-tornado-tcpclient-skip-unsupported-address-families.patch"
