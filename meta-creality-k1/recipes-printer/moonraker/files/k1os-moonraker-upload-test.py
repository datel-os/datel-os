#!/usr/bin/env python3
"""Host test for the Moonraker upload/metadata race patch.

Runs against a Moonraker checkout with 0003 applied:
    python3 k1os-moonraker-upload-test.py /path/to/moonraker
No Moonraker dependencies (PIL, inotify_simple, preprocess_cancellation) or
printer hardware are needed; those modules are stubbed.
"""
from __future__ import annotations
import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import threading
import types
from pathlib import Path


def load_module(name, path, packages=()):
    for pkg in packages:
        if pkg not in sys.modules:
            m = types.ModuleType(pkg)
            m.__path__ = []
            sys.modules[pkg] = m
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def load_metadata(path):
    if "PIL" not in sys.modules:
        try:
            import PIL  # noqa: F401
        except ImportError:
            pil = types.ModuleType("PIL")
            pil.Image = type("Image", (), {})
            sys.modules["PIL"] = pil
    return load_module("k1os_test_metadata", str(path))


def load_file_manager(path):
    if "inotify_simple" not in sys.modules:
        inotify = types.ModuleType("inotify_simple")
        inotify.INotify = type("INotify", (), {})
        flags = types.SimpleNamespace(
            CREATE=1, DELETE=2, MODIFY=4, MOVED_TO=8, MOVED_FROM=16,
            ONLYDIR=32, CLOSE_WRITE=64)
        inotify.flags = flags
        sys.modules["inotify_simple"] = inotify
    packages = [
        "moonraker", "moonraker.utils", "moonraker.utils.json_wrapper",
        "moonraker.components", "moonraker.components.file_manager",
    ]
    for pkg in ["moonraker", "moonraker.utils", "moonraker.utils.json_wrapper",
                "moonraker.components", "moonraker.components.file_manager"]:
        m = types.ModuleType(pkg)
        m.__path__ = []
        sys.modules.setdefault(pkg, m)
    utils = sys.modules["moonraker.utils"]
    utils.source_info = types.SimpleNamespace(source_path=lambda: ".")
    utils.json_wrapper = types.SimpleNamespace(
        loads=json.loads, dumps=json.dumps)
    common = types.ModuleType("moonraker.common")
    class RequestType:
        GET = "GET"; POST = "POST"; DELETE = "DELETE"
        @classmethod
        def all(cls): return (cls.GET, cls.POST, cls.DELETE)
    class TransportType:
        WEBSOCKET = "websocket"
    common.RequestType = RequestType
    common.TransportType = TransportType
    sys.modules["moonraker.common"] = common
    return load_module(
        "moonraker.components.file_manager.file_manager", str(path),
        packages=packages)


def test_process_objects(meta, root: Path):
    class Slicer:
        slicer_name = "cura"
        has_m486_objects = True
        def has_objects(self): return True
    started = threading.Event()
    release = threading.Event()
    def slow_m486(in_file):
        lines = list(in_file)
        started.set()
        assert release.wait(5.0), "processor release timeout"
        for line in lines:
            yield line
    ppc = types.ModuleType("preprocess_cancellation")
    ppc.preprocess_m486 = slow_m486
    ppc.preprocess_slicer = lambda f: iter([])
    ppc.preprocess_cura = lambda f: iter([])
    ppc.preprocess_ideamaker = lambda f: iter([])
    sys.modules["preprocess_cancellation"] = ppc
    path = root / "a.gcode"
    path.write_text("first upload line\n", encoding="utf-8")
    results = []
    t = threading.Thread(
        target=lambda: results.append(meta.process_objects(str(path), Slicer())))
    t.start()
    assert started.wait(5.0), "processor did not start"
    # Second upload replaces the file while the first is being processed.
    path.write_text("second upload line\n", encoding="utf-8")
    release.set()
    t.join(5.0)
    assert not t.is_alive()
    assert results == [False], results
    assert path.read_text(encoding="utf-8") == "second upload line\n"
    leftovers = [n for n in os.listdir(root) if n.startswith(".a.gcode.")]
    assert not leftovers, leftovers

    # Normal processing still replaces the original atomically.
    path2 = root / "b.gcode"
    path2.write_text("old\n", encoding="utf-8")
    ppc.preprocess_m486 = lambda f: iter(["processed\n"])
    assert meta.process_objects(str(path2), Slicer()) is True
    assert path2.read_text(encoding="utf-8") == "processed\n"
    leftovers = [n for n in os.listdir(root) if n.startswith(".b.gcode.")]
    assert not leftovers, leftovers
    print("  ok: process_objects skips stale replace and still processes normally")


async def test_wait_for_metadata(fm, fm_src: str):
    ms = object.__new__(fm.MetadataStorage)
    ms.pending_requests = {}
    evt = asyncio.Event()
    ms.pending_requests["a.gcode"] = ({}, evt)
    task = asyncio.create_task(ms.wait_for_metadata("a.gcode"))
    await asyncio.sleep(0.02)
    assert not task.done(), "wait_for_metadata returned while request pending"
    ms.pending_requests.pop("a.gcode")
    evt.set()
    await asyncio.wait_for(task, 2.0)
    # The upload path must wait before moving the new file over the old one.
    wait_at = fm_src.index("wait_for_metadata(upload_info['filename'])")
    move_at = fm_src.index("_process_uploaded_file(upload_info)", wait_at)
    assert wait_at < move_at
    print("  ok: second upload waits for pending metadata before moving file")


def main():
    repo = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    fdir = repo / "moonraker" / "components" / "file_manager"
    meta_path = fdir / "metadata.py"
    fm_path = fdir / "file_manager.py"
    meta = load_metadata(meta_path)
    with tempfile.TemporaryDirectory(prefix="k1os-mr-upload-") as tmp:
        test_process_objects(meta, Path(tmp))
    fm = load_file_manager(fm_path)
    asyncio.run(test_wait_for_metadata(fm, fm_path.read_text(encoding="utf-8")))
    print("k1os-moonraker-upload-test: all checks passed")


if __name__ == "__main__":
    main()
