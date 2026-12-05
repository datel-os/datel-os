# XBurst2: default the compiler to the o32 FP64 ABI and 2008 NaN, matching the
# -mfp64 -mnan=2008 in TUNE_CCARGS (see conf/machine/include/tune-mips32r2el-fp64.inc).
EXTRA_OECONF:append:mipsel = " --with-arch=mips32r2 --with-fp-32=64 --with-nan=2008"

# One heavy compile at a time, see K1OS_HEAVY_COMPILE_LOCK in conf/distro/k1os.conf.
do_compile[lockfiles] += "${K1OS_HEAVY_COMPILE_LOCK}"
