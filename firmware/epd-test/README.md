# epd-test: first light for the 9.7" e-paper

Drives the 9.7" Spectra 6 panel (HAT+ (E) driver board) from the
ESP32-S3-RLCD-4.2's expansion header and shows the rendered Dipsea map
(or six color bars with `SHOW_MAP 0`).

The e-paper driver files (`EPD_9in7e.*`, `DEV_Config.*`, `Debug.h`) are Waveshare's
ESP32-S3 example from github.com/waveshareteam/9.7inch_e-Paper_E with three changes:
the pins are remapped (below), logging goes to USB serial, and the busy-wait times out
after 90 s with a message instead of hanging forever.

## 1. Connect the panel to the HAT+

The panel's flat ribbon (FPC) goes into the connector on the HAT+ board.
1. Gently flip up the connector's latch (dark bar).
2. Slide the ribbon fully in, contacts toward the board's contacts (match the
   orientation in Waveshare's photos), straight, not angled.
3. Press the latch closed.
The ribbon is fragile: don't crease it, and handle the glass panel by its edges.

## 2. Wire the HAT+ to the RLCD header

The HAT+ uses its small **9-pin GH1.25 connector** and the cable that came with it.
Go by the **labels printed on the HAT+ next to the connector**, not by wire colors.
The RLCD's header is female, so if the cable ends in female sockets, use
male-to-male jumper wires between them.

| HAT+ signal | RLCD header pin | ESP32-S3 GPIO |
|---|---|---|
| VCC  | 1  | 3V3 |
| GND  | 3  | GND |
| PWR  | 5  | GPIO0 |
| DIN  | 7  | GPIO1 |
| CLK  | 9  | GPIO2 |
| CS   | 11 | GPIO3 |
| DC   | 13 | GPIO17 |
| RST  | 10 | GPIO43 (U0TXD) |
| BUSY | 12 | GPIO44 (U0RXD) |

RLCD header P1 (2×8), from the board schematic:

```
        odd row         even row
  1  3V3      ●  ●  VBUS (5V)   2   <- do NOT use pin 2
  3  GND      ●  ●  GND         4
  5  GPIO0    ●  ●  USB D-      6   <- do NOT use 6 / 8 (USB)
  7  GPIO1    ●  ●  USB D+      8
  9  GPIO2    ●  ●  GPIO43/TX   10
 11  GPIO3    ●  ●  GPIO44/RX   12
 13  GPIO17   ●  ●  I2C SDA     14
 15  GPIO18   ●  ●  I2C SCL     16  (GPIO18 = KEY button)
```

Before connecting VCC, find pin 1 (look for a "1", a square pad, or the silkscreen
labels on the board) and check with a multimeter: pin 1 to pin 3 should read ~3.3 V
with the board on USB.

Why these pins: the Waveshare example uses GPIO10–14/4/5, but on the RLCD board
those drive the RLCD itself, the I2C bus (RTC, sensor) and audio. PWR on GPIO0 is
safe at boot: on the HAT it's a 10 kΩ + 100 kΩ pull-down into a transistor,
which the board's boot pull-up overrides.

## 3. Arduino IDE setup

1. Boards Manager → **esp32 by Espressif Systems** → install **3.3.12**.
   (3.3.13 and 4.0.0 are less than 4 weeks old as of 2026-12-03; see the
   install-cooldown rule.)
2. Tools menu:
   - Board: **ESP32S3 Dev Module**
   - **USB CDC On Boot: Enabled** (required: RST and BUSY use the UART0 pins)
   - Flash Size: **16MB (128Mb)**
   - Partition Scheme: **16M Flash (3MB APP/9.9MB FATFS)**
   - PSRAM: **OPI PSRAM**
3. Open `epd-test/epd-test.ino`, plug the RLCD into USB-C, select its port, Upload.
   If upload doesn't start, hold **BOOT**, tap **PWR** (or replug USB), release BOOT,
   then upload again.
4. Open Serial Monitor at 115200.

## 4. What to expect

Serial output: `Init...`, `Sending...`, then the driver logs `Write PON`, `Write DRF`,
`Write POF`. Sending the image takes a while (the driver toggles pins in software),
then the panel **flashes through colors for ~30 s** and settles on the map.
After `Panel asleep and powered off`, unplug everything: the image stays.

## Troubleshooting

- **"BUSY stayed LOW for 90 s"**: BUSY or PWR not connected, VCC/GND missing, or the
  ribbon isn't seated.
- **Nothing on serial**: check "USB CDC On Boot: Enabled", then press the board's reset/PWR.
- **Image garbled or shifted**: CLK/DIN swapped, or DC/CS swapped.
- **Wrong colors**: try `SHOW_MAP 0`. Bars should read black, white, yellow, red,
  blue, green from left to right.
- **Board won't boot with the HAT attached**: unplug PWR (pin 5) and retry. If that
  fixes it, GPIO0 is being pulled low; tie PWR to 3V3 through a breadboard instead.

## Regenerating the map

```
cd renderer
uv run trailmap render ../content/dipsea/entry.json
uv run python tools/bin_to_header.py out/bay-area/dipsea/map.bin ../firmware/epd-test/map_dipsea.h MAP_DIPSEA
```
