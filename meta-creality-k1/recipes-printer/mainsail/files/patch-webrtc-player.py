#!/usr/bin/env python3
"""Puts webrtc-player.js in place of the WebRTC camera-streamer player's
methods in Mainsail 2.20.0's release build, and gives that file a revision in
the service worker's precache list, so that a browser which installed the
worker fetches it again instead of serving the old one from its cache.

    patch-webrtc-player.py <Mainsail's installed directory> <webrtc-player.js>

Stops with an error when the release is not the one the methods were written
for: a new Mainsail needs a new look at its player first."""
import hashlib
import pathlib
import re
import sys

PLAYER = "assets/WebrtcCameraStreamer-CnqeO3RP.js"
# from the constructor to onVideoDimensionsChange() of the player in 2.20.0
ORIGINAL = "44b78a47e0478ae1ac36f7e33b209568b496aa723d3ca7be697699cee3f2af18"
REVISION = "k1os-webrtc-player-2"


def once(text, old, new, what):
    found = text.count(old)
    if found != 1:
        sys.exit(f"patch-webrtc-player: {what} found {found} times, expected once")
    return text.replace(old, new)


def main():
    dist = pathlib.Path(sys.argv[1])
    methods = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")
    # The release is lowered below ES2020 and the methods go in as they are:
    # one "?." or "??" and a browser from before 2020 cannot load the player.
    code = re.sub(r"/\*.*?\*/", "", methods, flags=re.S)
    if re.search(r"\?\.(?=[A-Za-z_$\[(])|\?\?", code):
        sys.exit("patch-webrtc-player: webrtc-player.js uses ?. or ??, which the release build does not")

    player = dist / PLAYER
    text = player.read_text(encoding="utf-8")
    first = text.find("constructor(...e){")
    end = text.find("onVideoDimensionsChange(){")
    if first < 0 or end < 0 or hashlib.sha256(text[first:end].encode()).hexdigest() != ORIGINAL:
        sys.exit(f"patch-webrtc-player: {player} is not the player of Mainsail 2.20.0")
    start = text.index("async start(){", first)
    text = text[:start] + "\n" + methods + "\n" + text[end:]
    text = once(text, "this.restartTimer=null}get url(){",
                "this.restartTimer=null,this.streamSession=0,this.gone=!1}get url(){",
                "the end of the player's constructor")
    player.write_text(text, encoding="utf-8")

    worker = dist / "sw.js"
    text = worker.read_text(encoding="utf-8")
    text = once(text, '{url:"%s",revision:null}' % PLAYER,
                '{url:"%s",revision:"%s"}' % (PLAYER, REVISION),
                "the player's entry in sw.js")
    worker.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
