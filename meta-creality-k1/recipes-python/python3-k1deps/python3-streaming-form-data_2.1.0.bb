SUMMARY = "Streaming parser for multipart/form-data (used by Moonraker uploads)"
HOMEPAGE = "https://github.com/siddhantgoel/streaming-form-data"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://LICENSE.txt;md5=0cf3746abe7520a6d19dbbeb18832eb0"

# The newest version Moonraker allows.
PYPI_PACKAGE = "streaming_form_data"
SRC_URI[sha256sum] = "2c5c81fc9c451ea133083bc6da959f87e9b91fba3effe99411f1f90461ea7c5b"

inherit pypi python_setuptools_build_meta

# The sdist ships the Cython-generated _parser.c; no Cython needed.
RDEPENDS:${PN} += "python3-core python3-smart-open python3-aiofiles"
