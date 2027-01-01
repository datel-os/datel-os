# CFS (Creality Filament System) support

Status: **not implemented** (2026-12-27). Datel OS does not drive a CFS unit.
This note records what is known about the K1-series CFS kit, the community
protocol work and what is missing in Datel OS.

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
- Local Datel OS repository: kernel config, `k1os_kalico.cfg`, `docs/KALICO.md`.

## Missing pieces in Datel OS

1. **Kernel USB serial driver is missing.** The provided kernel configuration
   has `CONFIG_USB_SERIAL` disabled, so a CH340/CH341 adapter never appears as
   `/dev/ttyUSB*`. `CONFIG_USB_SERIAL_CH341` (and its dependencies) would need
   to be added to `meta-creality-k1/recipes-kernel/linux/files/k1c-extra.cfg`
   and the kernel/modules rebuilt. A CAN-based CFS-C would need SocketCAN
   support instead.
2. **zklippy does not load Python Klipper extras.** The community CFS/T0-T3
   implementations are Python Klipper extras (`creality_cfs.py`, AFC,
   SimpleAF). zklippy does not support `gcode_shell_command` or
   `save_variables`. Its source for each release is published as
   `datel-os-vX.Y.Z-zklippy-src.tar.gz` (see [LICENSES.md](LICENSES.md)).
3. **No CFS start hook.** Datel OS's `[gcode_macro T0]` is an empty single-tool
   shim, the stock `START_PRINT`/`gcode_macro.cfg` knows nothing about CFS
   preparation, and the Cura profile is single-material. A Moonraker/Mainsail
   start bypasses the Creality local service that would normally arm the box,
   feed the selected slot and prepare the cutter/purge.
4. **No CFS UI or management API.** There is no Datel OS component for slot
   status, RFID/material, remaining weight, load/unload, cutter cleaning,
   auto-refill or error recovery, nor any CFS panel in Mainsail or `datel-ui`.
5. **No CFS hardware to test on.** No CFS-equipped printer is available to the
   project; motor choreography must be validated on real hardware before it is
   released.
