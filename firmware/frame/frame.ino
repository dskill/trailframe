// Trail frame firmware.
//
// Back panel (RLCD) + KEY button (short press = next item, long press = select):
//   Home    battery %, the map on the frame, active collection, Wi-Fi state.
//           Any press opens the menu.
//   Menu    Browse maps / Collection / Map change / Wi-Fi on-off / Info / Back
//   Browse  one map at a time (name, description, stats); long press puts it on
//           the e-paper (~50 s). The last entry goes back.
//   The panel returns to Home after 30 s without a press.
//
// Maps live on the microSD card: /frame/maps/<collection>/<slug>/
//   map.bin (panel-native 1120x784, 4bpp codes; the renderer draws portrait 784x1120 and rotates), meta.json, thumb.png (optional, MCP previews)
//
// Wi-Fi session: joins the network in secrets.h as trailframe.local; turns itself
// off after 20 idle minutes. HTTP (pairing code via ?code=NNNN or X-Pair-Code,
// except /status):
//   GET    /status                     JSON
//   POST   /mcp                        MCP server (streamable HTTP, JSON responses)
//   POST   /show?id=<collection/slug>  show a map
//   POST   /maps?id=<collection/slug>  multipart upload: map.bin meta.json [thumb.png caption.bin]
//   DELETE /maps?id=<collection/slug>  delete a map
//   GET    /thumb?id=<collection/slug> the map's thumb.png
//   POST   /update                     multipart firmware upload (field "firmware")
//
// OTA safety: after an update the new build must rejoin Wi-Fi within 60 s or the
// bootloader rolls back to the previous one.
//
// Power: with Wi-Fi off and the panel back on Home for 30 s, the board deep-sleeps
// (the back panel keeps its image). KEY wakes it straight into the menu; a timer
// wakes it hourly to log the battery and, from 6 am local time, put the next map of
// the active collection on the e-paper once a day. The clock is set by NTP during
// Wi-Fi sessions and survives deep sleep, not power loss. It stays awake while
// plugged into a computer (USB serial), so flashing and logs still work.
// Power log: /frame/power.csv on the SD card (GET /log, MCP power_log).
// E-paper wiring and build settings: see ../epd-test/README.md.

#include <Adafruit_GFX.h>
#include <ArduinoJson.h>
#include <ESPmDNS.h>
#include <Fonts/FreeSans12pt7b.h>
#include <Fonts/FreeSans9pt7b.h>
#include <Fonts/FreeSansBold12pt7b.h>
#include <Fonts/FreeSansBold18pt7b.h>
#include <Fonts/FreeSansBold9pt7b.h>
#include <Preferences.h>
#include <SD_MMC.h>
#include <Update.h>
#include <WebServer.h>
#include <WiFi.h>
#include <Wire.h>
#include <driver/gpio.h>
#include <esp_ota_ops.h>
#include <esp_sleep.h>
#include <sys/time.h>
#include <time.h>
#include <mbedtls/base64.h>

#include <algorithm>
#include <vector>

#include "DEV_Config.h"
#include "EPD_9in7e.h"
#include "display_bsp.h"
#include "secrets.h"

#define FW_VERSION "0.7.1"

static const char *HOSTNAME = "trailframe";
static const char *MAP_ROOT = "/frame/maps";
static const uint32_t SESSION_IDLE_MS = 20UL * 60 * 1000;
static const uint32_t CONNECT_TIMEOUT_MS = 20000;
static const uint32_t FAILED_SHOW_MS = 8000;
static const uint32_t LONG_PRESS_MS = 700;
static const uint32_t UI_IDLE_MS = 30000;
static const uint32_t VERIFY_DEADLINE_MS = 60000;
static const uint32_t SLEEP_AFTER_MS = 30000;          // idle on Home with Wi-Fi off
static const uint32_t WAKE_INTERVAL_S = 3600;          // timer wake: log + daily map
static const uint32_t AWAKE_LOG_MS = 10UL * 60 * 1000; // log interval while kept awake
static const int ROTATE_HOUR = 6;                      // local time of the daily map change
static const char *TZ_INFO = "PST8PDT,M3.2.0,M11.1.0";
static const char *LOG_PATH = "/frame/power.csv";
static const size_t LOG_MAX_BYTES = 512 * 1024;  // then rotated to power.old.csv
static const int KEY_PIN = 18;     // 10k pull-up, pressed = LOW
static const int BAT_ADC_PIN = 4;  // battery through 200k/100k divider
static const size_t MAP_BYTES = 1120 * 784 / 2;
static const int W = 400, H = 300, BAR_H = 26;

// Canvas colors: 1 = white paper, 0 = black ink.
static const uint16_t PAPER = 1, INK = 0;

DisplayPort rlcd(12, 11, 5, 40, 41, 400, 300);  // MOSI, SCK, DC, CS, RST
GFXcanvas1 canvas(W, H);
WebServer server(80);
Preferences prefs;


// Big JSON documents (MCP responses with images) live in PSRAM, not internal RAM.
struct SpiRamAllocator : ArduinoJson::Allocator {
  void *allocate(size_t n) override { return heap_caps_malloc(n, MALLOC_CAP_SPIRAM); }
  void deallocate(void *p) override { heap_caps_free(p); }
  void *reallocate(void *p, size_t n) override { return heap_caps_realloc(p, n, MALLOC_CAP_SPIRAM); }
  static Allocator *instance() {
    static SpiRamAllocator a;
    return &a;
  }
};

struct MapInfo {
  String id, collection, title, subtitle, activity;
  float distanceM = 0, gainM = 0;
  int days = 0;
  bool loop = false;
};

// ------------------------------------------------------------------ sleep current
// Things that can draw current while the ESP32 deep-sleeps, each a bit of pref "lp"
// (all on by default; POST /settings?lp=N to A/B them):
//   HAT:   hold the e-paper PWR (GPIO0) and signal pins LOW. Unheld, GPIO0's own
//          pull-up can fight the HAT's weak pull-down and leave the HAT powered.
//   AMP:   speaker amp enable (GPIO46) LOW, awake and asleep.
//   CODEC: ES8311 + ES7210 audio codecs powered down, SHTC3 sensor asleep (I2C).
//   SD:    defined levels on the SD lines instead of floating.
static const uint8_t LP_HAT = 1, LP_AMP = 2, LP_CODEC = 4, LP_SD = 8, LP_ALL = 15;
static const int PA_PIN = 46, I2C_SDA = 13, I2C_SCL = 14;
static const int SD_CLK = 38, SD_CMD = 21, SD_D0 = 39;
static const int EPD_OUT_PINS[] = {EPD_PWR_PIN, EPD_RST_PIN, EPD_CS_PIN, EPD_DC_PIN, EPD_SCK_PIN, EPD_MOSI_PIN};
static const int HELD_PINS[] = {EPD_PWR_PIN, EPD_RST_PIN, EPD_CS_PIN, EPD_DC_PIN, EPD_SCK_PIN, EPD_MOSI_PIN,
                                PA_PIN, SD_CLK, SD_CMD, SD_D0, 40, 41};

static uint8_t lpMask() { return prefs.getUChar("lp", LP_ALL); }

static bool i2cWrite(uint8_t addr, uint8_t reg, uint8_t v) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  Wire.write(v);
  return Wire.endTransmission() == 0;
}

// Run at every boot (cheap; the codecs keep this state while the 3V3 rail stays up).
// Returns a short report for the log, plus an I2C scan when asked.
static String quietPeripherals(bool scan) {
  uint8_t lp = lpMask();
  String r = "lp=" + String(lp);
  if (lp & LP_AMP) {
    pinMode(PA_PIN, OUTPUT);
    digitalWrite(PA_PIN, LOW);
  }
  if (!(lp & LP_CODEC) && !scan) return r;
  Wire.begin(I2C_SDA, I2C_SCL, 100000);
  if (scan) {
    r += " i2c=";
    for (uint8_t a = 0x08; a < 0x78; a++) {
      Wire.beginTransmission(a);
      if (Wire.endTransmission() == 0) r += String(a, HEX) + ",";
    }
  }
  if (lp & LP_CODEC) {
    // Suspend sequences from Espressif's esp_codec_dev drivers (es8311_suspend, es7210_stop)
    static const uint8_t ES8311[][2] = {{0x32, 0x00}, {0x17, 0x00}, {0x0E, 0xFF}, {0x12, 0x02}, {0x14, 0x00},
                                        {0x0D, 0xFA}, {0x15, 0x00}, {0x02, 0x10}, {0x00, 0x00}, {0x00, 0x1F},
                                        {0x01, 0x30}, {0x01, 0x00}, {0x45, 0x00}, {0x0D, 0xFC}, {0x02, 0x00}};
    static const uint8_t ES7210[][2] = {{0x47, 0xFF}, {0x48, 0xFF}, {0x49, 0xFF}, {0x4A, 0xFF}, {0x4B, 0xFF},
                                        {0x4C, 0xFF}, {0x40, 0xC0}, {0x01, 0x7F}, {0x06, 0x07}};
    bool a = true, b = true;
    for (auto &w : ES8311) a &= i2cWrite(0x18, w[0], w[1]);
    for (auto &w : ES7210) b &= i2cWrite(0x40, w[0], w[1]);
    Wire.beginTransmission(0x70);  // SHTC3 sleep command 0xB098
    Wire.write(0xB0);
    Wire.write(0x98);
    bool c = Wire.endTransmission() == 0;
    r += String(" es8311=") + (a ? "off" : "fail") + " es7210=" + (b ? "off" : "fail") + " shtc3=" + (c ? "sleep" : "fail");
  }
  Wire.end();
  return r;
}

// Just before deep sleep: put the pins in their low-power states and hold them.
static void holdPinsForSleep() {
  uint8_t lp = lpMask();
  if (lp & LP_HAT) {
    for (int p : EPD_OUT_PINS) {
      pinMode(p, OUTPUT);
      digitalWrite(p, LOW);
      gpio_hold_en((gpio_num_t)p);
    }
  }
  if (lp & LP_AMP) gpio_hold_en((gpio_num_t)PA_PIN);  // already driven LOW at boot
  if (lp & LP_SD) {
    pinMode(SD_CLK, OUTPUT);
    digitalWrite(SD_CLK, LOW);
    pinMode(SD_CMD, INPUT_PULLUP);
    pinMode(SD_D0, INPUT_PULLUP);
    for (int p : {SD_CLK, SD_CMD, SD_D0}) gpio_hold_en((gpio_num_t)p);
  }
}
std::vector<MapInfo> library;
std::vector<String> collections;  // distinct collection ids, sorted
String activeCollection;          // "" = all
bool sdOk = false;
uint8_t *mapBuf = nullptr;  // e-paper image, PSRAM

enum class Net { Off, Connecting, On, Failed };
Net net = Net::Off;
uint32_t netStarted = 0, lastActivity = 0, failedAt = 0, lastDraw = 0;
char pairCode[5] = "0000";
String failReason;
int current = -1;      // library index on the e-paper (-1 = unknown)
int pendingShow = -1;  // library index to show after the current request finishes
bool validated = false, verifyingUpdate = false;

enum class Screen { Home, Menu, Browse, Collection, Interval, Info };
Screen screen = Screen::Home;
int menuPos = 0, browsePos = 0, collectionPos = 0, intervalPos = 0;
uint32_t lastPress = 0;
String flash;  // one-line notice on Home (e.g. "Couldn't read map")

// How often the e-paper map changes. "daily" changes at ROTATE_HOUR; the others on
// the clock's interval boundaries (and wake that often). Short ones are for testing.
struct RotateOption {
  const char *key, *label;
  uint32_t seconds;  // 0 = daily
};
static const RotateOption ROTATE_OPTIONS[] = {
    {"daily", "Daily (6 am)", 0},
    {"hourly", "Every hour", 3600},
    {"10min", "Every 10 min (test)", 600},
    {"5min", "Every 5 min (test)", 300},
};
static const int ROTATE_COUNT = 4;

// Kept in RTC memory across deep sleep (reset by power loss).
RTC_DATA_ATTR uint32_t bootCount = 0;
RTC_DATA_ATTR uint32_t prevAwakeMs = 0;  // how long the previous wake lasted
RTC_DATA_ATTR uint32_t sleepCount = 0;
const char *wakeName = "power-on";
uint32_t lastLog = 0;

// Arduino core hook: we confirm new firmware ourselves (see loop()).
extern "C" bool verifyRollbackLater() { return true; }

// ------------------------------------------------------------------ battery

static float batteryVolts() {
  uint32_t mv = 0;
  for (int i = 0; i < 16; i++) mv += analogReadMilliVolts(BAT_ADC_PIN);
  return mv / 16 * 3 / 1000.0f;
}

// Typical Li-ion resting curve; good to ~10%.
static int batteryPercent(float v) {
  static const float V[] = {3.30, 3.50, 3.60, 3.70, 3.75, 3.80, 3.85, 3.90, 4.00, 4.10, 4.20};
  static const int P[] = {0, 5, 10, 20, 30, 40, 50, 60, 75, 90, 100};
  if (v <= V[0]) return 0;
  for (int i = 1; i < 11; i++) {
    if (v <= V[i]) return P[i - 1] + (P[i] - P[i - 1]) * (v - V[i - 1]) / (V[i] - V[i - 1]);
  }
  return 100;
}

// ------------------------------------------------------------------ clock + power log

static bool clockSet() { return time(nullptr) > 1700000000; }  // after Nov 2023

static String localTimeStr() {
  if (!clockSet()) return "";
  time_t t = time(nullptr);
  struct tm lt;
  localtime_r(&t, &lt);
  char b[24];
  strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &lt);
  return b;
}

// A computer is attached over USB (SOF frames seen recently). The raw check can
// flap false for a few ms on a healthy link, so it must stay false for 3 s.
static uint32_t lastUsbSeen = 0;
static void logEvent(const char *event, const String &detail = "");

static int rotateIndex() {
  String k = prefs.getString("rotate", "daily");
  for (int i = 0; i < ROTATE_COUNT; i++)
    if (k == ROTATE_OPTIONS[i].key) return i;
  return 0;
}

static void setRotate(int i) {
  prefs.putString("rotate", ROTATE_OPTIONS[i].key);
  prefs.remove("rotday");  // short intervals: next change right away
  logEvent("setting", String("rotate=") + ROTATE_OPTIONS[i].key);
}

static bool usbHost() {
  if (Serial.isPlugged()) lastUsbSeen = millis() | 1;
  return lastUsbSeen && millis() - lastUsbSeen < 3000;
}

// One CSV line per event: local time, seconds since boot, boot #, event, battery
// mV, %, USB attached, detail. Readings during Wi-Fi or a refresh are under load.
static void logEvent(const char *event, const String &detail) {
  if (!sdOk) return;
  if (SD_MMC.exists(LOG_PATH)) {
    File chk = SD_MMC.open(LOG_PATH);
    size_t sz = chk ? chk.size() : 0;
    if (chk) chk.close();
    if (sz > LOG_MAX_BYTES) {
      SD_MMC.remove("/frame/power.old.csv");
      SD_MMC.rename(LOG_PATH, "/frame/power.old.csv");
    }
  }
  bool fresh = !SD_MMC.exists(LOG_PATH);
  File f = SD_MMC.open(LOG_PATH, FILE_APPEND);
  if (!f) return;
  if (fresh) f.println("time,uptime_s,boot,event,battery_mv,battery_pct,usb,detail");
  float v = batteryVolts();
  f.printf("%s,%lu,%lu,%s,%d,%d,%d,%s\n", localTimeStr().c_str(), (unsigned long)(millis() / 1000), (unsigned long)bootCount,
           event, (int)lroundf(v * 1000), batteryPercent(v), usbHost() ? 1 : 0, detail.c_str());
  f.close();
  lastLog = millis();
}

static String logTail(int lines) {
  File f = SD_MMC.open(LOG_PATH);
  if (!f) return "no power log yet\n";
  size_t sz = f.size();
  size_t start = sz > (size_t)lines * 90 ? sz - (size_t)lines * 90 : 0;  // ~90 bytes per line
  f.seek(start);
  String out = f.readString();
  f.close();
  if (start > 0) out = out.substring(out.indexOf('\n') + 1);  // drop the partial first line
  return "time,uptime_s,boot,event,battery_mv,battery_pct,usb,detail\n" + (start > 0 ? out : out.substring(out.indexOf('\n') + 1));
}

// ------------------------------------------------------------------ drawing helpers

static void push() {
  const uint8_t *buf = canvas.getBuffer();
  for (int y = 0; y < H; y++) {
    const uint8_t *row = buf + y * (W / 8);
    for (int x = 0; x < W; x++) {
      rlcd.RLCD_SetPixel(x, y, (row[x >> 3] & (0x80 >> (x & 7))) ? ColorWhite : ColorBlack);
    }
  }
  rlcd.RLCD_Display();
}

static int textWidth(const GFXfont *f, const String &s) {
  int16_t bx, by;
  uint16_t w, h;
  canvas.setFont(f);
  canvas.getTextBounds(s, 0, 0, &bx, &by, &w, &h);
  return w;
}

static void text(int x, int y, const GFXfont *f, const String &s, uint16_t color = INK) {
  canvas.setFont(f);
  canvas.setTextColor(color);
  canvas.setCursor(x, y);
  canvas.print(s);
}

// Shorten with "..." to fit `maxW` pixels.
static String fit(const GFXfont *f, String s, int maxW) {
  if (textWidth(f, s) <= maxW) return s;
  while (s.length() > 1 && textWidth(f, s + "...") > maxW) s.remove(s.length() - 1);
  return s + "...";
}

// Title in the largest font that fits.
static void title(int x, int y, const String &s, int maxW) {
  const GFXfont *f = textWidth(&FreeSansBold18pt7b, s) <= maxW ? &FreeSansBold18pt7b : &FreeSansBold12pt7b;
  text(x, y, f, fit(f, s, maxW));
}

static void header(const String &label) {
  canvas.fillRect(0, 0, W, 30, INK);
  text(14, 21, &FreeSansBold9pt7b, label, PAPER);
  // battery icon + percent
  float v = batteryVolts();
  int pct = batteryPercent(v);
  String p = String(pct) + "%";
  int pw = textWidth(&FreeSansBold9pt7b, p);
  int bx = W - 14 - pw - 34, by = 8;
  canvas.drawRect(bx, by, 26, 14, PAPER);
  canvas.fillRect(bx + 26, by + 4, 3, 6, PAPER);
  canvas.fillRect(bx + 2, by + 2, (22 * pct) / 100, 10, PAPER);
  text(W - 14 - pw, 21, &FreeSansBold9pt7b, p, PAPER);
}

static void footer(const String &msg) {
  canvas.fillRect(0, H - BAR_H, W, BAR_H, INK);
  text((W - textWidth(&FreeSans9pt7b, msg)) / 2, H - 8, &FreeSans9pt7b, msg, PAPER);
}

static String mmss(uint32_t ms) {
  uint32_t s = ms / 1000;
  char b[8];
  snprintf(b, sizeof b, "%lu:%02lu", (unsigned long)(s / 60), (unsigned long)(s % 60));
  return b;
}

static uint32_t sessionLeftMs() { return SESSION_IDLE_MS - min(SESSION_IDLE_MS, millis() - lastActivity); }

static String collectionName(const String &c) {
  if (c == "") return "All maps";
  if (c == "bay-area") return "Bay Area";
  String s = c;
  s.replace('-', ' ');
  s.setCharAt(0, toupper(s[0]));
  return s;
}

static String activityName(const String &a) {
  if (a == "hike") return "Hike";
  if (a == "mtb") return "Mountain bike";
  if (a == "ski") return "Ski run";
  if (a == "bike-tour") return "Bike tour";
  return a;
}

static String stats(const MapInfo &m) {
  char b[80];
  float mi = m.distanceM / 1609.344f;
  long ft = lroundf(m.gainM * 3.28084f);
  String gain = String(ft) + (m.activity == "ski" ? " ft vertical" : " ft gain");
  if (ft >= 1000) gain = String(ft / 1000) + "," + String(ft % 1000 + 1000).substring(1) + gain.substring(String(ft).length());
  snprintf(b, sizeof b, "%.1f mi  -  %s  -  %s", mi, gain.c_str(), activityName(m.activity).c_str());
  String s = b;
  if (m.days > 1) s += "  -  " + String(m.days) + " days";
  return s;
}

// ------------------------------------------------------------------ library (SD)

static String mapDir(const String &id) { return String(MAP_ROOT) + "/" + id; }

static bool validId(const String &id) {
  int slash = id.indexOf('/');
  if (id.length() < 3 || id.length() > 80 || slash <= 0 || slash != id.lastIndexOf('/') || slash == (int)id.length() - 1) return false;
  for (char c : id) {
    if (!(isalnum((unsigned char)c) || c == '-' || c == '_' || c == '/')) return false;
  }
  return true;
}

static int indexOfId(const String &id) {
  for (size_t i = 0; i < library.size(); i++) {
    if (library[i].id == id) return i;
  }
  return -1;
}

// Library indices in the active collection.
static std::vector<int> visible() {
  std::vector<int> v;
  for (size_t i = 0; i < library.size(); i++) {
    if (activeCollection == "" || library[i].collection == activeCollection) v.push_back(i);
  }
  return v;
}

static void scanLibrary() {
  String keep = current >= 0 && current < (int)library.size() ? library[current].id : prefs.getString("mapid", "");
  library.clear();
  File root = SD_MMC.open(MAP_ROOT);
  if (root && root.isDirectory()) {
    for (File col = root.openNextFile(); col; col = root.openNextFile()) {
      if (!col.isDirectory() || col.name()[0] == '.') continue;
      String colName = col.name();
      for (File m = col.openNextFile(); m; m = col.openNextFile()) {
        if (!m.isDirectory() || m.name()[0] == '.') continue;
        MapInfo info;
        info.id = colName + "/" + m.name();
        info.collection = colName;
        info.title = m.name();
        String base = mapDir(info.id);
        if (!SD_MMC.exists(base + "/map.bin")) continue;
        File meta = SD_MMC.open(base + "/meta.json");
        if (meta) {
          JsonDocument doc;
          if (!deserializeJson(doc, meta)) {
            info.title = doc["title"] | info.title;
            info.subtitle = doc["subtitle"] | "";
            info.activity = doc["activity"] | "";
            info.distanceM = doc["distance_m"] | 0.0f;
            info.gainM = doc["elevation_gain_m"] | 0.0f;
            info.days = doc["days"] | 0;
            info.loop = doc["loop"] | false;
          }
          meta.close();
        }
        library.push_back(info);
      }
    }
  }
  std::sort(library.begin(), library.end(), [](const MapInfo &a, const MapInfo &b) { return a.id < b.id; });
  collections.clear();
  for (auto &m : library) {
    if (std::find(collections.begin(), collections.end(), m.collection) == collections.end()) collections.push_back(m.collection);
  }
  std::sort(collections.begin(), collections.end());
  if (activeCollection != "" && std::find(collections.begin(), collections.end(), activeCollection) == collections.end()) activeCollection = "";
  current = indexOfId(keep);
  Serial.printf("Library: %u maps, %u collections\n", (unsigned)library.size(), (unsigned)collections.size());
}

static bool ensureDir(const String &path) {
  String acc;
  int start = 1;
  while (true) {
    int slash = path.indexOf('/', start);
    acc = slash < 0 ? path : path.substring(0, slash);
    if (!SD_MMC.exists(acc) && !SD_MMC.mkdir(acc)) return false;
    if (slash < 0) return true;
    start = slash + 1;
  }
}

static void deleteMap(const String &id) {
  String base = mapDir(id);
  for (const char *f : {"map.bin", "caption.bin", "meta.json", "thumb.png"}) SD_MMC.remove(base + "/" + f);
  SD_MMC.rmdir(base);
  SD_MMC.rmdir(String(MAP_ROOT) + "/" + id.substring(0, id.indexOf('/')));  // only succeeds if empty
}

// ------------------------------------------------------------------ screens

static const char *MENU_ITEMS[] = {"Browse maps", "Collection", "Map change", "Wi-Fi", "Info", "Back"};
static const int MENU_COUNT = 6;

static void drawMapBlock(const MapInfo &m, int y) {
  title(14, y + 30, m.title, W - 28);
  if (m.subtitle.length()) text(14, y + 56, &FreeSans9pt7b, fit(&FreeSans9pt7b, m.subtitle, W - 28));
  text(14, y + 80, &FreeSans9pt7b, fit(&FreeSans9pt7b, stats(m), W - 28));
}

static void drawHome() {
  canvas.fillScreen(PAPER);
  header("TRAIL FRAME");
  int y = 42;
  if (!sdOk || library.empty()) {
    text(14, y + 30, &FreeSansBold12pt7b, sdOk ? "No maps on the SD card" : "No SD card");
    text(14, y + 56, &FreeSans9pt7b, sdOk ? "Upload over Wi-Fi or copy to /frame/maps" : "Insert a FAT32 card and restart");
  } else {
    text(14, y + 4, &FreeSansBold9pt7b, "ON THE FRAME");
    if (current >= 0) drawMapBlock(library[current], y + 4);
    else text(14, y + 34, &FreeSans12pt7b, "(not set yet)");
  }
  y = 168;
  canvas.drawFastHLine(14, y, W - 28, INK);
  text(14, y + 22, &FreeSans9pt7b, "Collection: " + collectionName(activeCollection) + "  (" + String(visible().size()) + " maps)");
  if (net == Net::On) {
    text(14, y + 46, &FreeSansBold9pt7b, "Wi-Fi on  -  " + String(HOSTNAME) + ".local");
    text(14, y + 68, &FreeSans9pt7b, "Code " + String(pairCode) + "   IP " + WiFi.localIP().toString() + "   off in " + mmss(sessionLeftMs()));
  } else if (net == Net::Connecting) {
    text(14, y + 46, &FreeSansBold9pt7b, String("Wi-Fi connecting to ") + WIFI_SSID + "...");
  } else if (net == Net::Failed) {
    text(14, y + 46, &FreeSansBold9pt7b, "Wi-Fi failed: check secrets.h");
    text(14, y + 68, &FreeSans9pt7b, failReason);
  } else {
    text(14, y + 46, &FreeSans9pt7b, String("Wi-Fi off    Map change: ") + ROTATE_OPTIONS[rotateIndex()].label);
  }
  if (flash.length()) text(14, y + 92, &FreeSansBold9pt7b, flash);
  footer("Press: menu");
  push();
}

static void drawMenu() {
  canvas.fillScreen(PAPER);
  header("MENU");
  for (int i = 0; i < MENU_COUNT; i++) {
    int y = 36 + i * 39;
    String label = MENU_ITEMS[i];
    if (i == 1) label += ": " + collectionName(activeCollection);
    if (i == 2) label += String(": ") + ROTATE_OPTIONS[rotateIndex()].label;
    if (i == 3) label += net == Net::Off ? ": off (select to turn on)" : ": on (select to turn off)";
    if (i == menuPos) {
      canvas.fillRect(8, y, W - 16, 35, INK);
      text(20, y + 25, &FreeSansBold12pt7b, fit(&FreeSansBold12pt7b, label, W - 40), PAPER);
    } else {
      text(20, y + 25, &FreeSans12pt7b, fit(&FreeSans12pt7b, label, W - 40));
    }
  }
  footer("Press: next    Hold: select");
  push();
}

static void drawBrowse() {
  std::vector<int> v = visible();
  canvas.fillScreen(PAPER);
  header(("BROWSE  " + String(min(browsePos + 1, (int)v.size() + 1)) + "/" + String(v.size() + 1)).c_str());
  if (browsePos >= (int)v.size()) {
    text(14, 120, &FreeSansBold18pt7b, "Back to menu");
    footer("Press: first map    Hold: back");
  } else {
    const MapInfo &m = library[v[browsePos]];
    text(14, 50, &FreeSansBold9pt7b, collectionName(m.collection).c_str());
    drawMapBlock(m, 52);
    if (v[browsePos] == current) text(14, 170, &FreeSansBold9pt7b, "On the frame now");
    footer("Press: next    Hold: show on frame");
  }
  push();
}

static void drawCollection() {
  canvas.fillScreen(PAPER);
  header("COLLECTION");
  int n = collections.size() + 1;  // + "All maps"
  int first = max(0, min(collectionPos - 2, n - 5));
  for (int row = 0; row < 5 && first + row < n; row++) {
    int i = first + row;
    String c = i == 0 ? "" : collections[i - 1];
    int count = 0;
    for (auto &m : library) count += (c == "" || m.collection == c);
    String label = collectionName(c) + "  (" + String(count) + ")" + (c == activeCollection ? "  *" : "");
    int y = 40 + row * 44;
    if (i == collectionPos) {
      canvas.fillRect(8, y, W - 16, 38, INK);
      text(20, y + 26, &FreeSansBold12pt7b, label, PAPER);
    } else {
      text(20, y + 26, &FreeSans12pt7b, label);
    }
  }
  footer("Press: next    Hold: choose");
  push();
}

static void drawInterval() {
  canvas.fillScreen(PAPER);
  header("MAP CHANGE");
  int cur = rotateIndex();
  for (int i = 0; i < ROTATE_COUNT; i++) {
    String label = String(ROTATE_OPTIONS[i].label) + (i == cur ? "  *" : "");
    int y = 40 + i * 44;
    if (i == intervalPos) {
      canvas.fillRect(8, y, W - 16, 38, INK);
      text(20, y + 26, &FreeSansBold12pt7b, label, PAPER);
    } else {
      text(20, y + 26, &FreeSans12pt7b, label);
    }
  }
  if (!clockSet()) text(14, 232, &FreeSans9pt7b, "Clock not set: turn Wi-Fi on once");
  footer("Press: next    Hold: choose");
  push();
}

static void drawInfo() {
  canvas.fillScreen(PAPER);
  header("INFO");
  const esp_partition_t *run = esp_ota_get_running_partition();
  float v = batteryVolts();
  int y = 58;
  auto line = [&](const String &k, const String &val) {
    text(14, y, &FreeSansBold9pt7b, k);
    text(130, y, &FreeSans9pt7b, fit(&FreeSans9pt7b, val, W - 144));
    y += 26;
  };
  line("Battery", String(batteryPercent(v)) + "%  (" + String(v, 2) + " V)");
  line("Firmware", String(FW_VERSION) + "  (" + (run ? run->label : "?") + ")");
  line("SD card", sdOk ? String((uint32_t)((SD_MMC.totalBytes() - SD_MMC.usedBytes()) / (1024 * 1024))) + " MB free" : "missing");
  line("Maps", String(library.size()) + " in " + String(collections.size()) + " collections");
  line("Wi-Fi", net == Net::On ? WiFi.localIP().toString() + "  code " + pairCode : String("off  (code ") + pairCode + ")");
  line("Network", WIFI_SSID);
  line("Clock", clockSet() ? localTimeStr().substring(0, 16) : String("not set (needs a Wi-Fi session)"));
  footer("Press: back");
  push();
}

static void redraw() {
  switch (screen) {
    case Screen::Home: drawHome(); break;
    case Screen::Menu: drawMenu(); break;
    case Screen::Browse: drawBrowse(); break;
    case Screen::Collection: drawCollection(); break;
    case Screen::Interval: drawInterval(); break;
    case Screen::Info: drawInfo(); break;
  }
  lastDraw = millis();
}

// ------------------------------------------------------------------ e-paper

static void busyScreen(const MapInfo &m) {
  canvas.fillScreen(PAPER);
  header("UPDATING THE FRAME");
  text(14, 64, &FreeSansBold9pt7b, "NOW DRAWING");
  drawMapBlock(m, 64);
  footer("About a minute - please wait");
  push();
}

static bool showMap(int i) {
  if (i < 0 || i >= (int)library.size()) return false;
  const MapInfo &m = library[i];
  Serial.printf("Showing %s (%s)\n", m.id.c_str(), m.title.c_str());
  File f = SD_MMC.open(mapDir(m.id) + "/map.bin");
  size_t got = 0;
  if (f && f.size() == MAP_BYTES) got = f.read(mapBuf, MAP_BYTES);
  if (f) f.close();
  if (got != MAP_BYTES) {
    flash = "Couldn't read " + m.id;
    screen = Screen::Home;
    redraw();
    return false;
  }
  busyScreen(m);
  logEvent("show-start", m.id);
  uint32_t t0 = millis();
  digitalWrite(EPD_PWR_PIN, HIGH);
  digitalWrite(EPD_RST_PIN, HIGH);
  delay(20);
  EPD_9IN7E_Init();
  EPD_9IN7E_Display(mapBuf);
  EPD_9IN7E_Sleep();
  DEV_Module_Exit();  // PWR low; image persists
  current = i;
  prefs.putString("mapid", m.id);
  flash = "";
  Serial.printf("Done in %lu ms\n", (unsigned long)(millis() - t0));
  logEvent("show-done", String((millis() - t0) / 1000) + "s");
  lastActivity = lastPress = millis();
  screen = Screen::Home;
  redraw();
  return true;
}

// ------------------------------------------------------------------ Wi-Fi (forward)

static void wifiStart();
static void wifiStop();

// ------------------------------------------------------------------ button handling

static void onShort() {
  switch (screen) {
    case Screen::Home: screen = Screen::Menu; menuPos = 0; break;
    case Screen::Menu: menuPos = (menuPos + 1) % MENU_COUNT; break;
    case Screen::Browse: browsePos = (browsePos + 1) % (int)(visible().size() + 1); break;
    case Screen::Collection: collectionPos = (collectionPos + 1) % (int)(collections.size() + 1); break;
    case Screen::Interval: intervalPos = (intervalPos + 1) % ROTATE_COUNT; break;
    case Screen::Info: screen = Screen::Menu; break;
  }
  redraw();
}

static void onLong() {
  switch (screen) {
    case Screen::Home: screen = Screen::Menu; menuPos = 0; break;
    case Screen::Menu:
      if (menuPos == 0) {
        std::vector<int> v = visible();
        auto it = std::find(v.begin(), v.end(), current);
        browsePos = it == v.end() ? 0 : (it - v.begin());
        screen = Screen::Browse;
      } else if (menuPos == 1) {
        auto it = std::find(collections.begin(), collections.end(), activeCollection);
        collectionPos = activeCollection == "" || it == collections.end() ? 0 : (it - collections.begin()) + 1;
        screen = Screen::Collection;
      } else if (menuPos == 2) {
        intervalPos = rotateIndex();
        screen = Screen::Interval;
      } else if (menuPos == 3) {
        screen = Screen::Home;
        if (net == Net::Off) wifiStart();
        else wifiStop();
        return;
      } else if (menuPos == 4) {
        screen = Screen::Info;
      } else {
        screen = Screen::Home;
      }
      break;
    case Screen::Browse: {
      std::vector<int> v = visible();
      if (browsePos >= (int)v.size()) {
        screen = Screen::Menu;
      } else {
        showMap(v[browsePos]);
        return;
      }
      break;
    }
    case Screen::Collection:
      activeCollection = collectionPos == 0 ? "" : collections[collectionPos - 1];
      prefs.putString("collection", activeCollection);
      screen = Screen::Home;
      break;
    case Screen::Interval:
      setRotate(intervalPos);
      screen = Screen::Home;
      break;
    case Screen::Info: screen = Screen::Menu; break;
  }
  redraw();
}

static void pollButton() {
  if (digitalRead(KEY_PIN) == HIGH) return;
  delay(25);
  if (digitalRead(KEY_PIN) == HIGH) return;  // bounce
  uint32_t t0 = millis();
  lastActivity = lastPress = t0;
  bool longFired = false;
  while (digitalRead(KEY_PIN) == LOW) {
    if (!longFired && millis() - t0 >= LONG_PRESS_MS) {
      longFired = true;
      onLong();  // act while held so it feels immediate
    }
    delay(5);
  }
  if (!longFired) onShort();
}

// ------------------------------------------------------------------ HTTP basics

static bool codeOk() { return server.arg("code") == pairCode || server.header("X-Pair-Code") == pairCode; }

static bool authorized() {
  lastActivity = millis();
  if (codeOk()) return true;
  server.send(403, "text/plain", "wrong or missing pairing code (shown on the frame's back panel)\n");
  return false;
}

static void statusJson(JsonObject o) {
  const esp_partition_t *run = esp_ota_get_running_partition();
  float v = batteryVolts();
  o["firmware"] = FW_VERSION;
  o["partition"] = run ? run->label : "?";
  o["validated"] = validated;
  o["battery_v"] = serialized(String(v, 2));
  o["battery_pct"] = batteryPercent(v);
  o["sd"] = sdOk;
  if (sdOk) o["sd_free_mb"] = (uint32_t)((SD_MMC.totalBytes() - SD_MMC.usedBytes()) / (1024 * 1024));
  o["map_count"] = library.size();
  o["collection"] = activeCollection;
  if (current >= 0) {
    o["current"] = library[current].id;
    o["current_title"] = library[current].title;
  }
  o["session_left_s"] = sessionLeftMs() / 1000;
  o["clock"] = clockSet() ? localTimeStr() : String("not set");
  o["boot"] = bootCount;
  o["wake"] = wakeName;
  o["sleeps"] = sleepCount;
  o["rotate"] = prefs.getString("rotate", "daily");
  o["panel_sleep"] = prefs.getString("panelsleep", "keep");
  o["lp"] = lpMask();
  o["uptime_s"] = millis() / 1000;
  o["ip"] = WiFi.localIP().toString();
}

static void handleStatus() {
  lastActivity = millis();
  JsonDocument doc;
  statusJson(doc.to<JsonObject>());
  String out;
  serializeJson(doc, out);
  server.send(200, "application/json", out + "\n");
}

static void handleShow() {
  if (!authorized()) return;
  int i = indexOfId(server.arg("id"));
  if (i < 0) {
    server.send(404, "text/plain", "no such map\n");
    return;
  }
  pendingShow = i;
  server.send(200, "text/plain", "showing " + library[i].title + " (takes ~50 s; the frame won't answer meanwhile)\n");
}

static void handleThumb() {
  lastActivity = millis();
  String id = server.arg("id");
  File f = validId(id) ? SD_MMC.open(mapDir(id) + "/thumb.png") : File();
  if (!f) {
    server.send(404, "text/plain", "no thumbnail\n");
    return;
  }
  server.streamFile(f, "image/png");
  f.close();
}

// POST /settings?rotate=daily|hourly|10min|5min&collection=<id>|all
static void handleSettings() {
  if (!authorized()) return;
  String msg;
  if (server.hasArg("rotate")) {
    String r = server.arg("rotate");
    int idx = -1;
    for (int i = 0; i < ROTATE_COUNT; i++)
      if (r == ROTATE_OPTIONS[i].key) idx = i;
    if (idx < 0) return server.send(400, "text/plain", "rotate must be daily, hourly, 10min or 5min\n");
    setRotate(idx);
    msg += "rotate=" + r + " ";
  }
  if (server.hasArg("panel_sleep")) {  // keep = back panel shows Home while asleep; off = blank (power test)
    String v = server.arg("panel_sleep");
    if (v != "keep" && v != "off" && v != "alt") return server.send(400, "text/plain", "panel_sleep must be keep, off or alt\n");
    prefs.putString("panelsleep", v);
    logEvent("setting", "panel_sleep=" + v);
    msg += "panel_sleep=" + v + " ";
  }
  if (server.hasArg("lp")) {  // sleep-current savings bitmask: 1 HAT, 2 amp, 4 codecs, 8 SD
    int v = server.arg("lp").toInt();
    if (v < 0 || v > LP_ALL || (v == 0 && server.arg("lp") != "0"))
      return server.send(400, "text/plain", "lp must be 0-15 (1 HAT, 2 amp, 4 codecs, 8 SD)\n");
    prefs.putUChar("lp", v);
    logEvent("setting", "lp=" + String(v));
    msg += "lp=" + String(v) + " ";
  }
  if (server.hasArg("collection")) {
    String c = server.arg("collection");
    if (c == "all") c = "";
    if (c != "" && std::find(collections.begin(), collections.end(), c) == collections.end())
      return server.send(404, "text/plain", "no such collection\n");
    activeCollection = c;
    prefs.putString("collection", c);
    msg += "collection=" + (c == "" ? String("all") : c) + " ";
    redraw();
  }
  server.send(200, "text/plain", (msg.length() ? msg : String("nothing changed ")) + "\n");
}

static void handleLog() {
  lastActivity = millis();
  int n = server.hasArg("lines") ? server.arg("lines").toInt() : 200;
  server.send(200, "text/csv", logTail(constrain(n, 1, 5000)));
}

// Map upload: each multipart field is one file, written to <name>.tmp then renamed.
static bool uploadOk = false;
static String uploadErr;
static File uploadFile;
static std::vector<String> uploadedNames;

static void handleMapUploadPart() {
  HTTPUpload &up = server.upload();
  String id = server.arg("id");
  if (up.status == UPLOAD_FILE_START) {
    if (uploadedNames.empty() && uploadErr.isEmpty()) {
      uploadOk = codeOk();
      if (!uploadOk) uploadErr = "wrong or missing pairing code";
      else if (!validId(id)) uploadErr = "bad id (want collection/slug: letters, digits, - _)";
      else if (!ensureDir(mapDir(id))) uploadErr = "could not create folder on SD";
    }
    if (!uploadErr.isEmpty()) return;
    String name = up.name;
    if (name != "map.bin" && name != "caption.bin" && name != "meta.json" && name != "thumb.png") {
      uploadErr = "unexpected field " + name + " (want map.bin, meta.json, thumb.png)";
      return;
    }
    uploadFile = SD_MMC.open(mapDir(id) + "/" + name + ".tmp", FILE_WRITE);
    if (!uploadFile) uploadErr = "could not write " + name;
  } else if (up.status == UPLOAD_FILE_WRITE) {
    if (uploadErr.isEmpty() && uploadFile) {
      if (uploadFile.write(up.buf, up.currentSize) != up.currentSize) uploadErr = "SD write failed";
    }
    lastActivity = millis();
  } else if (up.status == UPLOAD_FILE_END) {
    if (uploadFile) uploadFile.close();
    if (!uploadErr.isEmpty()) return;
    String base = mapDir(id) + "/" + up.name;
    if (up.name == "map.bin" && up.totalSize != MAP_BYTES) uploadErr = "map.bin must be " + String(MAP_BYTES) + " bytes";
    if (!uploadErr.isEmpty()) {
      SD_MMC.remove(base + ".tmp");
      return;
    }
    SD_MMC.remove(base);
    SD_MMC.rename(base + ".tmp", base);
    uploadedNames.push_back(up.name);
  } else if (up.status == UPLOAD_FILE_ABORTED) {
    if (uploadFile) uploadFile.close();
    uploadErr = "upload aborted";
  }
}

static void handleMapUploadDone() {
  lastActivity = millis();
  String id = server.arg("id");
  bool ok = uploadErr.isEmpty() && !uploadedNames.empty();
  if (ok && !SD_MMC.exists(mapDir(id) + "/map.bin")) {
    ok = false;
    uploadErr = "map.bin is required";
  }
  String msg = ok ? "stored " + id + ":" : "upload failed: " + (uploadErr.isEmpty() ? String("no files") : uploadErr);
  if (ok) {
    for (auto &n : uploadedNames) msg += " " + n;
    scanLibrary();
  }
  server.send(ok ? 200 : (uploadOk ? 400 : 403), "text/plain", msg + "\n");
  uploadErr = "";
  uploadedNames.clear();
  uploadOk = false;
  redraw();
}

static void handleMapDelete() {
  if (!authorized()) return;
  String id = server.arg("id");
  if (indexOfId(id) < 0) {
    server.send(404, "text/plain", "no such map\n");
    return;
  }
  deleteMap(id);
  scanLibrary();
  server.send(200, "text/plain", "deleted " + id + "\n");
  redraw();
}

// ------------------------------------------------------------------ OTA

static bool updateAllowed = false;

static void handleUpdateDone() {
  if (!updateAllowed) {
    server.send(403, "text/plain", "wrong or missing pairing code\n");
    return;
  }
  bool ok = !Update.hasError();
  server.send(ok ? 200 : 500, "text/plain", ok ? "update ok, rebooting\n" : String("update failed: ") + Update.errorString() + "\n");
  if (ok) {
    canvas.fillScreen(PAPER);
    header("FIRMWARE UPDATED");
    text(14, 150, &FreeSansBold12pt7b, "Rebooting...");
    push();
    delay(500);
    ESP.restart();
  }
}

static void handleUpdateUpload() {
  HTTPUpload &up = server.upload();
  if (up.status == UPLOAD_FILE_START) {
    updateAllowed = codeOk();
    lastActivity = millis();
    if (!updateAllowed) return;
    Serial.printf("OTA: receiving %s\n", up.filename.c_str());
    canvas.fillScreen(PAPER);
    header("FIRMWARE UPDATE");
    text(14, 150, &FreeSansBold12pt7b, "Receiving firmware...");
    push();
    if (!Update.begin(UPDATE_SIZE_UNKNOWN)) Update.printError(Serial);
  } else if (!updateAllowed) {
    return;
  } else if (up.status == UPLOAD_FILE_WRITE) {
    if (Update.write(up.buf, up.currentSize) != up.currentSize) Update.printError(Serial);
    lastActivity = millis();
  } else if (up.status == UPLOAD_FILE_END) {
    if (!Update.end(true)) Update.printError(Serial);
  } else if (up.status == UPLOAD_FILE_ABORTED) {
    Update.abort();
  }
}

// ------------------------------------------------------------------ MCP

static const char *MCP_INSTRUCTIONS =
    "Trail frame: a 9.7-inch 6-color e-paper wall map, hung in portrait (maps are drawn 784x1120), with a small back panel. "
    "Maps are made ONLY with the renderer in Drew's trailframe repo: write content/<slug>/entry.json, "
    "run `cd renderer && uv run python tools/styles.py --export ridgelines ../content/<slug>/entry.json`, look at "
    "out/ridgelines/<id>/preview_framed.png, then upload it with the command from the add_map_instructions tool. "
    "Never create map images any other way (no AI image generation: it invents geography). "
    "Use list_maps and get_map_preview to compare with existing maps and avoid duplicates. "
    "show_map takes about 50 s, during which the frame does not answer. "
    "Wi-Fi turns off after 20 idle minutes; if requests fail, ask Drew to turn Wi-Fi on from the back-panel menu.";

static const char *MCP_TOOLS = R"json([
 {"name":"frame_status","description":"Firmware, battery, SD space, current map and collection, Wi-Fi session time left.",
  "inputSchema":{"type":"object","properties":{}}},
 {"name":"list_maps","description":"Maps on the frame's SD card (id, title, collection). The current one is marked.",
  "inputSchema":{"type":"object","properties":{"collection":{"type":"string","description":"Only this collection"}}}},
 {"name":"get_map_preview","description":"A small preview image and the metadata of one map.",
  "inputSchema":{"type":"object","properties":{"id":{"type":"string","description":"collection/slug"}},"required":["id"]}},
 {"name":"show_map","description":"Put a map on the e-paper now. Takes ~50 s; the frame does not answer meanwhile.",
  "inputSchema":{"type":"object","properties":{"id":{"type":"string","description":"collection/slug"}},"required":["id"]}},
 {"name":"delete_map","description":"Remove a map from the SD card.",
  "inputSchema":{"type":"object","properties":{"id":{"type":"string","description":"collection/slug"}},"required":["id"]}},
 {"name":"power_log","description":"Recent lines of the frame's battery/power log (CSV: time, uptime, boot, event, battery mV and %, USB attached, detail). Events: boot, wake (key/timer; detail has how long the previous wake lasted), sleep, awake (every 10 min while kept awake), show-start/done, wifi-on/off, rotate.",
  "inputSchema":{"type":"object","properties":{"lines":{"type":"integer","description":"How many lines (default 200)"}}}},
 {"name":"add_map_instructions","description":"How to render a new map and the exact command to upload it to this frame.",
  "inputSchema":{"type":"object","properties":{}}}
])json";

static void mcpText(JsonObject result, const String &t, bool isError = false) {
  JsonArray content = result["content"].to<JsonArray>();
  JsonObject c = content.add<JsonObject>();
  c["type"] = "text";
  c["text"] = t;
  result["isError"] = isError;
}

static void mcpCallTool(const String &name, JsonObject args, JsonObject result) {
  String id = args["id"] | "";
  if (name == "frame_status") {
    JsonDocument s;
    statusJson(s.to<JsonObject>());
    String out;
    serializeJsonPretty(s, out);
    mcpText(result, out);
  } else if (name == "list_maps") {
    String want = args["collection"] | "";
    String out;
    for (size_t i = 0; i < library.size(); i++) {
      if (want.length() && library[i].collection != want) continue;
      out += library[i].id + "  |  " + library[i].title + ((int)i == current ? "  |  (on the frame now)" : "") + "\n";
    }
    mcpText(result, out.length() ? out : String("no maps"));
  } else if (name == "get_map_preview") {
    if (!validId(id) || indexOfId(id) < 0) return mcpText(result, "no such map: " + id, true);
    JsonArray content = result["content"].to<JsonArray>();
    File t = SD_MMC.open(mapDir(id) + "/thumb.png");
    if (t && t.size() > 0 && t.size() < 200000) {
      size_t n = t.size();
      uint8_t *raw = (uint8_t *)ps_malloc(n);
      size_t b64len = 0;
      if (raw && t.read(raw, n) == n) {
        mbedtls_base64_encode(nullptr, 0, &b64len, raw, n);
        char *b64 = (char *)ps_malloc(b64len + 1);
        if (b64 && mbedtls_base64_encode((unsigned char *)b64, b64len + 1, &b64len, raw, n) == 0) {
          b64[b64len] = 0;
          JsonObject img = content.add<JsonObject>();
          img["type"] = "image";
          img["mimeType"] = "image/png";
          img["data"] = (const char *)b64;  // copied into the document
        }
        free(b64);
      }
      free(raw);
    }
    if (t) t.close();
    File meta = SD_MMC.open(mapDir(id) + "/meta.json");
    JsonObject c = content.add<JsonObject>();
    c["type"] = "text";
    c["text"] = meta ? meta.readString() : String("(no meta.json)");
    if (meta) meta.close();
    result["isError"] = false;
  } else if (name == "show_map") {
    int i = indexOfId(id);
    if (i < 0) return mcpText(result, "no such map: " + id, true);
    pendingShow = i;
    mcpText(result, "Showing " + library[i].title + ". The e-paper takes ~50 s; the frame won't answer until it's done.");
  } else if (name == "delete_map") {
    if (indexOfId(id) < 0) return mcpText(result, "no such map: " + id, true);
    deleteMap(id);
    scanLibrary();
    redraw();
    mcpText(result, "deleted " + id);
  } else if (name == "power_log") {
    int n = args["lines"] | 200;
    mcpText(result, logTail(constrain(n, 1, 2000)));
  } else if (name == "add_map_instructions") {
    String ip = WiFi.localIP().toString();
    mcpText(result,
            "1. In the trailframe repo, write content/<slug>/entry.json (copy an existing one; "
            "route by OSM relation id or ways_named + bbox; id = <collection>/<slug>).\n"
            "2. cd renderer && uv run python tools/styles.py --export ridgelines ../content/<slug>/entry.json\n"
            "3. Check out/ridgelines/<collection>/<slug>/preview_framed.png. Rebuild the site: python3 site/build.py\n"
            "4. Upload (use -4: macOS is slow resolving .local over IPv6):\n"
            "   D=out/ridgelines/<collection>/<slug>; curl -4 -F map.bin=@$D/map.bin -F meta.json=@$D/meta.json "
            "-F thumb.png=@$D/thumb.png \"http://" +
                ip + "/maps?code=" + pairCode + "&id=<collection>/<slug>\"\n"
                                                "5. Then show_map to display it.");
  } else {
    mcpText(result, "unknown tool: " + name, true);
  }
}

static void handleMcp() {
  lastActivity = millis();
  if (!codeOk()) {
    server.send(401, "application/json", "{\"error\":\"pairing code required (X-Pair-Code header)\"}");
    return;
  }
  JsonDocument req(SpiRamAllocator::instance());
  if (deserializeJson(req, server.arg("plain"))) {
    server.send(400, "application/json", "{\"jsonrpc\":\"2.0\",\"id\":null,\"error\":{\"code\":-32700,\"message\":\"parse error\"}}");
    return;
  }
  if (req["id"].isNull()) {  // notification (e.g. notifications/initialized)
    server.send(202, "application/json", "");
    return;
  }
  String method = req["method"] | "";
  JsonDocument res(SpiRamAllocator::instance());
  res["jsonrpc"] = "2.0";
  res["id"] = req["id"];
  if (method == "initialize") {
    JsonObject r = res["result"].to<JsonObject>();
    r["protocolVersion"] = req["params"]["protocolVersion"] | "2025-06-18";
    r["capabilities"]["tools"].to<JsonObject>();
    r["serverInfo"]["name"] = "trailframe";
    r["serverInfo"]["version"] = FW_VERSION;
    r["instructions"] = MCP_INSTRUCTIONS;
  } else if (method == "ping") {
    res["result"].to<JsonObject>();
  } else if (method == "tools/list") {
    JsonDocument tools;
    deserializeJson(tools, MCP_TOOLS);
    res["result"]["tools"] = tools.as<JsonArray>();
  } else if (method == "tools/call") {
    mcpCallTool(req["params"]["name"] | "", req["params"]["arguments"].as<JsonObject>(), res["result"].to<JsonObject>());
  } else {
    res.remove("result");
    res["error"]["code"] = -32601;
    res["error"]["message"] = "method not found: " + method;
  }
  if (res.overflowed()) {
    server.send(500, "application/json", "{\"jsonrpc\":\"2.0\",\"id\":null,\"error\":{\"code\":-32603,\"message\":\"out of memory\"}}");
    return;
  }
  size_t len = measureJson(res);
  char *buf = (char *)ps_malloc(len + 1);
  if (!buf) {
    server.send(500, "text/plain", "out of memory\n");
    return;
  }
  serializeJson(res, buf, len + 1);
  server.send_P(200, "application/json", buf, len);
  free(buf);
}

// ------------------------------------------------------------------ Wi-Fi session

static void wifiStart() {
  WiFi.mode(WIFI_STA);
  WiFi.setHostname(HOSTNAME);
  // With IPv6 on, mDNS also answers AAAA queries; otherwise macOS waits ~5 s for
  // one on every trailframe.local lookup.
  WiFi.enableIPv6(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  net = Net::Connecting;
  netStarted = lastActivity = millis();
  Serial.printf("Wi-Fi: connecting to %s\n", WIFI_SSID);
  logEvent("wifi-start");
  redraw();
}

static void wifiStop() {
  server.stop();
  MDNS.end();
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  net = Net::Off;
  Serial.println("Wi-Fi: off");
  logEvent("wifi-off");
  redraw();
}

static void wifiOnConnected() {
  MDNS.begin(HOSTNAME);
  MDNS.addService("http", "tcp", 80);
  static bool routes = false;
  if (!routes) {
    const char *headers[] = {"X-Pair-Code"};
    server.collectHeaders(headers, 1);
    server.on("/status", HTTP_GET, handleStatus);
    server.on("/mcp", HTTP_POST, handleMcp);
    server.on("/mcp", HTTP_GET, [] { server.send(405, "text/plain", "POST JSON-RPC to /mcp\n"); });
    server.on("/show", HTTP_POST, handleShow);
    server.on("/thumb", HTTP_GET, handleThumb);
    server.on("/log", HTTP_GET, handleLog);
    server.on("/settings", HTTP_POST, handleSettings);
    server.on("/maps", HTTP_POST, handleMapUploadDone, handleMapUploadPart);
    server.on("/maps", HTTP_DELETE, handleMapDelete);
    server.on("/update", HTTP_POST, handleUpdateDone, handleUpdateUpload);
    server.onNotFound([] { server.send(404, "text/plain", "try /status\n"); });
    routes = true;
  }
  server.begin();
  configTzTime(TZ_INFO, "pool.ntp.org", "time.google.com");  // sets the clock in the background
  net = Net::On;
  lastActivity = millis();
  Serial.printf("Wi-Fi: http://%s.local  (%s)\n", HOSTNAME, WiFi.localIP().toString().c_str());
  logEvent("wifi-on", WiFi.localIP().toString());
  redraw();
}

static void wifiTick() {
  switch (net) {
    case Net::Off:
      return;
    case Net::Connecting:
      if (WiFi.status() == WL_CONNECTED) {
        wifiOnConnected();
      } else if (millis() - netStarted > CONNECT_TIMEOUT_MS) {
        failReason = String("No connection after ") + (CONNECT_TIMEOUT_MS / 1000) + " s (status " + WiFi.status() + ")";
        WiFi.disconnect(true);
        WiFi.mode(WIFI_OFF);
        net = Net::Failed;
        failedAt = millis();
        logEvent("wifi-fail", String(WiFi.status()));
        redraw();
      }
      return;
    case Net::Failed:
      if (millis() - failedAt > FAILED_SHOW_MS) {
        net = Net::Off;
        redraw();
      }
      return;
    case Net::On:
      server.handleClient();
      if (pendingShow >= 0) {
        int i = pendingShow;
        pendingShow = -1;
        showMap(i);
      }
      if (millis() - lastActivity > SESSION_IDLE_MS) {
        Serial.println("Wi-Fi: idle timeout");
        wifiStop();
        return;
      }
      if (screen == Screen::Home && millis() - lastDraw > 1000) redraw();  // countdown
      return;
  }
}

// ------------------------------------------------------------------ sleep + daily map

// Next map in the active collection, once a day from ROTATE_HOUR (needs the clock).
static bool rotateDue() {
  if (!clockSet() || library.empty()) return false;
  const RotateOption &opt = ROTATE_OPTIONS[rotateIndex()];
  time_t t = time(nullptr);
  String period;
  if (opt.seconds) {
    period = String(opt.key) + ":" + String((uint32_t)(t / opt.seconds));
  } else {
    struct tm lt;
    localtime_r(&t, &lt);
    if (lt.tm_hour < ROTATE_HOUR) return false;
    char today[12];
    strftime(today, sizeof today, "%Y-%m-%d", &lt);
    period = today;
  }
  String last = prefs.getString("rotday", "");
  if (last == period) return false;
  prefs.putString("rotday", period);
  if (last == "" && !opt.seconds) return false;  // daily, first day with a clock: start tomorrow
  return true;
}

static void rotateMap() {
  std::vector<int> v = visible();
  if (v.empty()) return;
  auto it = std::find(v.begin(), v.end(), current);
  int next = it == v.end() ? v[0] : v[((it - v.begin()) + 1) % v.size()];
  logEvent("rotate", library[next].id);
  showMap(next);
}

// Seconds to the next timer wake: on the interval boundary when the clock is set.
static uint32_t secondsToNextWake() {
  uint32_t every = ROTATE_OPTIONS[rotateIndex()].seconds;
  if (!every) every = WAKE_INTERVAL_S;  // daily: still wake hourly to log
  if (!clockSet()) return every;
  time_t t = time(nullptr);
  return every - (uint32_t)(t % every) + 5;  // 5 s past the boundary, even if that's soon
}

static void goToSleep() {
  uint32_t secs = secondsToNextWake();
  prevAwakeMs = millis();
  sleepCount++;
  String until = String(secs) + "s";
  if (clockSet()) {
    time_t at = time(nullptr) + secs;
    struct tm lt;
    localtime_r(&at, &lt);
    char b[8];
    strftime(b, sizeof b, "%H:%M", &lt);
    until += String(" until ") + b;
  }
  // panel_sleep: keep (back panel shows Home while asleep), off (blank), or alt:
  // A/B power test, off during odd 3-hour blocks of local time (03-06, 09-12, ...).
  String ps = prefs.getString("panelsleep", "keep");
  bool panelOff = ps == "off";
  if (ps == "alt" && clockSet()) {
    time_t now = time(nullptr);
    struct tm lt;
    localtime_r(&now, &lt);
    panelOff = (lt.tm_hour / 3) % 2 == 1;
  }
  logEvent("sleep", until + " lp=" + String(lpMask()) + " panel=" + (panelOff ? "off" : "on"));
  Serial.printf("Deep sleep for %lu s (KEY wakes)\n", (unsigned long)secs);
  Serial.flush();
  if (panelOff) rlcd.RLCD_SleepIn();
  else rlcd.RLCD_LowPowerMode();
  delay(50);
  SD_MMC.end();
  holdPinsForSleep();
  // Keep the back panel's reset and chip-select high so it holds its image.
  // GPIO0 (a strapping pin) is only sampled at power-on/chip reset, not on a
  // deep-sleep wake, so holding it LOW here is safe.
  gpio_hold_en((gpio_num_t)41);
  gpio_hold_en((gpio_num_t)40);
  gpio_deep_sleep_hold_en();
  esp_sleep_enable_ext0_wakeup((gpio_num_t)KEY_PIN, 0);
  esp_sleep_enable_timer_wakeup((uint64_t)secs * 1000000ULL);
  esp_deep_sleep_start();
}

static bool maySleep() {
  return net == Net::Off && screen == Screen::Home && pendingShow < 0 && (validated || !verifyingUpdate) &&
         millis() - lastPress > SLEEP_AFTER_MS && !usbHost();
}

// ------------------------------------------------------------------ main

void setup() {
  for (int p : HELD_PINS) gpio_hold_dis((gpio_num_t)p);
  gpio_deep_sleep_hold_dis();
  DEV_Module_Init();
  DEV_Module_Exit();  // keep the e-paper unpowered until needed
  pinMode(KEY_PIN, INPUT_PULLUP);
  WiFi.mode(WIFI_OFF);
  setenv("TZ", TZ_INFO, 1);
  tzset();

  bootCount++;
  esp_sleep_wakeup_cause_t cause = esp_sleep_get_wakeup_cause();
  bool keyWake = cause == ESP_SLEEP_WAKEUP_EXT0;
  bool timerWake = cause == ESP_SLEEP_WAKEUP_TIMER;
  if (keyWake) wakeName = "key";
  else if (timerWake) wakeName = "timer";
  else if (esp_reset_reason() == ESP_RST_SW) wakeName = "restart";
  else if (esp_reset_reason() == ESP_RST_BROWNOUT) wakeName = "brownout";
  else if (esp_reset_reason() != ESP_RST_POWERON) wakeName = "reset";

  if (!keyWake && !timerWake) {  // cold boot: give a serial monitor a moment to attach
    uint32_t t0 = millis();
    while (!Serial && millis() - t0 < 1500) delay(10);
  }

  prefs.begin("frame", false);
  // Pairing code: persistent so the MCP registration keeps working across sessions.
  String code = prefs.getString("pair", "");
  if (code.length() != 4) code = prefs.getString("otacode", "");
  if (code.length() != 4) code = String(esp_random() % 10000 + 10000).substring(1);
  prefs.putString("pair", code);
  strncpy(pairCode, code.c_str(), sizeof pairCode);
  activeCollection = prefs.getString("collection", "");
  String quiet = quietPeripherals(!keyWake && !timerWake);

  mapBuf = (uint8_t *)ps_malloc(MAP_BYTES);
  SD_MMC.setPins(38, 21, 39);  // CLK, CMD, D0 (1-bit SD/MMC)
  sdOk = mapBuf && SD_MMC.begin("/sdcard", true);
  if (sdOk) scanLibrary();

  const esp_partition_t *run = esp_ota_get_running_partition();
  esp_ota_img_states_t state;
  verifyingUpdate = run && esp_ota_get_state_partition(run, &state) == ESP_OK && state == ESP_OTA_IMG_PENDING_VERIFY;

  logEvent(keyWake || timerWake ? "wake" : "boot",
           String(wakeName) + " prev_awake_s=" + String(prevAwakeMs / 1000) + (keyWake || timerWake ? "" : String(" fw=") + FW_VERSION + " " + quiet));
  prevAwakeMs = 0;

  rlcd.RLCD_Init();
  if (keyWake) {  // the press that woke us opens the menu
    screen = Screen::Menu;
    menuPos = 0;
  }
  redraw();
  lastPress = millis();
  if (keyWake) {
    while (digitalRead(KEY_PIN) == LOW) delay(5);  // don't let the waking press select anything
    delay(25);
  }
  Serial.printf("\nTrail frame fw %s on %s, SD %s, %u maps, %s (boot %lu)\n", FW_VERSION, run ? run->label : "?",
                sdOk ? "ok" : "missing", (unsigned)library.size(), wakeName, (unsigned long)bootCount);

  if (verifyingUpdate) {
    Serial.println("New firmware pending verification: rejoining Wi-Fi");
    wifiStart();
    return;
  }
  validated = true;  // already-valid image (USB flash or earlier OTA)
  if (rotateDue()) rotateMap();
  if (timerWake && !usbHost()) goToSleep();  // timer wake: nothing else to do
}

void loop() {
  if (verifyingUpdate && !validated) {
    if (net == Net::On) {
      esp_ota_mark_app_valid_cancel_rollback();
      validated = true;
      Serial.println("Updated firmware verified (Wi-Fi OK)");
      logEvent("ota-verified", FW_VERSION);
    } else if (millis() > VERIFY_DEADLINE_MS) {
      Serial.println("Updated firmware could not rejoin Wi-Fi: rolling back");
      esp_ota_mark_app_invalid_rollback_and_reboot();
    }
  }

  wifiTick();
  pollButton();

  // Back to Home after a while without presses (and refresh the battery reading).
  if (screen != Screen::Home && millis() - lastPress > UI_IDLE_MS) {
    screen = Screen::Home;
    redraw();
  } else if (screen == Screen::Home && net == Net::Off && millis() - lastDraw > 60000) {
    redraw();
  }

  if (millis() - lastLog > AWAKE_LOG_MS) logEvent("awake");  // kept awake (USB, Wi-Fi)
  static uint32_t lastRotateCheck = 0;
  if (millis() - lastRotateCheck > 60000) {
    lastRotateCheck = millis();
    if (net == Net::Off && rotateDue()) rotateMap();
  }
  usbHost();  // keep the USB latch fresh
  if (maySleep()) {
    if (rotateDue()) rotateMap();  // don't sleep through a change that's due
    else goToSleep();
  }
  delay(5);
}
