# Cura profile for the Creality K1C

For the **Creality K1C** with a 0.4 mm nozzle (bed 220 x 220 x 250 mm) and Cura 5.14 (`setting_version` 27). Nothing is installed on the printer; the files go into Cura on a computer.

| File in `cura/` | What it is |
|---|---|
| `definitions/creality_k1c.def.json` | The printer **Creality K1C**, inheriting Cura's `creality_base`, with the K1C's limits and the `START_PRINT` / `END_PRINT` macros |
| `extruders/creality_k1c_extruder_0.def.json` | Extruder 1, 1.75 mm filament |
| `variants/creality_k1c_0.4.inst.cfg` | The 0.4 mm nozzle |
| `profiles/K1C PLA 0.20 Standard.curaprofile` | The PLA profile, values below |

**It has not been printed on Datel OS yet.** The values come from a profile in daily use with Cura 5.14.1 on a K1C with Creality's firmware, and it was tried on a K1 SE. Print something small first. Other materials and the other printers are not covered.

## Install

Fastest: copy the three definition files into Cura's user configuration directory
(`definitions/`, `extruders/`, `variants/`) and import the `.curaprofile` via
**Preferences > Configure Cura > Profiles > Import**, then restart Cura and add the non-networked
printer **Creality3D > Creality K1C**, nozzle **0.4mm Nozzle**, material **Generic PLA**, quality
**K1C PLA 0.20 Standard**.

Cura's configuration directory is `~/Library/Application Support/Cura/5.14` on macOS,
`%APPDATA%\cura\5.14` on Windows and `~/.local/share/cura/5.14` on Linux.

Or run:

```sh
python3 profiles/tools/install_cura_profiles.py
python3 profiles/tools/install_cura_profiles.py --dry-run
python3 profiles/tools/install_cura_profiles.py --cura-config-dir "/path/to/cura/5.14"
python3 profiles/tools/install_cura_profiles.py --uninstall
```

## Start G-code

```gcode
M140 S0
M104 S0
START_PRINT EXTRUDER_TEMP={material_print_temperature_layer_0} BED_TEMP={material_bed_temperature_layer_0}
```

Cura's own preheat is cancelled so `START_PRINT` runs the stock heat, home, wipe, probe and purge
sequence. The profile does not set pressure advance; `printer.cfg` keeps the tuned value. `END_PRINT`
ends the print.

## Profile

| Setting | Value |
|---|---|
| Layer height / first layer | 0.20 / 0.20 mm |
| Line width | 0.42 mm (inner wall 0.45 mm, first layer 110 %) |
| Nozzle / bed | 225 C; bed 55 C first layer, 45 C after |
| Flow | 97 % / 105 % first layer |
| Speed | 150 mm/s print and walls, 100 mm/s top/bottom, 50 mm/s first layer, 500 mm/s travel |
| Acceleration | 8000 mm/s2 print, 3000 walls, 2000 top/bottom, 1000 first layer/skirt; jerk control off |
| Retraction | 0.8 mm at 40 mm/s, 0.4 mm Z-hop; combing no outer surfaces |
| Infill / walls | 50 % grid; 2 walls; 4 top/bottom layers |
| Adhesion / support | skirt; supports off |
| Cooling | part fan 100 % from layer 2 |
| Seam | sharpest corner |

The profile stays within the K1C hardware limits (nozzle rated 300 C, bed rated 100 C, no chamber
heater).

## License

The printer definition is derived from UltiMaker's for the K1 Max and is under the LGPL-3.0, like
Cura; the rest is under this repository's MIT license ([docs/LICENSES.md](../docs/LICENSES.md)).
