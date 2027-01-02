#!/usr/bin/env python3
"""Fits Mainsail 2.20.0's panel for AFC filament changers to the CFS. zklippy's
[cfs] answers under AFC's names, so that the panel works with it as it is;
what is left is

  * its title: "CFS", not the name of another project's hardware,
  * its menu of AFC's functions, which goes: lengths of tubes and sensors that
    the CFS does not have, and a link to AFC's manual,
  * the dialog with a slot's material and colour, which did not take them
    without a weight.

Mainsail shows the panel only when the printer has the object AFC, which it
has only with a CFS turned on.

    patch-cfs-panel.py <Mainsail's installed directory>

Stops with an error when the release is not the one this was written for."""
import pathlib
import re
import sys

BUNDLE = "assets/index-C7jMhr-u.js"
# the panel's buttons: the functions and the view's settings
BUTTONS = ('"card-class":`afc-control-panel`},scopedSlots:e._u([{key:`buttons`,fn:function(){return[t(xP),t(sP)]}',
           '"card-class":`afc-control-panel`},scopedSlots:e._u([{key:`buttons`,fn:function(){return[t(sP)]}')
# a weight of 0 is one that nobody knows
WEIGHT = ("get disableSetBtn(){return!this.material||!this.weight||!this.color}",
          "get disableSetBtn(){return!this.material||!this.color}")
# the other languages take the English title
LANGUAGES = 10
TITLE = re.compile(r'(\bHeadline"?:)(["`])[^"`]*\bAFC\b[^"`]*\2')
REVISION = "k1os-cfs-panel-1"


def main():
    dist = pathlib.Path(sys.argv[1])
    changed = []

    bundle = dist / BUNDLE
    if not bundle.is_file():
        sys.exit(f"patch-cfs-panel: there is no {BUNDLE}, this is not Mainsail 2.20.0")
    text = bundle.read_text(encoding="utf-8")
    for old, new in (BUTTONS, WEIGHT):
        if text.count(old) != 1:
            sys.exit(f"patch-cfs-panel: not as in Mainsail 2.20.0: {old}")
        text = text.replace(old, new)
    bundle.write_text(text, encoding="utf-8")
    changed.append(BUNDLE)

    for path in sorted((dist / "assets").glob("*.js")):
        text = path.read_text(encoding="utf-8")
        text, found = TITLE.subn(r"\1\2CFS\2", text)
        if found > 1:
            sys.exit(f"patch-cfs-panel: {path.name} has {found} titles, expected one")
        if found:
            path.write_text(text, encoding="utf-8")
            changed.append(f"assets/{path.name}")
    if len(changed) != 1 + LANGUAGES:
        sys.exit(f"patch-cfs-panel: the title is in {len(changed) - 1} languages, expected {LANGUAGES}")

    # a browser with Mainsail's service worker fetches them again
    worker = dist / "sw.js"
    text = worker.read_text(encoding="utf-8")
    for name in changed:
        old = '{url:"%s",revision:null}' % name
        if text.count(old) != 1:
            sys.exit(f"patch-cfs-panel: {name} is not in sw.js once")
        text = text.replace(old, '{url:"%s",revision:"%s"}' % (name, REVISION))
    worker.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
