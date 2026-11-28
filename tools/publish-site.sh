#!/bin/bash
# Publish site/ to GitHub Pages of the public repository datel-os/datel-os,
# branch gh-pages (one commit, replacing what was there). The public main
# branch is the release mirror and is not touched.
#
#   tools/publish-site.sh            show what would be published
#   tools/publish-site.sh --push     publish it
#
# Pages serves the branch at https://datel-os.github.io/datel-os/.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
REPO="${REPO:-datel-os/datel-os}"
SRC="$HERE/site"
[ -f "$SRC/index.html" ] || { echo "STOP: $SRC/index.html missing" >&2; exit 1; }

TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
cp -R "$SRC/." "$TMP/"
touch "$TMP/.nojekyll"   # serve the files as they are
cd "$TMP"
git init -q -b gh-pages
git add -A
git commit -q -m "Website from k1-yocto $(git -C "$HERE" rev-parse --short HEAD)"
git ls-files
if [ "${1:-}" = --push ]; then
    git push -q --force "https://github.com/$REPO.git" gh-pages
    echo "== pushed to $REPO gh-pages"
else
    echo "== nothing pushed; run with --push"
fi
