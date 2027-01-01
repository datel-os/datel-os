#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) Aidan MacDonald
# Copyright (C) Amaury Pouly
# Copyright (C) 2026 Datel OS contributors
#
# Datel OS mask-ROM recovery helper (Python port of ballaswag/ingenic-usbboot
# commit c65eaa337cc9fb64fd8a2ea22bcf3f9395c9945c, GPL-2.0-or-later).
#
# It speaks the same Ingenic X2000 USB vendor protocol as usbboot.c: the
# mask-ROM device (a108:eaef) is opened, a small U-Boot is loaded into RAM and
# the MMC helper in it reads or writes eMMC partitions. Only --swap-ota,
# --force-swap-ota and (read-only) --read-ota/--dump-partition touch the eMMC,
# and --swap-ota changes only the first 512 bytes of mmcblk0p1 (the OTA slot
# marker). --uboot with no other option writes nothing to the eMMC.
#
# Why a Python port: the original is a Linux/macOS C program requiring
# libusb-1.0 and pkg-config. This runs on Windows too with `pip install
# libusb1`. It requires the two Ingenic loader files (spl.bin, uboot.bin) from
# the ingenic-usbboot repository in --uboot-dir (default: this directory).
#
# Protocol reference: usbboot.c in ballaswag/ingenic-usbboot at the commit
# above. This file keeps the same request numbers, parameter layout and
# byte-for-byte marker writes as the C tool.

import argparse
import os
import struct
import sys
import time

VR_GET_CPU_INFO = 0x00
VR_SET_DATA_ADDRESS = 0x01
VR_SET_DATA_LENGTH = 0x02
VR_FLUSH_CACHES = 0x03
VR_PROGRAM_START1 = 0x04
VR_PROGRAM_START2 = 0x05
VR_GET_ACK = 0x10
VR_INIT = 0x11
VR_WRITE = 0x12
VR_READ = 0x13
VR_UPDATE_CFG = 0x14

MAGIC_DEBUG = (ord("D") << 24) | (ord("B") << 16) | (ord("G") << 8) | 0
MAGIC_MMC = (ord("M") << 24) | (ord("M") << 16) | (ord("C") << 8) | 0
MAGIC_POLICY = (ord("P") << 24) | (ord("O") << 16) | (ord("L") << 8) | ord("I")

X2000_VID = 0xA108
X2000_PID = 0xEAEF
X2000_S1_LOAD = 0xB2401000
X2000_S1_EXEC = 0xB2401800
X2000_S2_LOAD = 0x80100000
X2000_S2_EXEC = 0x80100000

OTA_OFFSET = 0x100000
OTA_LEN = 512
OTA_SLOT1 = b"ota:kernel\n\n"
OTA_SLOT2 = b"ota:kernel2\n\n"


def build_enable_mmc_payload():
    """Parameter blocks sent after VR_UPDATE_CFG, in usbboot.c's order.

    debug_param (5 u32), then mmc_param (3 u32 + 59 u32), then policy_param
    (9 i32 + 32 u32) with use_mmc0 = 1, each preceded by ParameterInfo
    {magic, size} in the host's little-endian byte order.
    """
    debug = struct.pack("<5I", 1, 0, 0, 0, 0)
    mmc = struct.pack("<3I59I", 0, 0, 0, *([0] * 59))
    # use_nand_mgr, use_nand_mtd, use_mmc0, use_mmc1, use_mmc2,
    # use_sfc_nor, use_sfc_nand, use_spi_nand, use_spi_nor, offsets[32]
    policy = struct.pack("<9I32I", 0, 0, 1, 0, 0, 0, 0, 0, 0, *([0] * 32))
    data = struct.pack("<2I", MAGIC_DEBUG, len(debug)) + debug
    data += struct.pack("<2I", MAGIC_MMC, len(mmc)) + mmc
    data += struct.pack("<2I", MAGIC_POLICY, len(policy)) + policy
    update_cmd = struct.pack("<10I", len(data), *([0] * 9))
    return update_cmd, data


def build_read_cmd(offset, length):
    # struct read_cmd { u64 partition; u32 ops, offset, length; u32 unused[5]; }
    return struct.pack("<QIII5I", 0, 0x020000, offset, length, 0, 0, 0, 0, 0)


def build_write_cmd(offset, length):
    # struct write_cmd { u64 partition; u32 ops, offset, length, crc; u32 unused[4]; }
    return struct.pack("<QIIII4I", 0, 0x020000, offset, length, 0, 0, 0, 0, 0)


def swap_ota_content(current, force=False):
    """Return (new 512-byte block or None, human-readable message)."""
    if current.startswith(b"ota:kernel2"):
        return OTA_SLOT1.ljust(OTA_LEN, b"\0"), \
            "Current OTA points at kernel2; switching to kernel (slot 1)"
    if current.startswith(b"ota:kernel\n"):
        return OTA_SLOT2.ljust(OTA_LEN, b"\0"), \
            "Current OTA points at kernel (slot 1); switching to kernel2 (slot 2)"
    if force:
        return OTA_SLOT1.ljust(OTA_LEN, b"\0"), \
            "Unknown OTA value; forcing ota:kernel (slot 1)"
    return None, "Unknown OTA value; use --force-swap-ota to write ota:kernel anyway"


def selftest():
    """Check byte layouts against usbboot.c and our backed-up p1 marker."""
    update_cmd, data = build_enable_mmc_payload()
    assert len(update_cmd) == 40 and len(data) == 456, (len(update_cmd), len(data))
    assert struct.unpack("<I", update_cmd[:4])[0] == len(data)
    # ParameterInfo headers: magic (u32), size (u32), little-endian.
    assert data[:8] == struct.pack("<II", 0x44424700, 20), data[:8].hex()
    dbg_end = 8 + 20
    assert data[dbg_end:dbg_end + 8] == struct.pack("<II", 0x4D4D4300, 248)
    mmc_end = dbg_end + 8 + 248
    assert data[mmc_end:mmc_end + 8] == struct.pack("<II", 0x504F4C49, 164)
    # policy_param starts after its 8-byte header; use_mmc0 is the 3rd i32.
    pol = data[mmc_end + 8:]
    assert len(pol) == 164 and struct.unpack("<i", pol[8:12])[0] == 1
    assert len(build_read_cmd(0x100000, 512)) == 40
    assert len(build_write_cmd(0x100000, 512)) == 40
    assert build_read_cmd(0x100000, 512)[8:12] == struct.pack("<I", 0x020000)
    assert build_read_cmd(0x100000, 512)[12:20] == struct.pack("<II", 0x100000, 512)
    assert build_write_cmd(0x100000, 512)[24:28] == struct.pack("<I", 0)

    # Stock p1 is "ota:kernel2\n" followed by zeroes; usbboot.c normalises a
    # swapped marker to text + two newlines + zeroes, exactly as we do.
    stock_p1 = b"ota:kernel2\n".ljust(OTA_LEN, b"\0")
    new, _ = swap_ota_content(stock_p1)
    assert new == OTA_SLOT1.ljust(OTA_LEN, b"\0")
    back, _ = swap_ota_content(new)
    assert back == OTA_SLOT2.ljust(OTA_LEN, b"\0")
    # A slot 1 marker made by Datel OS ("ota:kernel\n\n") also swaps to slot 2.
    new2, _ = swap_ota_content(OTA_SLOT1.ljust(OTA_LEN, b"\0"))
    assert new2 == OTA_SLOT2.ljust(OTA_LEN, b"\0")
    unknown, _ = swap_ota_content(b"garbage".ljust(OTA_LEN, b"\0"))
    assert unknown is None
    forced, _ = swap_ota_content(b"garbage", force=True)
    assert forced[:len(OTA_SLOT1)] == OTA_SLOT1
    print("selftest OK: protocol layouts and marker swap logic match usbboot.c")


class UsbBoot:
    def __init__(self, vid=X2000_VID, pid=X2000_PID, verbose=False):
        import usb1
        self.usb1 = usb1
        self.vid = vid
        self.pid = pid
        self.verbose = verbose
        self.ctx = usb1.USBContext()
        self.dev = None

    def release_device(self):
        if self.dev is not None:
            try:
                self.dev.releaseInterface(0)
            except Exception:
                pass
            try:
                self.dev.close()
            except Exception:
                pass
            self.dev = None

    def close(self):
        self.release_device()
        if self.ctx is not None:
            self.ctx.close()
            self.ctx = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def vprint(self, *a):
        if self.verbose:
            print(*a, flush=True)

    def open(self):
        if self.dev is None:
            self.vprint(f"Opening USB device {self.vid:04x}:{self.pid:04x}")
            dev = self.ctx.openByVendorIDAndProductID(self.vid, self.pid)
            if dev is None:
                raise SystemExit(
                    "STOP: Ingenic USB BOOT device a108:eaef not found. Hold BOOT, "
                    "press RESET, release RESET then BOOT; check the cable (data, not "
                    "charge-only) and that the printer is powered on."
                )
            self.dev = dev
            try:
                dev.claimInterface(0)
            except Exception:
                # Do not leave a half-open device that later calls take as ready.
                self.release_device()
                raise

    def ctrl_out(self, request, param=0, data=b"", timeout=1000):
        self.open()
        self.vprint(f"Issue OUT 0x{request:02x} 0x{param:08x}")
        sent = self.dev.controlWrite(0x40, request, param >> 16, param & 0xFFFF,
                                     data, timeout=timeout)
        if sent != len(data):
            raise SystemExit(f"STOP: request 0x{request:02x} sent {sent} of {len(data)} bytes")
        return sent

    def ctrl_in(self, request, length, timeout=1000):
        self.open()
        self.vprint(f"Issue IN 0x{request:02x} {length} bytes")
        return self.dev.controlRead(0xC0, request, 0, 0, length, timeout=timeout)

    def cpu_info(self):
        info = self.ctrl_in(VR_GET_CPU_INFO, 8)
        print("CPU info:", info.rstrip(b"\0").decode("ascii", "replace"))

    def bulk_out(self, data, timeout=10000):
        self.open()
        n = self.dev.bulkWrite(0x01, data, timeout=timeout)
        if n != len(data):
            raise SystemExit(f"STOP: bulk OUT sent {n} of {len(data)} bytes")

    def bulk_in(self, length, timeout=10000):
        self.open()
        out = bytearray()
        while len(out) < length:
            chunk = self.dev.bulkRead(0x81, length - len(out), timeout=timeout)
            if not chunk:
                raise SystemExit("STOP: short bulk IN read")
            out += chunk
        return bytes(out)

    def get_ack(self):
        ack = self.ctrl_in(VR_GET_ACK, 4)
        if len(ack) != 4:
            raise SystemExit(f"STOP: ACK was {len(ack)} bytes, expected 4")

    def download(self, data):
        self.ctrl_out(VR_SET_DATA_LENGTH, len(data))
        self.bulk_out(data)

    def run_stage1(self, path):
        self.ctrl_out(VR_SET_DATA_ADDRESS, X2000_S1_LOAD)
        with open(path, "rb") as f:
            self.download(f.read())
        self.ctrl_out(VR_PROGRAM_START1, X2000_S1_EXEC)

    def run_stage2(self, path):
        self.ctrl_out(VR_SET_DATA_ADDRESS, X2000_S2_LOAD)
        with open(path, "rb") as f:
            self.download(f.read())
        self.ctrl_out(VR_FLUSH_CACHES, 0)
        self.ctrl_out(VR_PROGRAM_START2, X2000_S2_EXEC)

    def start_uboot(self, uboot_dir):
        spl = os.path.join(uboot_dir, "spl.bin")
        uboot = os.path.join(uboot_dir, "uboot.bin")
        for p in (spl, uboot):
            if not os.path.isfile(p):
                raise SystemExit(
                    f"STOP: {p} not found; clone https://github.com/ballaswag/"
                    "ingenic-usbboot at c65eaa3 and pass --uboot-dir"
                )
        self.run_stage1(spl)
        time.sleep(1)
        self.run_stage2(uboot)

    def _device_present(self):
        """True while a device with our VID/PID is still enumerated."""
        try:
            for dev in self.ctx.getDeviceList(skip_on_error=True):
                try:
                    if dev.getVendorID() == self.vid and dev.getProductID() == self.pid:
                        return True
                finally:
                    try:
                        dev.close()
                    except Exception:
                        pass
        except Exception:
            # If the list cannot be read, fall back to the settle delay.
            return False
        return False

    def reopen_after_uboot(self, timeout=15.0, poll=0.5, settle=2.0):
        """Close the mask-ROM handle and wait for U-Boot's USB device.

        The mask ROM device stays listed for a moment after VR_PROGRAM_START2
        and can still be opened; opening it would end the wait on the device
        that is about to disappear. Wait until it has gone (or at most
        ``settle`` seconds), then poll for the re-enumerated device, catching
        USB errors while the bus changes.
        """
        self.release_device()
        gone_deadline = time.monotonic() + max(0.0, settle)
        while time.monotonic() < gone_deadline and self._device_present():
            time.sleep(min(poll, 0.1))
        deadline = time.monotonic() + timeout
        usb_error = getattr(self.usb1, "USBError", Exception)
        caught = (SystemExit, OSError, usb_error)
        last_error = None
        while True:
            try:
                self.open()
                return
            except caught as exc:
                last_error = exc
                self.release_device()
                if time.monotonic() >= deadline:
                    raise last_error
                time.sleep(poll)

    def ensure_mmc(self):
        self.open()
        update_cmd, data = build_enable_mmc_payload()
        self.ctrl_out(VR_UPDATE_CFG, 0, update_cmd)
        self.bulk_out(data)
        self.get_ack()
        self.ctrl_out(VR_INIT, 0)
        self.get_ack()

    def mmc_read(self, offset, length):
        self.open()
        self.ctrl_out(VR_READ, 0, build_read_cmd(offset, length))
        return self.bulk_in(length)

    def mmc_write(self, offset, data):
        self.open()
        self.ctrl_out(VR_WRITE, 0, build_write_cmd(offset, len(data)))
        self.bulk_out(data)

    def read_ota(self):
        self.ensure_mmc()
        ota = self.mmc_read(OTA_OFFSET, OTA_LEN)
        marker = ota.split(b"\0", 1)[0].decode("ascii", "replace").strip()
        print(f"OTA marker: {marker!r}")
        return ota

    def swap_ota(self, force=False):
        self.ensure_mmc()
        current = self.mmc_read(OTA_OFFSET, OTA_LEN)
        new, msg = swap_ota_content(current, force=force)
        print(msg)
        if new is None:
            raise SystemExit(1)
        self.mmc_write(OTA_OFFSET, new)
        check = self.mmc_read(OTA_OFFSET, OTA_LEN)
        if check != new:
            raise SystemExit("STOP: read-back of p1 does not match what was written")
        print("Read-back OK:", new.split(b"\0", 1)[0].decode("ascii", "replace").strip())

    def dump_partition(self, offset, length, path, chunk=2 * 1024 * 1024):
        self.ensure_mmc()
        print(f"dumping partition at offset 0x{offset:x}, size 0x{length:x} -> {path}")
        with open(path, "wb") as f:
            cursor = offset
            end = offset + length
            while cursor < end:
                n = min(chunk, end - cursor)
                f.write(self.mmc_read(cursor, n))
                cursor += n
                print(f"{100.0 * (cursor - offset) / length:.2f}% completed", flush=True)
        print("done")


def main():
    ap = argparse.ArgumentParser(description="Ingenic X2000 mask-ROM USB recovery helper (K1/K1C)")
    ap.add_argument("--uboot", action="store_true", help="load and start U-Boot in RAM (writes nothing to eMMC)")
    ap.add_argument("--uboot-dir", default=os.path.dirname(os.path.abspath(__file__)),
                    help="directory holding spl.bin and uboot.bin from ingenic-usbboot")
    ap.add_argument("--cpuinfo", action="store_true")
    ap.add_argument("--swap-ota", action="store_true",
                    help="swap mmcblk0p1 marker between ota:kernel (slot 1) and ota:kernel2 (slot 2)")
    ap.add_argument("--force-swap-ota", action="store_true",
                    help="write ota:kernel (slot 1) even if the marker is not recognised")
    ap.add_argument("--read-ota", action="store_true", help="read and print the slot marker (read-only)")
    ap.add_argument("--dump-partition", nargs=3, metavar=("OFFSET", "SIZE", "FILE"),
                    help="read an eMMC range (read-only), e.g. 0x100000 0x100000 p1.bin")
    ap.add_argument("--selftest", action="store_true", help="run protocol/marker logic tests without hardware")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        selftest()
        return 0

    if not any([args.uboot, args.cpuinfo, args.swap_ota, args.force_swap_ota,
                args.read_ota, args.dump_partition]):
        ap.print_help()
        return 1

    try:
        with UsbBoot(verbose=args.verbose) as u:
            if args.cpuinfo:
                u.cpu_info()
            if args.uboot:
                u.start_uboot(args.uboot_dir)
                if any([args.read_ota, args.swap_ota, args.force_swap_ota,
                        args.dump_partition]):
                    u.reopen_after_uboot()
            if args.read_ota:
                u.read_ota()
            if args.swap_ota:
                u.swap_ota(force=False)
            if args.force_swap_ota:
                u.swap_ota(force=True)
            if args.dump_partition:
                off, size, path = args.dump_partition
                u.dump_partition(int(off, 0), int(size, 0), path)
    except Exception as exc:
        # usb1.USBError has a readable string; keep the message short.
        print(f"STOP: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
