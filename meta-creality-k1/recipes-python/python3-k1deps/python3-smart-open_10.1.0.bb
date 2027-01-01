SUMMARY = "Utils for streaming large files; required by streaming-form-data"
HOMEPAGE = "https://github.com/piskvorky/smart_open"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://LICENSE;md5=c92d414d58f836a4ac403385238bc445"

PYPI_PACKAGE = "smart_open"
SRC_URI[sha256sum] = "b84499f4e4ebb644509311309e945a005eefaef576fcd57fb6cf29b2a438a1fa"

inherit pypi python_setuptools_build_meta

DEPENDS += "python3-setuptools-scm-native"

RDEPENDS:${PN} += "python3-wrapt python3-core python3-io"
