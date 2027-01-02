#!/usr/bin/env python3
"""Host tests for k1os-kalico-config's chamber hooks, START_PRINT MATERIAL and the
move of the probe's z_offset.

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

CHECKS = 0
FAILS = 0


def check(what, cond, detail=""):
    global CHECKS, FAILS
    CHECKS += 1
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

    # The probe's z_offset moves to the SAVE_CONFIG block, where it can be saved.
    def moved(kalico, printer):
        k, p = os.path.join(tmp, "z-kalico.cfg"), os.path.join(tmp, "z-printer.cfg")
        open(k, "w", encoding="utf-8").write(kalico)
        open(p, "w", encoding="utf-8").write(printer)
        mod.move_z_offset(k, p)
        first = open(k, encoding="utf-8").read(), open(p, encoding="utf-8").read()
        mod.move_z_offset(k, p)
        again = open(k, encoding="utf-8").read(), open(p, encoding="utf-8").read()
        check("move_z_offset is idempotent", first == again)
        return first

    frag = open(os.path.join(os.path.dirname(SCRIPT), "k1os_kalico.cfg"), encoding="utf-8").read()
    head = "[include k1os_kalico.cfg]\n[printer]\nmax_accel: 20000\n\n"
    tare = ("#*#\n#*# [load_cell_probe]\n#*# counts_per_gram = 116.71463\n"
            "#*# reference_tare_counts = 1, 2, 3, 4\n#*#\n#*# [input_shaper]\n#*# shaper_type_x = ei\n")
    k, p = moved(frag, head + mod.SAVE_CONFIG_HEADER + tare)
    check("z_offset left the shipped k1os_kalico.cfg", not mod.Z_OFFSET_LINE.search(k))
    check("nothing else in it changed", len(k.splitlines()) == len(frag.splitlines())
          and sum(a != b for a, b in zip(k.splitlines(), frag.splitlines())) == 1)
    check("z_offset is in the probe's saved section",
          p == head + mod.SAVE_CONFIG_HEADER + tare.replace(
              "[load_cell_probe]\n", "[load_cell_probe]\n#*# z_offset = -0.01\n"), p)
    k, p = moved(frag, head + mod.SAVE_CONFIG_HEADER + tare.replace(
        "#*# counts", "#*# z_offset = 0.040\n#*# counts"))
    check("a saved z_offset stays", "z_offset = 0.040" in p and "-0.01" not in p, p)
    k, p = moved(frag, head)
    check("a printer.cfg without the block gets one",
          p == head.rstrip("\n") + "\n\n" + mod.SAVE_CONFIG_HEADER.rstrip("\n")
          + "\n#*#\n#*# [load_cell_probe]\n#*# z_offset = -0.01\n", p)
    k, p = moved(frag, head + "[load_cell_probe]\nz_offset: -0.16 # mine\n\n" + mod.SAVE_CONFIG_HEADER + tare)
    check("one set in printer.cfg itself is the one that counts", "#*# z_offset = -0.16\n" in p, p)
    other = "[probe]\nz_offset: 1\n"
    k, p = moved(other, head)
    check("another section's z_offset is left alone", (k, p) == (other, head))

    # The brush of the K1C and the K1 SE: only where the stock file has it, for a
    # new and for an earlier conversion, and never over changed macros.
    stock_k1 = ("[prtouch_v2]  # K1\nclr_noz_start_x: 95\nclr_noz_start_y: 221\n"
                "clr_noz_len_x: 40\nclr_noz_len_y: 2\n[bed_mesh]\nspeed: 1\n")
    stock_k1c = ("[prtouch_v2]  # K1\nclr_noz_start_x: 87\nclr_noz_start_y: 225\n"
                 "clr_noz_len_x: 46\nclr_noz_len_y: 1 # mm\nclr_noz_quick: true\n"
                 "clr_quick_high:0.7\nclr_xy_quick_spd:100\nclr_quick_times:10\n"
                 "clr_quick_react_dis:5\n[bed_mesh]\nspeed: 1\n")
    mod.FRAG = os.path.join(os.path.dirname(SCRIPT), "k1os_kalico.cfg")
    path = os.path.join(tmp, "brush.cfg")

    def brushed(stock, text=frag):
        open(path, "w", encoding="utf-8").write(text)
        mod.add_brush(stock, path)
        first = open(path, encoding="utf-8").read()
        mod.add_brush(stock, path)
        check("add_brush is idempotent", open(path, encoding="utf-8").read() == first)
        return first

    check("without the file in the image nothing is added", brushed(stock_k1c) == frag)
    real_glob = mod.glob.glob
    mod.glob.glob = lambda name: [name]
    try:
        check("a K1 keeps its pad", brushed(stock_k1) == frag)
        check("a lost backup changes nothing", brushed("") == frag)
        text = brushed(stock_k1c)
        check("a K1C gets its brush, last in the file", text.startswith(frag.rstrip("\n"))
              and text.endswith("gcode:\n\n[include /usr/share/k1os/nozzle_brush*.cfg]\n"), text[-700:])
        for v in ("x_min: 87", "x_len: 46", "y_min: 225", "y_len: 1", "depth: 0.7",
                  "speed: 100", "times: 10", "margin: 5", "min_height: 1.6"):
            check("the brush has " + v, "\nvariable_%s\n" % v in text)
        off = text.replace("[include /usr/share/k1os/nozzle_brush", "#[include /usr/share/k1os/nozzle_brush")
        check("one commented out stays so", brushed(stock_k1c, off) == off)
        mine = frag.replace("  G1 X{x + 20} F600\n", "  G1 X{x + 30} F600\n")
        assert mine != frag
        check("changed wiping macros are left alone", brushed(stock_k1c, mine) == mine)
        check("a stock file without the place changes nothing",
              brushed(stock_k1c.replace("clr_noz_start_x: 87\n", "")) == frag)
        # an earlier conversion finds the stock file in its backup
        mod.MARK = os.path.join(tmp, "mark")
        os.mkdir(os.path.join(tmp, "backup"))
        open(os.path.join(tmp, "backup", "printer.cfg"), "w", encoding="utf-8").write(stock_k1c)
        open(mod.MARK, "w", encoding="utf-8").write(os.path.join(tmp, "backup") + "\n")
        check("the stock file is read from the backup", mod.stock_printer_cfg() == stock_k1c)
        os.remove(os.path.join(tmp, "backup", "printer.cfg"))
        check("a backup that is gone is no error", mod.stock_printer_cfg() == "")
    finally:
        mod.glob.glob = real_glob

    # M600's file reaches a configuration converted by an older image, once; an
    # include taken out by hand stays out.
    line = "[include /usr/share/k1os/filament_change*.cfg]\n"
    check("the shipped k1os_kalico.cfg includes M600", frag.count(line) == 1)
    path = os.path.join(tmp, "older.cfg")
    real_glob = mod.glob.glob
    mod.glob.glob = lambda name: [name]
    try:
        open(path, "w", encoding="utf-8").write(frag.replace(line, ""))
        mod.add_later_includes(path)
        mod.add_later_includes(path)
        text = open(path, encoding="utf-8").read()
        check("an older one gets it once", text.count(line) == 1, text[-300:])
        off = frag.replace(line, "#" + line)
        open(path, "w", encoding="utf-8").write(off)
        mod.add_later_includes(path)
        check("one commented out stays so", open(path, encoding="utf-8").read() == off)
    finally:
        mod.glob.glob = real_glob

    # Missing file is harmless.
    mod.add_chamber_hooks(os.path.join(tmp, "missing.cfg"))
    mod.add_start_print_material(os.path.join(tmp, "missing.cfg"))
    check("missing files are ignored", True)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("k1os_kalico_config: %d checks, %d failed" % (CHECKS, FAILS))
sys.exit(1 if FAILS else 0)
