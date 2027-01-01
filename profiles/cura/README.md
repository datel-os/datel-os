# Cura profile for the Creality K1C

Cura 5.x layout (tested with Cura 5.14.1, `setting_version = 27`):

- `definitions/creality_k1c.def.json` - printer **Creality K1C**, inherits `creality_base`.
- `extruders/creality_k1c_extruder_0.def.json` - extruder 1, 0.4 mm nozzle, 1.75 mm filament.
- `variants/creality_k1c_0.4.inst.cfg` - 0.4 mm nozzle variant.
- `profiles/K1C PLA 0.20 Standard.curaprofile` - the tuned PLA 0.20 mm profile.

## Start G-code

```gcode
M140 S0
M104 S0
START_PRINT EXTRUDER_TEMP={material_print_temperature_layer_0} BED_TEMP={material_bed_temperature_layer_0}
```

Cura emits its own preheat before the start G-code; the first two lines cancel it so the stock
`START_PRINT` macro controls the full heat, home, wipe, probe and purge sequence. `END_PRINT` ends
the print. Pressure advance is left at whatever is configured in `printer.cfg`; the profile does
not override it.

## Profile values

- Layer height 0.20 mm (first layer 0.20 mm), line width 0.42 mm (inner wall 0.45 mm, first layer 110 %)
- Nozzle 225 C, bed 55 C first layer / 45 C after
- Flow 97 %, first layer 105 %
- Speeds: 150 mm/s print and walls, 100 mm/s top/bottom, 50 mm/s first layer, 500 mm/s travel
- Acceleration 8000 mm/s2 print, 3000 walls/top, 2000 top/bottom, 1000 first layer/skirt;
  jerk control off (Klipper `square_corner_velocity: 5.0` applies)
- Retraction 0.8 mm at 40 mm/s, 0.4 mm Z-hop; combing no outer surfaces
- 50 % grid infill, 2 walls, 4 top/bottom layers (0.8 mm), skirt, supports off
- Part fan 100 % from layer 2; bed 45/55 C
- Seam at sharpest corner

## Install

Use `profiles/tools/install_cura_profiles.py` from the repository root, or copy the three files
above into your Cura configuration folder (`%APPDATA%\cura\5.14` on Windows,
`~/Library/Application Support/Cura/5.14` on macOS, `~/.local/share/cura/5.14` on Linux) and
import the `.curaprofile` through **Preferences > Configure Cura > Profiles > Import**.

Then add a non-networked printer **Creality3D > Creality K1C**, choose 0.4 mm nozzle, Generic PLA,
and select **K1C PLA 0.20 Standard** (Quality: Custom).
