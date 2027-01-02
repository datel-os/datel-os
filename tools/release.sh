#!/bin/bash
# One Datel OS release: build the image, collect the files the release ships,
# check them and write the release notes. The release workflow (docs/RELEASE.md)
# runs the same steps on a tag; locally it is the manual fallback.
#
#   tools/release.sh build      ./build.sh, then collect and sums
#   tools/release.sh collect    copy xImage, rootfs and the OTA package out of the Docker
#                               volume into release/ under their release names, with
#                               zklippy's source at the commit the recipe names
#   tools/release.sh sums       write release/SHA256SUMS
#   tools/release.sh check      names, sizes against the eMMC slots, SHA256SUMS, the OTA
#                               contents (kernel and rootfs only), version against the tag
#   tools/release.sh notes      release notes (Markdown) on stdout
#   tools/release.sh version    the version the tag names, after checking DISTRO_VERSION
#
# TAG          release tag vX.Y.Z[-suffix] (default: the tag on HEAD); X.Y.Z must equal
#              DISTRO_VERSION in meta-creality-k1/conf/distro/k1os.conf
# RELEASE_DIR  where the files go (default: release/)
#
# A release never contains a bootloader or an RTOS image: the stock SPL and
# U-Boot stay in place and the slot keeps its RTOS. "check" fails on any such file.
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
RELEASE_DIR="${RELEASE_DIR:-$HERE/release}"
VOLUME="${VOLUME:-k1yocto-work}"
DEPLOY=/work/k1-yocto-6.0/build/tmp/deploy/images/creality-k1
BOARD=CR4CU220812S11
REPO_URL=https://github.com/datel-os/datel-os
KERNEL_SLOT=$((8 * 1024 * 1024))      # mmcblk0p5 / p6
ROOTFS_SLOT=$((300 * 1024 * 1024))    # mmcblk0p7 / p8

die() { echo "release.sh: $*" >&2; exit 1; }
size() { wc -c < "$1" | tr -d ' '; }
sha256() { if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }
sevenzip() {
    if command -v 7zz >/dev/null; then 7zz "$@"
    elif command -v 7z >/dev/null; then 7z "$@"
    else die "7zz or 7z is needed to look inside the OTA package (brew install sevenzip / apt install 7zip)"
    fi
}
awake() { if command -v caffeinate >/dev/null; then caffeinate -i "$@"; else "$@"; fi; }

# The tag and everything derived from it.
TAG="${TAG:-$(git -C "$HERE" describe --tags --exact-match 2>/dev/null || true)}"
[ -n "$TAG" ] || die "HEAD has no tag; set TAG=vX.Y.Z"
[[ "$TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?$ ]] || die "tag '$TAG' is not vX.Y.Z[-suffix]"
VER="${TAG#v}"; VER="${VER%%-*}"
OTA_VER="9.$VER"                           # CREALITY_OTA_VERSION = 9.${DISTRO_VERSION}
OTA_DIR="${BOARD}_ota_img_V${OTA_VER}"     # the directory inside the package = the file name
OTA_NAME="$OTA_DIR.img"
KERNEL_NAME="datel-os-$TAG-xImage"
ROOTFS_NAME="datel-os-$TAG-rootfs.squashfs"
OTA_RELEASE_NAME="datel-os-$TAG.ota.img"
# zklippy (GPLv3) comes from a private repository, so every release carries the
# source of the commit it was built from (zklippy_git.bb's SRCREV)
ZKLIPPY_SRC_NAME="datel-os-$TAG-zklippy-src.tar.gz"
ZKLIPPY_RECIPE="$HERE/meta-creality-k1/recipes-printer/zklippy/zklippy_git.bb"
ZKLIPPY_MIRROR=/work/k1-yocto-6.0/build/downloads/git2/github.com.datel-os.datel-zklippy.git
# datel-ui, the touch screen (GPLv3), the same way
UI_SRC_NAME="datel-os-$TAG-datel-ui-src.tar.gz"
UI_RECIPE="$HERE/meta-creality-k1/recipes-printer/datel-ui/datel-ui_git.bb"
UI_MIRROR=/work/k1-yocto-6.0/build/downloads/git2/github.com.datel-os.datel-ui.git
KAS_IMAGE=ghcr.io/siemens/kas/kas:4.7
zklippy_rev() { sed -n 's/^SRCREV = "\([0-9a-f]\{40\}\)"/\1/p' "$ZKLIPPY_RECIPE"; }
ui_rev() { sed -n 's/^SRCREV_ui = "\([0-9a-f]\{40\}\)"/\1/p' "$UI_RECIPE"; }

version() {
    local dv
    dv=$(sed -n 's/^DISTRO_VERSION = "\(.*\)"/\1/p' "$HERE/meta-creality-k1/conf/distro/k1os.conf")
    [ "$dv" = "$VER" ] || die "tag $TAG but DISTRO_VERSION is '$dv' in meta-creality-k1/conf/distro/k1os.conf"
    echo "$VER"
}

build() {
    version >/dev/null
    echo "== build"
    awake "$HERE/build.sh"
    collect
    sums
}

collect() {
    mkdir -p "$RELEASE_DIR"
    # The deploy dir lives in the Docker volume: copy through a throw-away container.
    docker run --rm -u "$(id -u):$(id -g)" -v "$VOLUME:/work:ro" -v "$RELEASE_DIR:/out" \
        -e DEPLOY="$DEPLOY" -e OTA_NAME="$OTA_NAME" -e K="$KERNEL_NAME" -e R="$ROOTFS_NAME" -e O="$OTA_RELEASE_NAME" \
        busybox sh -ec '
            cd "$DEPLOY"
            have=$(readlink k1-image-creality-k1.rootfs.creality-ota)
            [ "$have" = "$OTA_NAME" ] || { echo "deploy dir holds $have, the tag wants $OTA_NAME: rebuild from the tagged tree" >&2; exit 1; }
            cp -L xImage "/out/$K"
            cp -L k1-image-creality-k1.rootfs.squashfs-xz "/out/$R"
            cp -L "$OTA_NAME" "/out/$O"'
    # zklippy's source from bitbake's own clone in the volume: the bytes the image was
    # built from, without fetching the private repository again
    local rev
    rev=$(zklippy_rev)
    [ -n "$rev" ] || die "no 40-digit SRCREV in $ZKLIPPY_RECIPE"
    docker run --rm -u "$(id -u):$(id -g)" -v "$VOLUME:/work:ro" -v "$RELEASE_DIR:/out" \
        -e MIRROR="$ZKLIPPY_MIRROR" -e REV="$rev" -e Z="$ZKLIPPY_SRC_NAME" \
        --entrypoint bash "$KAS_IMAGE" -ec '
            git -c safe.directory="*" --git-dir="$MIRROR" cat-file -e "$REV^{commit}" ||
                { echo "zklippy $REV is not in $MIRROR: build first" >&2; exit 1; }
            git -c safe.directory="*" --git-dir="$MIRROR" archive --format=tar.gz \
                --prefix="zklippy-${REV:0:12}/" "$REV" > "/out/$Z"'
    rev=$(ui_rev)
    [ -n "$rev" ] || die "no 40-digit SRCREV_ui in $UI_RECIPE"
    docker run --rm -u "$(id -u):$(id -g)" -v "$VOLUME:/work:ro" -v "$RELEASE_DIR:/out" \
        -e MIRROR="$UI_MIRROR" -e REV="$rev" -e Z="$UI_SRC_NAME" \
        --entrypoint bash "$KAS_IMAGE" -ec '
            git -c safe.directory="*" --git-dir="$MIRROR" cat-file -e "$REV^{commit}" ||
                { echo "datel-ui $REV is not in $MIRROR: build first" >&2; exit 1; }
            git -c safe.directory="*" --git-dir="$MIRROR" archive --format=tar.gz \
                --prefix="datel-ui-${REV:0:12}/" "$REV" > "/out/$Z"'
    echo "== collected into $RELEASE_DIR"
    ls -l "$RELEASE_DIR/$KERNEL_NAME" "$RELEASE_DIR/$ROOTFS_NAME" "$RELEASE_DIR/$OTA_RELEASE_NAME" \
        "$RELEASE_DIR/$ZKLIPPY_SRC_NAME" "$RELEASE_DIR/$UI_SRC_NAME"
}

sums() {
    cd "$RELEASE_DIR"
    local f
    : > SHA256SUMS.new
    for f in $(find . -maxdepth 1 -type f ! -name 'SHA256SUMS*' -exec basename {} \; | sort); do sha256 "$f" >> SHA256SUMS.new; done
    mv SHA256SUMS.new SHA256SUMS
    cat SHA256SUMS
}

check_ota() {   # $1 package: only the tagged version, only kernel and rootfs chunks inside
    local f="$1" pw paths p base bad=0 types
    pw=$(openssl passwd -1 -salt cxswfile "${BOARD}C3_7e_bz")
    paths=$(sevenzip l -slt -ba -p"$pw" "$f" | sed -n 's/^Path = //p') || die "cannot list $f"
    [ -n "$paths" ] || die "$f: empty listing"
    while IFS= read -r p; do
        [ "$p" = "$OTA_DIR" ] && continue
        case "$p" in "$OTA_DIR"/*) ;; *) echo "  $p: outside $OTA_DIR" >&2; bad=1; continue ;; esac
        if [ "$p" = "$OTA_DIR/ota_config.in" ] || [ "$p" = "$OTA_DIR/ota_v$OTA_VER" ]; then continue; fi
        case "$p" in "$OTA_DIR/ota_v$OTA_VER"/*) ;; *) echo "  $p: not under ota_v$OTA_VER" >&2; bad=1; continue ;; esac
        base="${p##*/}"
        if ! [[ "$base" =~ ^(ota_v$OTA_VER\.ok|ota_update\.in|ota_md5_(xImage|rootfs\.squashfs)\.[0-9a-f]{32}|(xImage|rootfs\.squashfs)\.[0-9]{4}\.[0-9a-f]{32})$ ]]; then
            echo "  $p: not a kernel or rootfs chunk" >&2; bad=1
        fi
    done <<< "$paths"
    [ "$bad" = 0 ] || die "$f carries more than the kernel and the root filesystem"
    types=$(sevenzip e -so -p"$pw" "$f" "$OTA_DIR/ota_v$OTA_VER/ota_update.in" | sed -n 's/^img_type=//p' | sort | tr '\n' ' ')
    [ "$types" = "kernel rootfs " ] || die "$f: ota_update.in installs '$types', expected kernel and rootfs only"
    echo "  $(basename "$f"): $OTA_DIR, $(echo "$paths" | grep -c "/xImage\.[0-9]") kernel chunks, $(echo "$paths" | grep -c "/rootfs\.squashfs\.[0-9]") rootfs chunks, img_type: $types"
}

check_zklippy_src() {  # the source of the commit the recipe names, license included
    local rev prefix list
    rev=$(zklippy_rev)
    [ -n "$rev" ] || die "no 40-digit SRCREV in $ZKLIPPY_RECIPE"
    [ -f "$ZKLIPPY_SRC_NAME" ] || die "$ZKLIPPY_SRC_NAME missing (zklippy is GPLv3: the release carries its source)"
    prefix="zklippy-${rev:0:12}/"
    list=$(tar -tzf "$ZKLIPPY_SRC_NAME") || die "$ZKLIPPY_SRC_NAME is not a gzip tar"
    for f in COPYING build.zig src/main.zig; do
        grep -qxF "$prefix$f" <<< "$list" || die "$ZKLIPPY_SRC_NAME has no $prefix$f (SRCREV $rev)"
    done
    echo "  $ZKLIPPY_SRC_NAME: $(echo "$list" | grep -vc '/$') files of zklippy ${rev:0:12}"
}

check_ui_src() {  # datel-ui's source of the commit the recipe names, license included
    local rev prefix list
    rev=$(ui_rev)
    [ -n "$rev" ] || die "no 40-digit SRCREV_ui in $UI_RECIPE"
    [ -f "$UI_SRC_NAME" ] || die "$UI_SRC_NAME missing (datel-ui is GPLv3: the release carries its source)"
    prefix="datel-ui-${rev:0:12}/"
    list=$(tar -tzf "$UI_SRC_NAME") || die "$UI_SRC_NAME is not a gzip tar"
    for f in COPYING build.zig src/main.zig; do
        grep -qxF "$prefix$f" <<< "$list" || die "$UI_SRC_NAME has no $prefix$f (SRCREV_ui $rev)"
    done
    echo "  $UI_SRC_NAME: $(echo "$list" | grep -vc '/$') files of datel-ui ${rev:0:12}"
}

check() {
    version >/dev/null
    [ -d "$RELEASE_DIR" ] || die "no $RELEASE_DIR"
    cd "$RELEASE_DIR"
    local f lc n
    # Only the files a release ships, and nothing that smells like a bootloader.
    for f in *; do
        [ "$f" = "$ZKLIPPY_SRC_NAME" ] && continue
        [ "$f" = "$UI_SRC_NAME" ] && continue
        lc=$(echo "$f" | tr '[:upper:]' '[:lower:]')
        case "$lc" in *u-boot*|*uboot*|*spl*|*xboot*|*rtos*|*zero.bin*|*.dtb|*.bin|*.tgz|*.tar*)
            die "$f: bootloader, RTOS or stray build output, never part of a release" ;; esac
        case "$f" in
            SHA256SUMS|"$KERNEL_NAME"|"$ROOTFS_NAME"|"$OTA_RELEASE_NAME") ;;
            *) die "unexpected file $f in $RELEASE_DIR" ;;
        esac
    done
    [ -s SHA256SUMS ] || die "SHA256SUMS missing (tools/release.sh sums)"
    sha256 -c --quiet SHA256SUMS || die "SHA256SUMS does not match"
    for f in "$KERNEL_NAME" "$ROOTFS_NAME" "$OTA_RELEASE_NAME"; do [ -f "$f" ] || die "$f missing"; done
    n=$(size "$KERNEL_NAME"); [ "$n" -le "$KERNEL_SLOT" ] || die "$KERNEL_NAME is $n B, the kernel slot has $KERNEL_SLOT"
    echo "  $KERNEL_NAME: $n B"
    n=$(size "$ROOTFS_NAME"); [ "$n" -le "$ROOTFS_SLOT" ] || die "$ROOTFS_NAME is $n B, the rootfs slot has $ROOTFS_SLOT"
    echo "  $ROOTFS_NAME: $n B"
    check_ota "$OTA_RELEASE_NAME"
    check_zklippy_src
    check_ui_src
    echo "check OK: $TAG (DISTRO_VERSION $VER, OTA $OTA_VER)"
}

# The tags that have a Release; nothing when GitHub does not answer.
published() {
    local api="repos/${REPO_URL#https://github.com/}/releases?per_page=100"
    { gh api "$api" 2>/dev/null || curl -fsSL -m 20 "https://api.github.com/$api" 2>/dev/null || true; } |
        grep -o '"tag_name": *"[^"]*"' | cut -d'"' -f4 || true
}
notes() {
    local sha prev public range
    sha=$(git -C "$HERE" rev-parse --short "$TAG^{commit}" 2>/dev/null || git -C "$HERE" rev-parse --short HEAD)
    # the last release people have: a tag that was never published is passed over
    prev=$(git -C "$HERE" describe --tags --abbrev=0 "$TAG^" 2>/dev/null || true)
    public=$(published)
    while [ -n "$public" ] && [ -n "$prev" ] && ! grep -qxF "$prev" <<< "$public"; do
        prev=$(git -C "$HERE" describe --tags --abbrev=0 "$prev^" 2>/dev/null || true)
    done
    echo "Datel OS images for the Creality K1 and, experimental, the K1C, K1 SE, K1 Max and K1 Max SE (Ingenic X2000), built from commit $sha."
    echo
    echo "| File | Contents |"
    echo "|---|---|"
    echo "| \`$KERNEL_NAME\` | Linux 7.3 kernel, \`xImage\` for mmcblk0p5/p6 |"
    echo "| \`$ROOTFS_NAME\` | the system with zklippy (Kalico's Klipper host ported to Zig) and its own MCU firmware (reflashes all three MCUs on a cold start), squashfs for mmcblk0p7/p8 |"
    echo "| \`$OTA_RELEASE_NAME\` | the same as a package for the Creality updater; rename to \`$OTA_NAME\` before use |"
    echo "| \`$ZKLIPPY_SRC_NAME\` | the source of zklippy $(zklippy_rev | cut -c1-12) as the system runs it (GPL-3.0) |"
    echo "| \`$UI_SRC_NAME\` | the source of datel-ui $(ui_rev | cut -c1-12), the touch screen, as the system runs it (GPL-3.0; LVGL 9.6 is fetched from its release tarball) |"
    echo "| \`SHA256SUMS\` | checksums of all files |"
    echo
    echo "Installation is described in [docs/INSTALL.md]($REPO_URL/blob/$TAG/docs/INSTALL.md). The package holds only the kernel and the system and is written into the inactive slot; the bootloader, the RTOS and partition \`mmcblk0p9\` are not touched. Datel OS boots in trial mode: until you run \`k1os-slot keep\`, a power cycle brings the previous system back."
    echo
    if [ -n "$prev" ]; then
        echo "## Changes since $prev"
        range="$prev..$TAG"
    else
        echo "## Changes (first release)"
        range="$TAG"
    fi
    echo
    git -C "$HERE" log --no-merges --format='- %s (%h)' "$range" 2>/dev/null || git -C "$HERE" log --no-merges --format='- %s (%h)'
    if [ -n "$prev" ]; then echo; echo "Full diff: $REPO_URL/compare/$prev...$TAG"; fi
}

case "${1:-}" in
    build) build ;;
    collect) collect ;;
    sums) sums ;;
    check) check ;;
    notes) notes ;;
    version) version ;;
    *) sed -n '2,19p' "$0" >&2; exit 1 ;;
esac
