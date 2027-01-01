# Creality K1C slicer profile

Ready-to-import Cura profile for the **Creality K1C** (0.4 mm nozzle, 220 x 220 x 250 mm bed):

- `cura/definitions/creality_k1c.def.json` - printer definition **Creality K1C**, inheriting
  Cura's `creality_base`; K1C limits and stock `START_PRINT` / `END_PRINT` macros.
- `cura/extruders/creality_k1c_extruder_0.def.json` - extruder 1 (0.4 mm nozzle, 1.75 mm filament).
- `cura/variants/creality_k1c_0.4.inst.cfg` - 0.4 mm nozzle variant container.
- `cura/profiles/K1C PLA 0.20 Standard.curaprofile` - PLA 0.20 mm profile: 225 C nozzle,
  45/55 C bed, 97 % flow (105 % first layer), 150 mm/s print speed, 8000/3000/2000/1000 mm/s2
  acceleration, 0.8 mm retraction at 40 mm/s with 0.4 mm Z-hop, 50 % grid infill, 2 walls,
  4 top/bottom layers, 100 % part fan from layer 2, skirt, supports off.
- `tools/install_cura_profiles.py` - optional helper that copies these files into Cura's user
  configuration directory (it never writes into Cura's installation directory).

The profile calls the stock `START_PRINT EXTRUDER_TEMP=... BED_TEMP=...` and `END_PRINT` macros and
does not set pressure advance; the value in `printer.cfg` applies.

## Status and validation

The profile settings were tuned and used for real prints from Cura 5.14.1 on a Creality K1C
running stock Creality firmware (and tried on a K1 SE). The printer definition and profile were
imported and sliced in Cura 5.14.1 (setting version 27), but **this profile has not yet been
printed on Datel OS itself**. Datel OS version intended: 1.9.0; test a small print first.

## License

The printer definition is derived from UltiMaker's for the K1 Max and is under the LGPL-3.0, like
Cura; the rest is under this repository's MIT license ([docs/LICENSES.md](../docs/LICENSES.md)).

## Install

Fastest: copy the three definition files into Cura's user configuration directory
(`definitions/`, `extruders/`, `variants/`) and import the `.curaprofile` via
**Preferences > Configure Cura > Profiles > Import**, then restart Cura and add the non-networked
printer **Creality3D > Creality K1C**, nozzle **0.4mm Nozzle**, material **Generic PLA**, quality
**K1C PLA 0.20 Standard**.

Or run:

```sh
python3 profiles/tools/install_cura_profiles.py
python3 profiles/tools/install_cura_profiles.py --dry-run
python3 profiles/tools/install_cura_profiles.py --cura-config-dir "/path/to/cura/5.14"
python3 profiles/tools/install_cura_profiles.py --uninstall
```

See [docs/SLICER-PROFILES.md](../docs/SLICER-PROFILES.md) and [cura/README.md](cura/README.md).
