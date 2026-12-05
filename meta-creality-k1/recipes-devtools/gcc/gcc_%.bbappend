# One heavy compile at a time, see K1OS_HEAVY_COMPILE_LOCK in conf/distro/k1os.conf.
do_compile[lockfiles] += "${K1OS_HEAVY_COMPILE_LOCK}"
