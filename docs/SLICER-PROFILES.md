# K1C Cura profile

The repository ships one Cura profile for the Creality K1C in `profiles/`:

- printer definition **Creality K1C** (`profiles/cura/definitions/creality_k1c.def.json`),
  inheriting Cura's `creality_base`, with the K1C 220 x 220 x 250 mm build volume, limits and
  stock `START_PRINT` / `END_PRINT` macros;
- a 0.4 mm nozzle variant and extruder definition;
- **K1C PLA 0.20 Standard** (`profiles/cura/profiles/K1C PLA 0.20 Standard.curaprofile`).

There is also a small installer and instructions in [profiles/README.md](../profiles/README.md)
and [profiles/cura/README.md](../profiles/cura/README.md). Nothing is installed on the printer;
import the files in Cura on a computer.

## What was tested

The profile values come from a Cura 5.14.1 PLA 0.20 mm profile that was in daily use for real
prints on a Creality K1C running stock Creality firmware (same `START_PRINT` / `END_PRINT` macros),
and the same profile was tried on a K1 SE. Files were imported and sliced with Cura 5.14.1
(setting version 27). **It has not yet been printed on Datel OS**; intended Datel OS release is
1.9.0. Print a small test first.

Other slicers, other materials and the K1, K1 SE, K1 Max and K1 Max SE are not covered by this
profile.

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
