# The image's own programs run in the emulator while it is put together, and
# Python's profile is made in it. On a build host with 16 KiB pages (Raspberry
# Pi 5) QEMU 10 could not load a shared library for them, and lost memory
# blocks that grew.
FILESEXTRAPATHS:prepend := "${THISDIR}/files:"
SRC_URI += "\
    file://0001-linux-user-mmap-replace-a-host-page-past-the-end-of-its-file.patch \
    file://0002-linux-user-mmap-keep-the-old-mapping-when-mremap-fails.patch \
"
