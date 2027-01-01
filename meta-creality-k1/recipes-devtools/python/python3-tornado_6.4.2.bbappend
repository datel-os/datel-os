# For this version only: a later Tornado has httputil._ABNF itself.
FILESEXTRAPATHS:prepend := "${THISDIR}/files:"
SRC_URI += "file://0001-web-check-a-reason-phrase-without-httputil._ABNF.patch"
# Drop unsupported address families before Happy Eyeballs tries a secondary IPv6
# address on IPv6-disabled kernels (EAFNOSUPPORT in TCPClient.connect).
SRC_URI += "file://0002-tornado-tcpclient-skip-unsupported-address-families.patch"
