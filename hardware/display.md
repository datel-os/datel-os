# K1 display: what the stock system does

Read from a backup of the stock system (`mmcblk0p7`, `/module_driver/`)
and from the printer on 28 Nov 2026. The board's panel reports `lcm_id=3`
(the bootloader passes it on the kernel command line).

## Panel

ST7701S, vendor "TJC", 480x800, 16 data lines wired (RGB565 from the DPU; the
panel itself is told `0x3a = 0x60`, 18 bit), set up over
a bit-banged 3-wire 9-bit SPI (bit 8 = 1 for data, 0 for a command).
Stock module: `lcd_st7701_9bit_spi_tjc_480_800.ko` (accepts only `lcm_id == 3`;
the others: gc9503cv 1, st7701 dc 9, pj 8, pj_lc 13, tjc_lc 11). Datel OS
drives 3 and, since 1.8.0, 1; its drivers are in datel-os/datel-linux.

| Signal | Pin | Linux GPIO |
|---|---|---|
| panel supply enable (**low = on**; stock `st7701_power_on` drives it 0) | PC21 | 85 |
| reset (low = reset) | PB29 | 61 |
| SPI CS | PA02 | 2 |
| SPI SCL | PC27 | 91 |
| SPI SDA (out) | PC28 | 92 |
| SPI SDO (in, ID read) | PB16 | 48 |
| RGB data | PB0..PB15 = d0..d15, PB24 pclk, PB25 vsync, PB26 hsync, PB27 de; function 1 (stock group `tft-lcd-pb-rgb565`, read live under stock) | 32..47, 56..59 |

Power-on (stock `st7701_power_on`): PB24-27 to GPIO, supply on (PC21 low), 180 ms, reset high 20 ms, low
20 ms, high 20 ms. Reads 0xda/0xdb/0xdc (ID) and 0xa1 first.

Mode (stock `lcdc_data`, a `fb_videomode`): 50 Hz, 480x800, hfp 10, hbp 10,
hsync 10, vfp 20, vbp 20, vsync 4, sync flags 3 (both active high).
Pixel clock = 510 x 844 x 50 = 21.5 MHz.

Init sequence (command: data bytes):

```
3a: 60
ff: 77 01 00 00 13
ef: 08
ff: 77 01 00 00 10
c0: 63 00
c1: 0a 0c
c2: 31 08
cc: 18
b0: 00 08 10 0e 11 07 08 08 08 25 04 12 0f 2c 30 1f
b1: 00 11 18 0c 10 05 07 09 08 24 04 11 10 2b 30 1f
ff: 77 01 00 00 11
b0: 4d
b1: 39
b2: 87
b3: 80
b5: 47
b7: 8a
b8: 20
b9: 10 13
c0: 09
c1: 78
c2: 78
d0: 88
  (100 ms)
e0: 00 00 02
e1: 04 00 00 00 05 00 00 00 00 20 20
e2: 00 00 00 00 00 00 00 00 00 00 00 00 00
e3: 00 00 33 00
e4: 22 00
e5: 04 34 aa aa 06 34 aa aa 00 00 00 00 00 00 00 00
e6: 00 00 33 00
e7: 22 00
e8: 05 34 aa aa 07 34 aa aa 00 00 00 00 00 00 00 00
eb: 02 00 40 40 00 00 00
ec: 00 00
ed: fa 45 0b ff ff ff ff ff ff ff ff ff ff b0 54 af
ef: 10 0d 04 08 3f 1f
ff: 77 01 00 00 13
e8: 00 0e
ff: 77 01 00 00 00
11
  (120 ms)
ff: 77 01 00 00 13
e8: 00 0c
  (10 ms)
e8: 00 00
ff: 77 01 00 00 00
29
```

## Backlight

`pwm_backlight.ko`: PWM0 on PC00, active high, 50 kHz, max 300;
backlight power on PC22 (high = on). The X2000 PWM block is at 0x134c0000
(SDK driver `pwm-ingenic-v2.c`); with PC00 as a plain GPIO driven high the
backlight runs at full brightness.

## Touch

GT911 (`gt9xx_touch.ko`) on I2C4 (PC25 SCL, PC26 SDA, 400 kHz), reset PA00,
interrupt PA03, 480x800, 2 points, no flip. The alternative `tlsc6x.ko` uses
the same pins.

## Controller

DPU at 0x13050000, IRQ 31 (stock DT has it disabled; the stock `soc_fb.ko`
module drives it). SDK source: NebulaOS-KE/NebulaOS-kernel at 1dbe8469,
`kernel/kernel-6.6/module_drivers/drivers/video/fbdev/ingenic/fb_stage/`.
Clock: `X2000_CLK_LCD` in our CGU driver.

## On the printer under Datel OS 0.10.0

The RTOS on the third core puts up the boot logo and leaves the panel set up
(stock loads its drivers with `lcd_is_inited=1`). On 28 Nov 2026, a day
after boot, PC21 read low; driving it high gave a lit panel without a
picture (backlight PC22 and PC00 were already high). PC21 also reads low
while the RTOS shows the logo: low is on. The stock GPIO snapshot's
"out hi" for lcd_power_en does not fit that and is not explained.

PB16 is the panel's SDO and PB22/PB23 are I2C2 (the EEPROM): the 18 and 24 bit
LCD pin groups must not be claimed.
