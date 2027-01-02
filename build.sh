#!/bin/bash
# Build K1 OS in Docker. The build tree lives in the Docker volume "k1yocto-work"
# because Yocto needs a case-sensitive file system.
#
#   ./build.sh                 bitbake k1-image
#   ./build.sh virtual/kernel  any other bitbake target
#   JOBS=4 ./build.sh          bitbake threads and make jobs (default: host CPUs)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TARGET="${1:-k1-image}"
KAS_FILE="${KAS_FILE:-kas-creality-k1.yml}"

# bitbake threads and make jobs follow the host (the kas config only sets 8 as
# a default); --cpu-shares keeps the build behind other containers when they
# compete for the CPU, e.g. on the NAS that runs the release builds.
JOBS="${JOBS:-$(nproc 2>/dev/null || sysctl -n hw.ncpu)}"

# The build tree in the volume. Each Yocto series has its own: bitbake does not
# take over another series' output. tools/release.sh names the same one.
TREE=k1-yocto-6.0

docker volume create k1yocto-work >/dev/null

# bitbake fetches zklippy and datel-ui over SSH, which needs a GitHub key even
# for public repositories. On macOS Docker Desktop forwards the agent of whoever runs the build, at
# a fixed path. Elsewhere (the release runner on zlsnas) each repository has a
# read-only deploy key, handed in as a file and used for that repository alone
# (GitHub takes the first key that logs in, and a deploy key opens one
# repository): ZKLIPPY_DEPLOY_KEY (default ~/.ssh/k1-zklippy-deploy) and
# DATEL_UI_DEPLOY_KEY (default ~/.ssh/k1-datel-ui-deploy). In the container
# they are /run/k1-deploy/<repository>, which the recipes' GIT_SSH_COMMAND
# names when it is there.
AGENT=()
if [ "$(uname -s)" = Darwin ] && [ -n "${SSH_AUTH_SOCK:-}" ]; then
  AGENT=(-v /run/host-services/ssh-auth.sock:/run/host-services/ssh-auth.sock
         -e SSH_AUTH_SOCK=/run/host-services/ssh-auth.sock)
else
  for pair in "datel-zklippy:${ZKLIPPY_DEPLOY_KEY:-$HOME/.ssh/k1-zklippy-deploy}" \
              "datel-ui:${DATEL_UI_DEPLOY_KEY:-$HOME/.ssh/k1-datel-ui-deploy}"; do
    [ -r "${pair#*:}" ] && AGENT+=(-v "${pair#*:}:/run/deploy-src/${pair%%:*}:ro")
  done
fi

docker run --rm -u root --cpu-shares 512 -v k1yocto-work:/work -v "$HERE":/src:ro \
  ${AGENT[@]+"${AGENT[@]}"} \
  -e TREE="$TREE" -e TARGET="$TARGET" -e KAS_FILE="$KAS_FILE" -e JOBS="$JOBS" \
  --entrypoint bash ghcr.io/siemens/kas/kas:4.7 -c '
    # A fresh copy of the layer: files deleted in the source must not linger in the volume.
    rm -rf /work/$TREE/meta-creality-k1
    mkdir -p /work/$TREE/meta-creality-k1
    cp -r /src/meta-creality-k1/. /work/$TREE/meta-creality-k1/
    cp /src/kas-creality-k1*.yml /work/$TREE/
    chown -R builder:builder /work/$TREE
    # The forwarded agent belongs to root in the container; builder joins its group.
    if [ -S "${SSH_AUTH_SOCK:-}" ]; then usermod -a -G "$(stat -c %G "$SSH_AUTH_SOCK")" builder; fi
    # Deploy keys handed in as files: copies builder owns, where the recipes look.
    if [ -d /run/deploy-src ]; then
      install -d -o builder -m 700 /run/k1-deploy
      for k in /run/deploy-src/*; do install -o builder -m 600 "$k" "/run/k1-deploy/${k##*/}"; done
    fi
    su builder -c "cd /work/$TREE && KAS_WORK_DIR=/work/$TREE ${SSH_AUTH_SOCK:+SSH_AUTH_SOCK=$SSH_AUTH_SOCK} \
        BB_ENV_PASSTHROUGH_ADDITIONS=\"BB_NUMBER_THREADS PARALLEL_MAKE\" BB_NUMBER_THREADS=$JOBS PARALLEL_MAKE=\"-j $JOBS\" \
        kas shell $KAS_FILE -c \"bitbake $TARGET\"" \
      > /work/$TREE/build-last.log 2>&1
    rc=$?
    grep -a -E "^(ERROR|WARNING)|Tasks Summary" /work/$TREE/build-last.log | tail -20
    echo "bitbake exit: $rc"
    ls -la /work/$TREE/build/tmp/deploy/images/creality-k1/ | grep -E "\.img$|squashfs-xz$|xImage$" || true
    exit $rc'
