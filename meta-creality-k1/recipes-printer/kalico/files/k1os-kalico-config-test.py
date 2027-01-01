#!/usr/bin/env python3
"""Host tests for k1os-kalico-config's chamber hooks and START_PRINT MATERIAL.

    python3 k1os-kalico-config-test.py <path to k1os-kalico-config>

No printer or Klipper needed: works on temporary config files and checks that
only unmodified stock macros are edited, never a macro the user has changed.
"""
import importlib.machinery
import importlib.util
import os
import shutil
import sys
import tempfile

SCRIPT = os.path.abspath(sys.argv[1])
loader = importlib.machinery.SourceFileLoader("k1os_kalico_config", SCRIPT)
spec = importlib.util.spec_from_loader("k1os_kalico_config", loader)
mod = importlib.util.module_from_spec(spec)
loader.exec_module(mod)

FAILS = 0


def check(what, cond, detail=""):
    global FAILS
    if cond:
        print("ok   %s" % what)
    else:
        FAILS += 1
        print("FAIL %s%s" % (what, (": " + str(detail)) if detail else ""))


tmp = tempfile.mkdtemp(prefix="k1os-kalico-config-test-")
try:
    rough = mod.CANONICAL_ROUGH_G28 + "\n"
    draw = mod.CANONICAL_DRAW_ONE_LINE + "\n"
    start = mod.CANONICAL_START_PRINT + "\n"

    # Unmodified stock macros get both hooks, with MATERIAL passed through.
    path = os.path.join(tmp, "k1os_kalico.cfg")
    open(path, "w", encoding="utf-8").write(rough + "\n" + draw)
    mod.add_chamber_hooks(path)
    text = open(path, encoding="utf-8").read()
    check("stock CX_ROUGH_G28 gets the start hook",
          "    _KCHAMBER_START MATERIAL={params.MATERIAL|default('')}\n" in text, text)
    check("stock CX_PRINT_DRAW_ONE_LINE gets the soak hook",
          "    _KCHAMBER_BEFORE_PRINT\n" in text, text)
    check("hook is guarded so an older slot still starts",
          "{% if 'gcode_macro _KCHAMBER_START' in printer %}" in text)
    once = text
    mod.add_chamber_hooks(path)
    check("add_chamber_hooks is idempotent", open(path, encoding="utf-8").read() == once)

    # A user-modified CX_ROUGH_G28 is left byte-for-byte alone.
    changed = rough.replace("  M104 S{p.g28_ext_temp}\n",
                            "  M104 S{p.g28_ext_temp}\n  M117 my custom start\n")
    assert changed != rough
    path = os.path.join(tmp, "modified.cfg")
    open(path, "w", encoding="utf-8").write(changed + "\n" + draw)
    mod.add_chamber_hooks(path)
    text = open(path, encoding="utf-8").read()
    check("user-modified CX_ROUGH_G28 is unchanged",
          text.startswith(changed) and "_KCHAMBER_START" not in text.split("[gcode_macro CX_PRINT_DRAW_ONE_LINE]")[0],
          text)
    check("untouched CX_PRINT_DRAW_ONE_LINE still gets its hook",
          "    _KCHAMBER_BEFORE_PRINT\n" in text.split("[gcode_macro CX_PRINT_DRAW_ONE_LINE]")[1])

    # Both macros modified: nothing is touched at all.
    changed_draw = draw.replace("  SAVE_GCODE_STATE NAME=_k1os_purge\n",
                                "  M117 my purge\n  SAVE_GCODE_STATE NAME=_k1os_purge\n")
    path = os.path.join(tmp, "both-modified.cfg")
    original = changed + "\n" + changed_draw
    open(path, "w", encoding="utf-8").write(original)
    mod.add_chamber_hooks(path)
    check("two user-modified macros are left untouched",
          open(path, encoding="utf-8").read() == original)

    # No legacy rename: a custom macro mentioning the old name is untouched.
    legacy = "[gcode_macro MY_CUSTOM]\ngcode:\n  _K1OS_CHAMBER_START\n"
    path = os.path.join(tmp, "legacy.cfg")
    open(path, "w", encoding="utf-8").write(legacy)
    mod.add_chamber_hooks(path)
    check("no _K1OS_CHAMBER rename is performed",
          open(path, encoding="utf-8").read() == legacy)

    # START_PRINT stock macro passes MATERIAL through to CX_ROUGH_G28.
    path = os.path.join(tmp, "gcode_macro.cfg")
    open(path, "w", encoding="utf-8").write(start)
    mod.add_start_print_material(path)
    text = open(path, encoding="utf-8").read()
    check("stock START_PRINT passes MATERIAL to CX_ROUGH_G28",
          "CX_ROUGH_G28 EXTRUDER_TEMP={extruder_temp} BED_TEMP={bed_temp} "
          "MATERIAL={params.MATERIAL|default('')}" in text, text)
    once = text
    mod.add_start_print_material(path)
    check("add_start_print_material is idempotent", open(path, encoding="utf-8").read() == once)

    # A user-modified START_PRINT is left alone.
    modified_start = start.replace("  WAIT_TEMP_END\n", "  WAIT_TEMP_END\n  M117 custom\n")
    path = os.path.join(tmp, "gcode_macro_modified.cfg")
    open(path, "w", encoding="utf-8").write(modified_start)
    mod.add_start_print_material(path)
    check("user-modified START_PRINT is untouched",
          open(path, encoding="utf-8").read() == modified_start)

    # Missing file is harmless.
    mod.add_chamber_hooks(os.path.join(tmp, "missing.cfg"))
    mod.add_start_print_material(os.path.join(tmp, "missing.cfg"))
    check("missing files are ignored", True)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("k1os_kalico_config: %d checks, %d failed" % (11, FAILS))
sys.exit(1 if FAILS else 0)
