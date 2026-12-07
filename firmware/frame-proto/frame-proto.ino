// Frame prototype: 9.7" e-paper map + 4.2" RLCD caption, KEY button to browse.
//   short press  -> next map
//   long press   -> previous map (hold >= 1 s)
// The caption updates instantly; the e-paper then takes ~50 s, during which the
// caption shows an "Updating the frame" strip. Boot does not redraw the e-paper
// (it keeps its image with no power); the current map index lives in NVS.
// E-paper wiring and build settings: see ../epd-test/README.md.

#include <Preferences.h>

#include "DEV_Config.h"
#include "EPD_9in7e.h"
#include "display_bsp.h"
#include "maps.h"

static const int KEY_PIN = 18;  // KEY button: 10k pull-up, pressed = LOW
static const uint32_t LONG_PRESS_MS = 1000;
static const uint32_t DEBOUNCE_MS = 30;

// Onboard RLCD (ST7305): MOSI 12, SCK 11, DC 5, CS 40, RST 41, landscape 400x300.
DisplayPort rlcd(12, 11, 5, 40, 41, 400, 300);
Preferences prefs;
int current = 0;

// Copy a 1bpp row-major bitmap (MSB = left, 1 = white) into the RLCD buffer.
static void blit(const uint8_t *bits, int y0, int h) {
  const int rowBytes = CAPTION_W / 8;
  for (int y = 0; y < h; y++) {
    const uint8_t *row = bits + y * rowBytes;
    for (int x = 0; x < CAPTION_W; x++) {
      bool white = row[x >> 3] & (0x80 >> (x & 7));
      rlcd.RLCD_SetPixel(x, y0 + y, white ? ColorWhite : ColorBlack);
    }
  }
}

static void showCaption(int i, bool updating) {
  blit(MAPS[i].caption, 0, CAPTION_H);
  if (updating) blit(STATUS_UPDATING, CAPTION_H - STATUS_H, STATUS_H);
  rlcd.RLCD_Display();
}

static void showMap(int i) {
  Serial.printf("Showing map %d/%d: %s\n", i + 1, MAP_COUNT, MAPS[i].title);
  showCaption(i, true);
  uint32_t t0 = millis();
  digitalWrite(EPD_PWR_PIN, HIGH);
  digitalWrite(EPD_RST_PIN, HIGH);
  delay(20);
  EPD_9IN7E_Init();
  EPD_9IN7E_Display(MAPS[i].data);
  EPD_9IN7E_Sleep();
  DEV_Module_Exit();  // PWR low; image persists
  showCaption(i, false);
  Serial.printf("Done in %lu ms\n", (unsigned long)(millis() - t0));
}

void setup() {
  DEV_Module_Init();
  DEV_Module_Exit();  // keep the e-paper unpowered until needed
  pinMode(KEY_PIN, INPUT_PULLUP);

  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 2000) delay(10);

  prefs.begin("frame", false);
  current = prefs.getInt("map", 0);
  if (current < 0 || current >= MAP_COUNT) current = 0;

  rlcd.RLCD_Init();
  showCaption(current, false);
  Serial.printf("\nFrame prototype: %d maps, showing #%d (%s)\n", MAP_COUNT, current + 1, MAPS[current].title);
}

void loop() {
  if (digitalRead(KEY_PIN) == HIGH) {
    delay(10);
    return;
  }
  delay(DEBOUNCE_MS);
  if (digitalRead(KEY_PIN) == HIGH) return;  // bounce

  uint32_t pressed = millis();
  while (digitalRead(KEY_PIN) == LOW) delay(5);
  int step = (millis() - pressed) >= LONG_PRESS_MS ? -1 : 1;

  current = (current + step + MAP_COUNT) % MAP_COUNT;
  prefs.putInt("map", current);
  showMap(current);

  while (digitalRead(KEY_PIN) == LOW) delay(5);  // ignore presses during refresh
}
