# For this version only: a later Tornado has httputil._ABNF itself.
FILESEXTRAPATHS:prepend := "${THISDIR}/files:"
SRC_URI += "file://0001-web-check-a-reason-phrase-without-httputil._ABNF.patch"
