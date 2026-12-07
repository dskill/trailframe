// First light for the 9.7" Spectra 6 e-paper on the ESP32-S3-RLCD-4.2.
// Wiring and Arduino IDE settings: see README.md in this folder.

#include "DEV_Config.h"
#include "EPD_9in7e.h"
#include "map_dipsea.h"

// 0 = six vertical color bars (tests wiring + all inks, no image data needed)
// 1 = the Dipsea Trail map produced by the renderer
#define SHOW_MAP 1

static void showColorBars() {
  const uint32_t rowBytes = EPD_9IN7E_WIDTH / 2;
  uint8_t *img = (uint8_t *)ps_malloc(EPD_9IN7E_IMAGE_BYTES);
  if (!img) img = (uint8_t *)malloc(EPD_9IN7E_IMAGE_BYTES);
  if (!img) {
    Serial.println("Out of memory for the frame buffer: set Tools > PSRAM to 'OPI PSRAM'");
    return;
  }
  const uint8_t inks[6] = {EPD_9IN7E_BLACK, EPD_9IN7E_WHITE, EPD_9IN7E_YELLOW,
                           EPD_9IN7E_RED,   EPD_9IN7E_BLUE,  EPD_9IN7E_GREEN};
  for (uint32_t y = 0; y < EPD_9IN7E_HEIGHT; y++) {
    for (uint32_t xb = 0; xb < rowBytes; xb++) {
      uint8_t c = inks[(xb * 2) * 6 / EPD_9IN7E_WIDTH];
      img[y * rowBytes + xb] = (c << 4) | c;
    }
  }
  EPD_9IN7E_Display(img);
  free(img);
}

void setup() {
  DEV_Module_Init();  // configures pins, powers the HAT (PWR high), starts USB serial
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 3000) delay(10);
  Serial.println("\n9.7in e-paper first light");

  Serial.println("Init...");
  EPD_9IN7E_Init();

  uint32_t t1 = millis();
#if SHOW_MAP
  Serial.println("Sending Dipsea map (~440 KB) and refreshing (~30 s of flashing)...");
  EPD_9IN7E_Display(MAP_DIPSEA);
#else
  Serial.println("Sending color bars and refreshing (~30 s of flashing)...");
  showColorBars();
#endif
  Serial.printf("Done in %lu ms\n", (unsigned long)(millis() - t1));

  EPD_9IN7E_Sleep();
  DEV_Module_Exit();  // PWR low: the image stays on the panel with zero power
  Serial.println("Panel asleep and powered off. Image should persist.");
}

void loop() {}
