# On-Board Buzzer

Datel OS drives the Creality K1's on-board active piezo buzzer (`PC20`) through Linux's `gpio-leds` driver (`/sys/class/leds/buzzer/brightness`). Because the K1 mainboard uses a fixed-pitch DC buzzer rather than an analog speaker, notifications use distinct beep rhythms.

The buzzer line is held low at boot (`default-state = "off"`).

## Automatic Print Notifications

Moonraker's `k1os_buzzer` component watches `print_stats.state` and plays a pattern automatically on transitions out of `printing` (no changes to your `PRINT_END` or slicer macros required):

| Event | Pattern | Rhythm |
|---|---|---|
| Print finished (`printing` -> `complete`) | `done` | Two tones (180 ms, pause 120 ms, 350 ms) |
| Print error (`printing` -> `error`) | `error` | Three short beeps (100 ms each, 80 ms pauses) |

To disable automatic notifications and macros, add the following to your `moonraker.conf`:

```ini
[k1os_buzzer]
enabled: false
```

## Klipper Macros

The macros are in `/usr/share/k1os/buzzer.cfg`. A printer whose Klipper configuration is made by this version or a later one includes it from `k1os_kalico.cfg` by itself. The configuration is written once, on the first start of Datel OS, so a printer that ran an earlier version needs the line once, in `k1os_kalico.cfg` next to the `slot.cfg` include, followed by `FIRMWARE_RESTART`:

```ini
[include /usr/share/k1os/buzzer.cfg]
```

The automatic notifications below do not need it; they come from Moonraker.

The macros:

- `M300 [P<ms>]` — single beep of `P` milliseconds (default `200`, clamped to `20..5000` ms). The `S` pitch parameter is accepted for G-code compatibility and ignored because the buzzer has a fixed pitch.
- `BEEP [DURATION=<ms>]` — short beep (default `100` ms).
- `BUZZER_DONE` — plays the `done` pattern.
- `BUZZER_ERROR` — plays the `error` pattern.
- `BUZZER_ATTENTION` — plays two short beeps (`attention`).

## Command Line (SSH)

```sh
k1os-beep                   # single 100 ms beep
k1os-beep done              # print-finished rhythm
k1os-beep error             # error rhythm
k1os-beep attention         # two short beeps
k1os-beep --ms 250          # custom single beep duration (ms)
k1os-beep --pattern 80,80,200   # custom on,off,on,... durations (ms)
```
