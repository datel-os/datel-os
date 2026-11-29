# Test of k1os-update against the real k1os-slot and files in place of the
# eMMC:
#   python3 k1os-update-test.py <k1os-update> <k1os-slot>
# The recipe runs it on the build host (do_compile).
import os, subprocess, sys, tempfile

UPDATE, SLOT = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
T = tempfile.mkdtemp()
fails = 0


def check(what, got, want):
    global fails
    if got == want:
        print("ok   %s" % what)
    else:
        fails += 1
        print("FAIL %s: got %r, want %r" % (what, got, want))


tool = T + "/slot"
open(tool, "w").write("#!/bin/sh\nexec sh %s \"$@\"\n" % SLOT)
os.chmod(tool, 0o755)
env = dict(os.environ, K1OS_SLOT_MARKER=T + "/p1", K1OS_SLOT_KEEP=T + "/boot-keep",
           K1OS_SLOT_CMDLINE=T + "/cmdline", K1OS_SLOT_PART=T + "/p", K1OS_SLOT_RUN=T,
           K1OS_SLOT_FW_PRINTENV=T + "/none", K1OS_SLOT_FW_SETENV=T + "/none",
           K1OS_UPDATE_PART=T + "/p", K1OS_UPDATE_SLOT=tool, K1OS_UPDATE_DROP_CACHES=T + "/drop")


def run(*args):
    r = subprocess.run([sys.executable, UPDATE, *args], env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, universal_newlines=True)
    return r.returncode, r.stdout


def slot(*args):
    return subprocess.run(["sh", SLOT, *args], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, universal_newlines=True).stdout


def marker(text=None):
    if text is not None:
        open(T + "/p1", "wb").write((text + "\n\n").encode().ljust(512, b"\0"))
    return open(T + "/p1", "rb").read(512).split(b"\0")[0].decode().split("\n")[0]


def part(p, data):
    open(T + "/p%d" % p, "wb").write(data)


def boot(p):
    open(T + "/cmdline", "w").write("console=ttyS2 root=/dev/mmcblk0p%d rootwait ro\n" % p)


def image(name, size, seed):
    data = bytes((i * seed + 7) % 251 for i in range(size))
    open(T + "/" + name, "wb").write(data)
    return T + "/" + name, data


old = b"hsqs" + bytes(8188)
for p in (5, 6, 7, 8):
    part(p, old + b"\xee" * (64 * 1024 - len(old)))
kernel, kdata = image("xImage", 13 * 1024 + 17, 3)       # not whole blocks
rootfs, rdata = image("rootfs", 40 * 1024, 5)

# running slot 1, kept: slot 2 (p6, p8) is written
boot(7); marker("ota:kernel"); slot("keep")
rc, out = run("install", kernel, rootfs, "--watchdog", "30")
check("install from a kept slot 1", rc, 0)
p6, p8 = open(T + "/p6", "rb").read(), open(T + "/p8", "rb").read()
check("kernel in p6", p6[:len(kdata)], kdata)
check("rootfs in p8", p8[:len(rdata)], rdata)
check("partitions keep their size", (len(p6), len(p8)), (64 * 1024, 64 * 1024))
check("slot 1 untouched", (open(T + "/p5", "rb").read(16), open(T + "/p7", "rb").read(16)), (old[:16], old[:16]))
check("next boot is slot 2", marker(), "ota:kernel2")
check("boot-keep still names slot 1", open(T + "/boot-keep").read().strip(), "ota:kernel")
check("progress reaches 100", "progress 100" in out, True)
check("no bootloader: said, not failed", "no boot counter" in out, True)

# the new system's trial: a power cycle brings slot 1 back for good
boot(8); slot("trial"); slot("confirm")
check("trial of slot 2 points back at slot 1", marker(), "ota:kernel")
rc, out = run("install", kernel, rootfs)
check("refused on a system that is on trial", (rc, "keep it first" in out), (1, True))
check("refusal leaves slot 1", open(T + "/p5", "rb").read(16), old[:16])

# slot 2, once kept, writes slot 1
slot("keep")
rc, out = run("write", kernel, rootfs)
check("write from slot 2 into slot 1", (rc, open(T + "/p5", "rb").read(len(kdata))), (0, kdata))
check("write leaves the marker", marker(), "ota:kernel2")

# refusals that write nothing
before = open(T + "/p6", "rb").read()
boot(7); marker("ota:kernel"); slot("keep")
big, _ = image("big", 65 * 1024, 7)
rc, out = run("write", kernel, big)
check("an image larger than its partition", (rc, "does not fit" in out), (1, True))
zero, _ = image("zero", 16 * 1024, 0)
open(zero, "r+b").write(bytes(4096))
rc, out = run("write", zero, rootfs)
check("an image that starts with a zero block", (rc, "zero block" in out), (1, True))
check("refusals leave the slot", open(T + "/p6", "rb").read(), before)
rc, out = run("write", kernel)
check("usage", rc, 2)

# a write that breaks off leaves a slot that is never the next boot
os.chmod(T + "/p8", 0o444)
rc, out = run("install", kernel, rootfs)
os.chmod(T + "/p8", 0o644)
check("a failed write is reported", rc, 1)
check("... and leaves slot 2 empty", (open(T + "/p6", "rb").read(4096).strip(b"\0")), b"")
check("... so the marker stays", marker(), "ota:kernel")
check("... and switch refuses it", "holds no system" in slot("switch"), True)

print("k1os-update: all tests passed" if not fails else "k1os-update: %d FAILED" % fails)
sys.exit(1 if fails else 0)
