# CFS (Creality Filament System) support

Status (2 January 2027): **written and simulated, off, never run on a printer with a CFS.** zklippy's `[cfs]` module and the macros below change the filament in a print with one box of the K1 upgrade kit. The project has no CFS. If you have one and want to try it, follow the steps below with a hand at the power switch.

It needs a system whose kernel has the CH341 driver and whose zklippy has `[cfs]`. Releases up to 2.2.0 have neither.

## Switching it on

Nothing on the printer names the CFS until the box is plugged in.

1. Fit the kit as Creality says, connect the box and switch it on. The touch screen says that a CFS is connected.
2. **Settings, Printer, CFS**: turn it on. Klipper restarts. If it does not start with the CFS, it is turned off again by itself and the error is shown.
3. **Filament** on the screen now shows the four slots, and Mainsail's dashboard has a panel **CFS**. Up to here nothing has moved. If it says that the box does not answer, stop here.
4. Check the places. Home, send `G1 Z30 F600`, then move slowly (`F600`) to each of them in `/usr/share/k1os/cfs_k1.cfg` (`cfs_max.cfg`), always first to Y `safe_y`, then along X, then back in Y. At `cut_x` the cutter's lever stands in front of its pin, and the blade meets the filament at `cut_y`. At `purge_x`, `purge_y` the nozzle is over the chute.
5. The cut ends at `cut_y` + `cut_press`: Y 227 on a K1, Y 307 on a K1 Max. The stock limits are 226 (K1), 227 (K1C, K1 SE) and 306 (K1 Max), and every change is refused when the limit is lower. Only when the toolhead gets there by hand without touching anything, add after the include:

   ```
   [stepper_y]
   position_max: 227.5
   ```

   SimpleAF uses 227.5, and 307.5 on a K1 Max.
6. Put your own places into `printer.cfg` after the include, for example `[gcode_macro _CFS_VARS]` with `variable_cut_x: 41.5`.
7. With an empty toolhead touch slot A and load it, then slot B, then unload. Watch the cut and the chute. Only then print.

If the kit has the cutter's switch, add `[cfs]` with `cutter_pin: nozzle_mcu:PA8`. A cut that did not happen is then noticed before the filament is pulled back. The pin is SimpleAF's and is not checked.

A system without the CFS in the other slot does not start with these own `[cfs]` and `[gcode_macro _CFS_VARS]` sections: put a `#` before them first.

To switch it off, use the same switch, and take your own `[cfs]` and `_CFS_VARS` sections out before.

### Without the screen

The switch writes one line at the end of `printer.cfg`, before the `#*#` block: `[include /usr/share/k1os/cfs_k1*.cfg]`, on a K1 Max `cfs_max*.cfg`. The `*` lets an older system in the other slot start without the file. Over HTTP it is Moonraker's `/server/k1os/cfs` (GET), `/server/k1os/cfs/enable` and `/server/k1os/cfs/disable` (POST), from `k1os_cfs.py`.

The box is found by its USB adapter, `usb-1a86_USB_Serial-if00-port0`. Other devices have the same CH340 chip. One that the printer's configuration names already is not taken for a CFS, any other brings up the switch, and nothing more.

## What it does

* In the slicer set up four filaments. `T0` to `T3` are the slots A to D. `CFS_MAP TOOL=1 SLOT=2` takes T1 from slot C until the next restart.
* The first filament is loaded before the purge line. `START_PRINT` is not changed for this, and neither Creality's service nor `BOX_START_PRINT` is needed.
* A change lowers the bed to at least 30 mm, cuts, pulls the old filament back, loads the new one, pushes 70 mm down the chute and wipes. `T1 PURGE=40` pushes less.
* A change that fails pauses the print and says why. **Resume** tries it again.
* When a spool ends, the print goes on with what is in the tube and pauses when the toolhead's sensor opens. Put a new spool in, or choose another slot for the tool, and resume.
* A slot can have another one as its refill. Then the print pauses, loads that one and goes on by itself. Nobody compares material and colour: that is up to you.
* While the CFS is on, the sensor behind the printer is switched off.

## Spools and their tags

* Creality's spools have an RFID tag with material, colour and weight. It is read when a spool comes in, and with **Read the tag** in the slot's sheet on the screen.
* The box turns the spool for that, for over a minute when there is no tag. So it is done only without a print and with nothing in the nozzle. A spool that comes in meanwhile is read later.
* Without a tag choose material and colour on the screen or in Mainsail. That stays until you change it; what a tag said goes with its spool.
* 66 material codes are known. Another one is reported in the console with its number, please send it to us.
* The weight is that of a new spool, nobody counts it down. Spoolman does, when `[spoolman]` is set up in Moonraker and the slot has a spool from there.
* All of it is in `/usr/data/k1os/cfs.json`. `read_tags: False` in an own `[cfs]` section turns the reading at the insertion off.

The tag's layout comes from AFC-Klipper-Add-On, whose authors have read one real tag. Here it was read from a simulated box only.

## Screen and Mainsail

| | Touch screen | Mainsail |
|---|---|---|
| Spools in their colours, the loaded one | Filament | panel CFS |
| Load, unload | the slot's sheet | arrows under the spool |
| Material and colour | the slot's sheet | click the spool |
| Tool to slot | the slot's sheet | button over the spool, and the dialog that starts a print, by colour with one click |
| Refill | the slot's sheet | the infinity sign |
| Read a tag again | the slot's sheet | `CFS_READ_TAG SLOT=0` in the console |
| What a change does | Filament, Home | line over the spools |

Mainsail's panel is the one it has for AFC filament changers. zklippy's `[cfs]` answers under AFC's names, and the image gives the panel the title CFS (`patch-cfs-panel.py`). Without a CFS turned on the printer has none of these names, and Mainsail shows nothing.

Not there: more than one box, and counting what is left on a spool.

The module is described in zklippy's `docs/CFS.md`.

## Print-start integration

On rooted stock CFS firmware, a print started from the Creality app or the
printer screen runs a CFS preparation sequence; a print started directly from
Moonraker/Mainsail does not, and fails. Stock firmware sends `BOX_START_PRINT`
and `BOX_START_PRINT_EXTRUDE_MATERIAL START_PRINT=8` through a local Creality
service/macro path before the purge. This is a print-start integration gap
before it is a motor-control problem.

## K1-series CFS hardware

The K1-series CFS upgrade kit is a 4-slot filament box with its own feeder
motors, a buffer, a filament sensor/cutter path and RFID/consumption tracking.
It connects through a USB-to-RS485 adapter based on the CH340/CH341 chip
(230400 baud, 8N1), typically enumerating as `/dev/ttyUSB0` or
`/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0`. The 6-pin connection
carries RS485 A/B, 24 V, GND and a buffer switch GPIO. Cutter/buffer and nozzle
purge-bucket arrangements vary between kits; cutter/nozzle-touch coordinates
differ per printer installation.

Newer CFS-C/K2 hardware uses a CAN/SocketCAN link (1 Mbit) rather than the K1
kit's USB-RS485 link. The protocol and driver are different; identify the exact
kit, firmware and bus before writing a driver. Known stock versions seen in the
field include K1-series CFS firmware 2.3.5.34 and CFS firmware 1.1.0.27.

## Known K1 RS485 protocol (community reverse engineering)

Frame format:

```text
[0xF7] [ADDR] [LEN] [STATUS] [FUNC] [DATA ...] [CRC8]
```

- `LEN = len(DATA) + 3`
- CRC-8 polynomial `0x07`, initial value `0`, computed over `LEN` through `DATA`
- Controller addresses `0x01`-`0x04`; slots A-D are bitmasks `0x01`, `0x02`,
  `0x04`, `0x08` on a controller
- Auto-addressing uses `0xA0`-`0xA3`; the box can take ~9.5 s to wake

Observed function codes:

| Function | Purpose / notes |
|---|---|
| `0x02` | RFID / material information |
| `0x03` | Remaining filament |
| `0x04` | Set box mode: feed (`[00][01]`), print lock (`[slot][00]`) |
| `0x05` | Buffer state |
| `0x08` | Hardware status |
| `0x0A` | Box state (e.g. byte 3 `0x02` = print-locked) |
| `0x0D` | Preload arm/disarm (`[0x0f][0x00]` / `[0x0f][0x01]`) |
| `0x0E` | Measuring wheel value (big-endian float) |
| `0x0F` | Feeder engage/release (the K1 CAN build has used `0x07` here; verify against captures) |
| `0x10` | Extrude process `[slot][stage_hi][stage_lo]`: `00/00` init, `04/00` engage, `05/00` sensor-gated push, `06/00` settle, `07/03` finalize |
| `0x11` | Retrude: START `[slot][00]`, retract `G1 E-15 F360`, then FINISH `[slot][01]` |
| `0x14`, `0xF0` | Version / serial |

Safety notes from the community implementations:

- The CFS motor path can bypass Klipper's cold-extrude protection. Require a
  proven melt temperature (>=170 C minimum, typically ~220 C for the
  material/profile) before any feed, retrude, flush or cut; never let a macro
  cold-extrude.
- Do not hard-code cutter/wipe coordinates from someone else's printer; make
  them configurable and calibrate per printer/purge-bucket geometry.
- Staged extrude/retrude operations need timeouts, buffer/sensor feedback,
  latched-error clearing and recovery for a power cut or jam.

## References

All external; verify against your own hardware.

- `tomaspakosta/k1c-cfs-klipper` - GPL-3.0 protocol client validated on a real
  K1C: discovery, status, RFID, extrude/retrude and all four slots; draft
  Klipper extra, cut/toolchange/flush/T0-T3 macros and cutter-lever position
  helper.
- `gitstonelabs/creality-cfs-klipper` - GPL-3.0 beta mainline Klipper extra
  with nonblocking serial choreography (init/status/extrude/retrude/cut/flush,
  macros); CH341 confirmed; notes K1/K1C opcode differences and CAN caveats.
- `100000miko-design/K1series-CFS-Klipper` - K1-series setup guide with
  Mainsail and Orca.
- `HimAndRobot/creality-cfs-mainsail-integration` and
  `sandman21vs/creality-cfs-panel` - Mainsail/CFS panels; the latter documents
  Creality WebSocket port 9999 controls for feed/retract/auto-refill/box config.
- `grant0013/K2-OpenKlipper` (`k2_cfs.py`) - different CAN/SocketCAN protocol
  for K2/CFS-C; do not reuse it for the K1 RS485 kit.
- `pellcorp/SimpleAF` - experimental CFS/AFC support in Python Klipper/AFC.
- Creality's Hi/Klipper firmware sources and the stock `Creality-K1-CFS-KAMP`
  notes - required start order (`BOX_START_PRINT` plus
  `BOX_START_PRINT_EXTRUDE_MATERIAL START_PRINT=8` before purge).
- In this repository: `k1os_kalico.cfg` and [KALICO.md](KALICO.md).

## What nobody has checked

1. **Everything on a real box.** The simulated one is a model made from the notes linked above. Its answers and times are not recordings.
2. **The places** of the cutter, the chute and the wiper are SimpleAF's. Kits differ.
3. **The cutter's switch** on `nozzle_mcu:PA8`, and which way it reads.
4. **The end of a spool:** whether the extruder pulls the last metre or so through the tube and the buffer by itself.
5. **The CH341 driver** on the K1: the kernel's configuration has it, no printer has started with it. Neither has udev been seen to make the `by-id` name there.
