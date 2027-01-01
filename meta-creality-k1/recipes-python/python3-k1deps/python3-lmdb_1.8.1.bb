SUMMARY = "Universal Python binding for the LMDB 'Lightning' Database"
# 1.8.1 is the last version with LMDB 0.9 only. From 3.0 on a second engine with
# another file format (data version 3) comes with it. Moonraker's database is on
# /usr/data and both slots open it, so a system with an older version must be
# able to read what this one wrote.
HOMEPAGE = "https://github.com/jnwatson/py-lmdb"
LICENSE = "OLDAP-2.8"
LIC_FILES_CHKSUM = "file://LICENSE;md5=153d07ef052c4a37a8fac23bc6031972"

SRC_URI[sha256sum] = "44ef24033929e9cc227a7e17287473c452b462d716f118db885c667c80f57429"
SRC_URI += "file://0001-setup-keep-the-build-directory-out-of-_config.py.patch"

inherit pypi setuptools3

# Build the CPython extension against the bundled liblmdb.
export LMDB_FORCE_CPYTHON = "1"

RDEPENDS:${PN} += "python3-core"
