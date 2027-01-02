# Creality K1 On-Board Buzzer Hardware (CR4CU220812S11/S12)

Notes on the on-board piezo buzzer on the Creality K1, verified empirically on the reference printer (mainboard CR4CU220812S11) and compared against stock firmware 1.3.3.46 (`k1-stock.dts`, `stock-gpio-live.txt`, `/module_driver/soc_icodec.sh`).

## Hardware

- **Component:** Active DC piezo buzzer (internal fixed-frequency oscillator).
- **Control line:** `PC20` (`<&gpc 20 GPIO_ACTIVE_HIGH>`, stock `gpio-84 (spk_gpio1) out lo` at idle).
  - `PC20 = HIGH`: buzzer sounds at its fixed resonant frequency.
  - `PC20 = LOW`: silent.

## Why Stock Firmware Loaded ALSA Modules

Stock firmware 1.3.3.46 loads Ingenic's SDK audio modules (`soc_aic.ko`, `soc_audio_dma.ko`, `soc_icodec.ko speaker_gpio1=PC20 ...`, `x2000_icodec_sound_card.ko`). Empirical testing with a full X2000 Audio System v2 + Innosilicon internal codec ALSA driver proved that **no analog speaker is wired to the X2000's internal DAC (`HPOUTL`)**:

1. Holding `PC20` high at boot with the audio block, BAIC0, and internal DAC completely powered off produces the constant buzzer tone.
2. Playing a continuous 2 s PCM stream alternating 500 Hz, digital silence (`0x0000`), 2000 Hz, and digital silence produces one uninterrupted constant tone for the full 2 s.
3. Playing digital silence with the internal DAC digitally muted (`vol = 0`) and `PC20` high produces the exact same constant tone.

On stock firmware, `aplay <file>` only works because `soc_icodec.ko` asserts `speaker_gpio1` (`PC20`) for the duration of the playback stream and deasserts it on close.

## Datel OS Driver

Datel OS drives `PC20` directly with upstream Linux's `gpio-leds` driver (`CONFIG_LEDS_GPIO=y`) inside the `leds` device tree node in `creality-k1.dts`:

```dts
buzzer {
	label = "buzzer";
	gpios = <&gpc 20 GPIO_ACTIVE_HIGH>;
	default-state = "off";
};
```

Using `gpio-leds` (`/sys/class/leds/buzzer/brightness`) instead of `gpio-beeper` avoids registering an extra `/dev/input/event*` device ahead of the I2C Goodix touchscreen (the screen program takes the first touch device it finds). `default-state = "off"` guarantees `PC20` starts low at boot, and latency is under 1 ms (vs. ~590 ms for the unused DAC precharge ramp).
