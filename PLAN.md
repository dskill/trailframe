# Trail Frame — Lydia's Birthday 2026

A wall-mounted, 3D-printed frame holding a 9.7" color e-ink map that changes every
day. A small reflective screen on the back is the control and debug panel.
Preloaded with a large library of real, carefully rendered maps: Bay Area hikes and
mountain-bike rides, ski routes, and places we want to go. Curated over time by Drew
through an AI agent that talks to the frame over MCP.

---

## 1. Hardware

| Part | Role | Key facts |
|---|---|---|
| Waveshare 9.7" e-Paper HAT+ (E), SKU 35923 | **The map** | E Ink Spectra 6: black, white, red, yellow, blue, green. 1120×784 (~140 DPI), active area 201.6×141.1 mm. ~30 s full refresh, no partial refresh. Holds image with zero power. SPI (+ DC, RST, BUSY, PWR). 0–50 °C. |
| Waveshare ESP32-S3-RLCD-4.2, SKU 33298 (have 2) | **The brain + back panel** | 4.2" reflective mono LCD 400×300, no backlight, no touch, fast refresh. ESP32-S3 N16R8 (16 MB flash, 8 MB PSRAM), Wi-Fi + BLE. RTC (PCF85063), SHTC3 temp/humidity, 2 mics + speaker, microSD, 18650 battery (included), 3 buttons, 2×8 header. |
| ESP32-S3 AMOLED 2.06 watch (have 2) | Optional extra | Not used to drive the frame (no free pins). Possible remote later. |
| ESP32-S3 camera board | Optional extra | Not in v1. |

### Wiring: RLCD header → e-paper HAT+

From the RLCD schematic (header P1):

| E-paper signal | RLCD header pin | GPIO |
|---|---|---|
| VCC | 1 | 3V3 |
| GND | 3 | GND |
| DIN (MOSI) | 7 | GPIO1 |
| CLK | 9 | GPIO2 |
| CS | 11 | GPIO3 |
| DC | 13 | GPIO17 |
| RST | 10 | GPIO43 (U0TXD; use USB-CDC for logs) |
| BUSY | 12 | GPIO44 (U0RXD) |
| PWR | 5 | GPIO0 (boot strap: fine as output after boot) |

The onboard RLCD uses its own SPI pins (GPIO11/12/40/41/5), so the two displays sit
on separate SPI hosts. GPIO18 is the user KEY button. Note that the schematic shows a
QMI8658C IMU footprint; check whether it's populated.

**Confirmed on hardware (2026-12-03):** the panel drives from this wiring with
Waveshare's driver; 3V3 handles the refresh; boot is fine with PWR on GPIO0. A full
map change takes ~51 s (5 s bit-banged transfer, ~36 s refresh, 9 s power-off).
Every free header pin except KEY (GPIO18) is now used. More controls need I2C
(SDA/SCL on the header, shared with the RTC and SHTC3), e.g. an I2C rotary encoder.

### Power
**Battery only: no outlet.** USB-C is just for charging. Budget (estimates until
measured): deep sleep with the RLCD showing ~0.2–1 mA; a daily map change ~0.1 mA
averaged; Wi-Fi on ~80–120 mA. So Wi-Fi is **off by default** and only runs in
user-started sessions (see below); a 20-minute session costs ~1% of an 18650.

---

## 2. Experience

- **Every morning** (RTC wake) the frame shows the next map from the active
  collection. The map itself carries the title, stats and profile.
- **Back panel** (the RLCD, mounted on the back; decided 2026-12-03: its 400×300
  mono screen can't compete with the e-paper, so no front caption):
  - browse maps (instant caption previews), pick one to show
  - choose the active collection / schedule
  - **Wi-Fi on/off**, with auto-off after **20 minutes** without activity
    (MCP requests and button presses reset the timer)
  - status/debug: hostname, IP, pairing code, countdown, battery, firmware
    version, last error
- **Controls**: v1 is a one-button menu on KEY (short = next, long = select).
  Later: an I2C rotary encoder + push on the header's SDA/SCL.
- **Collections and schedule**: e.g. default "Bay Area"; "January → Japan";
  "Ski season → Whistler / Palisades / Snoqualmie"; trip countdown rules.
- **Fully offline**: the library lives on microSD. Wi-Fi only during curation
  sessions (and optionally a time sync). Must keep working forever with no server.

---

## 3. Architecture

```
 Drew's laptop                                   The frame (ESP32-S3 RLCD)
 ┌─────────────────────────────┐   MCP (HTTP)   ┌────────────────────────────┐
 │ AI agent (Claude Code)      │ ─────────────▶ │ MCP server: list/preview/   │
 │  reads MCP instructions     │                │  schedule/caption tools,    │
 │  runs renderer from repo    │   HTTP POST    │  style guide + how-to text  │
 │  uploads finished maps ─────┼──────────────▶ │ /upload endpoint            │
 └─────────────────────────────┘                │ microSD library             │
        │                                       │ e-paper driver + label UI   │
        ▼                                       └────────────────────────────┘
 OpenStreetMap (Overpass), DEM tiles
```

- **The renderer does the drawing, not the agent and not the ESP32.** A versioned
  Python renderer in this repo turns real data (OSM trails, roads, water, parks,
  ski pistes, elevation) into a 6-color 1120×784 map with a fixed cartographic
  style. Agents choose *what* to map; the renderer ensures it looks right and
  every map is consistent. No AI image generation of maps (it invents geography).
- **Wi-Fi sessions.** Turned on from the back panel; the frame joins the home
  network as `trailframe.local` and shows its IP and a pairing code. The laptop
  agent connects (`claude mcp add --transport http trailframe http://trailframe.local/mcp`).
  The session ends after 20 idle minutes. Requests need the pairing code.
- **Firmware updates over Wi-Fi (OTA)** during a session, so the software can keep
  changing after the frame is sealed.
- **The ESP32 hosts content + instructions.** Its MCP server exposes the library
  (with small thumbnails so an agent can compare styles and avoid duplicates),
  scheduling and captions, and explains how to render and upload. Images go over a
  plain HTTP upload (`curl`), not through MCP tool arguments.
- **No external server required.** Drew's dedicated server is an optional later
  addition (remote curation, away-from-home updates). It would run the same
  renderer, so nothing is wasted.

### Data sources

- **OpenStreetMap**: trails (route relations such as `route=hiking|mtb|bicycle`,
  named ways), roads, water, parks, forest, peaks, places, ski pistes and lifts.
  The prototype queries the public Overpass API and caches responses in
  `renderer/cache/`. Public Overpass is unreliable for batch work (every public
  instance was down or at capacity during the first test session), so batch
  rendering should switch to **regional extracts** (Geofabrik `.osm.pbf` for
  NorCal, BC, Washington, Japan) queried locally, or to a private Overpass
  instance on Drew's server.
- **Elevation**: Mapzen Terrain Tiles (Terrarium PNGs on AWS open data), up to
  zoom 15, used for hillshade, contours, ocean mask, elevation profile, and gain.
- Attribution on every map: "© OpenStreetMap contributors" + terrain sources.

---

## 4. Data format (draft)

Each map on the SD card:

```
/maps/<collection>/<slug>/
  map.bin        # 1120×784, 4 bits/pixel, panel color codes, ready to stream
  map.png        # 6-color indexed PNG (source of truth, previews)
  thumb.png      # small preview for MCP / label
  meta.json
```

`meta.json`:

```json
{
  "id": "bay-area/dipsea",
  "title": "Dipsea Trail",
  "region": "Mill Valley → Stinson Beach, Marin",
  "activity": "hike",                // hike | mtb | ski | bike-tour | city | region
  "distance_km": 11.0,
  "elevation_gain_m": 670,
  "days": 1,
  "difficulty": "moderate",
  "note": "Finish at the beach. Bus back over the mountain.",
  "profile": [12, 40, 180, ...],     // downsampled elevation profile for the label
  "center": [37.90, -122.60],
  "bbox": [-122.65, 37.87, -122.52, 37.93],
  "sources": ["© OpenStreetMap contributors", "Elevation: Mapzen Terrain Tiles / USGS"],
  "renderer_version": "0.1.0"
}
```

`/collections.json` lists collections and schedule rules (date ranges, months,
trip countdowns).

---

## 5. Content: first collections

Draft lists. Edit freely; these are starting candidates.

### Bay Area: within ~1 hour of SF (hiking + mountain biking)

**Hiking**
- Marin: Dipsea Trail; Steep Ravine + Matt Davis loop; Mt Tam East Peak;
  Muir Woods / Ben Johnson; Tennessee Valley to beach; Marin Headlands Coastal
  Trail / Point Bonita; Angel Island perimeter; Cataract Falls
- Point Reyes (edge of 1 hr): Tomales Point; Bear Valley to Arch Rock;
  Chimney Rock
- SF / Peninsula: Lands End; Mori Point; Sweeney Ridge; Montara Mountain;
  Purisima Creek Redwoods; Windy Hill; Russian Ridge; Rancho San Antonio /
  Black Mountain; Castle Rock
- East Bay: Mission Peak; Mt Diablo summit; Sunol / Little Yosemite;
  Redwood Regional Park; Tilden / Wildcat Canyon; Huckleberry; Briones

**Mountain biking**
- Marin: China Camp; Camp Tamarancho (Fairfax; needs day pass); Mt Tam Old
  Railroad Grade / Eldridge Grade; Marin Headlands Bobcat–Miwok loop
- Peninsula / South Bay: El Corte de Madera Creek ("Skeggs"); Russian Ridge
  / Montebello; Water Dog Lake; Arastradero; Saratoga Gap / Skyline;
  Sierra Azul
- East Bay: Joaquin Miller / Redwood Regional; Tilden; Mt Diablo; Briones

### Ski routes

Resort maps with a featured run highlighted (OSM `piste:*` data).

- **Whistler Blackcomb**: Peak to Creek; Saudan Couloir; Spanky's Ladder bowls;
  Blackcomb Glacier; Symphony Bowl; Dave Murray Downhill; 7th Heaven
- **Palisades Tahoe**: KT-22; Headwall; Siberia Bowl; Granite Chief;
  Alpine Meadows: Sherwood, Scott Chute; the Base-to-Base gondola connection
- **Summit at Snoqualmie / Alpental**: Alpental International / Upper
  International; Summit West, Central, East; Silver Fir

### Japan: cycling (day rides + multi-day)

- **Shimanami Kaido**: Onomichi → Imabari, ~70 km over the island bridges (1–2 days)
- **Biwaichi**: Lake Biwa loop, ~200 km (2–3 days)
- **Tsukuba Kasumigaura Ring Ring Road**: ~180 km
- **Tokapuchi 400**: Tokachi, Hokkaido, ~400 km (multi-day)
- **Toyama Bay Cycling**: ~100 km, Alps-over-the-sea views
- **Pacific Cycling Road**: Chiba → Wakayama, ~1,400 km (multi-day; split into
  stage maps + one overview)
- **Awaji Island loop ("Awaichi")**: ~150 km
- **Shimanto River**: Kochi
- **Kibi Plain bicycle route**: Okayama (easy day)
- **Noto Peninsula / Izu Peninsula**: candidates

Multi-day rides get an overview map plus one map per stage; the label shows
"Stage 2 of 4".

---

## 6. Rendering style (v0 targets)

- **Palette** (Spectra 6): white = paper; black = labels, roads, contour index
  lines, frame; blue = water; green = parks / forest; red = the featured route;
  yellow = highlights (summits, trailheads, sun-facing slopes in the hillshade).
- **Crisp flat color** for vectors (no anti-aliasing; anti-aliasing turns into
  noise in 6 colors). **Dither only** the hillshade.
- Typography: one clean typeface; title cartouche in a corner; scale bar;
  north arrow; attribution line (required by OSM).
- Two previews per render: the exact 6-color image, and a "panel simulation"
  with the muted colors the real panel shows. Tune the palette against the real
  panel once it's on the bench.

---

## 7. Status and TODO

### Done (as of 2026-12-03)
- [x] **Renderer prototype**: `renderer/` turns OSM + elevation into 6-color maps
  (`map.png`, `preview_panel.png`, `map.bin`, `meta.json`, `thumb.png`). Test maps:
  Dipsea (hike), Whistler Peak to Creek (ski), Shimanami Kaido (multi-day bike).
- [x] **Panel bring-up**: RLCD header → HAT+ wiring works; color codes and pixel
  order confirmed against Waveshare's driver; full refresh ~51 s.
- [x] **Firmware** (`firmware/frame`, v0.4.0): maps on microSD; back-panel menu
  (Home with battery %, Browse, Collection, Wi-Fi, Info); Wi-Fi sessions with
  20-minute idle auto-off; persistent pairing code.
- [x] **Over-the-air updates** (`firmware/tools/ota.sh`): two OTA slots, new build
  must rejoin Wi-Fi within 60 s or it rolls back.
- [x] **MCP server on the frame**: status, list, preview (thumbnail), show, delete,
  add-map instructions; map upload endpoint; registered in Claude Code as
  `trailframe` (local scope, by hostname; IPv6 enabled so `.local` resolves fast).

### TODO: firmware
- [x] **Deep sleep + daily rotation + power log** (v0.5.0, 2026-12-06): sleeps 30 s
  after the last press (Wi-Fi off, no USB host); KEY wakes into the menu; hourly
  timer wake logs the battery; next map of the active collection daily from 6 am;
  NTP during Wi-Fi sessions; `/frame/power.csv`, `GET /log`, MCP `power_log`.
  (0.4.0 never slept: ~20% → 0% in about two days.)
- [ ] **Battery test running 2026-12-06**: see §7a below; check on 2026-12-07.
- [ ] **Verify sleep on battery**: back panel keeps its image in deep sleep, KEY wake
  is reliable, the hourly log shows the drain rate; then confirm the §1 estimates.
- [ ] **Clock survives power loss**: write NTP time to the PCF85063 RTC and read it at
  cold boot (find its I2C pins/address on the schematic).
- [ ] **Schedules**: month → collection ("January → Japan"), trip countdowns.
- [ ] **Faster e-paper transfer**: hardware SPI instead of bit-banging (5 s → <1 s);
  don't block on the 9 s power-off.
- [ ] **BOOT button cuts panel power** (GPIO0 = e-paper PWR): fix on the adapter
  board, or ignore BOOT presses during a refresh.
- [ ] Optional: Wi-Fi setup portal instead of `secrets.h`; I2C rotary encoder for
  the back panel; check whether the QMI8658 IMU is populated.

### 7a. Battery test (started 2026-12-06, v0.5.2)

**Why:** v0.4.0 never slept and went from ~20% to 0% in about two days. v0.5.x deep-sleeps,
so we need real numbers before trusting the "months per charge" estimate in §1.

**Setup (restarted 2026-12-06 ~15:00 PT on 0.5.3**: 0.5.2 skipped the first hour because of the
"first day with a clock" rule, fixed): firmware 0.5.3; `rotate=hourly` and
`collection=all` (3 maps) via `POST /settings`; battery 87% (4.08 V) with USB attached.
Drew then unplugs USB and turns Wi-Fi off. The frame wakes on the hour, puts the next
map on the e-paper (~50 s), logs, and deep-sleeps. About 24 refreshes a day, against
1 a day in normal use.

**What to watch by eye:** after the board sleeps, the back panel should keep showing
Home (ST7305 low-power mode, RST/CS pins held). If it goes blank or garbled, the
pin hold or low-power command needs fixing.

**Test intervals (v0.6.0):** back panel Menu → Map change: Daily (6 am) / Every hour /
Every 10 min / Every 5 min (also `POST /settings?rotate=...`). Use 5 or 10 min to check
wake and refresh quickly; use hourly overnight for drain numbers; set Daily when done.

**Checking back (2026-12-07):**
1. On the frame: KEY → menu → Wi-Fi. Then `curl -4 "http://trailframe.local/log?lines=500"`
   (or the MCP `power_log` tool) and `/status`.
2. Sanity checks: `usb` column 0 throughout (USB high means it was charging or kept awake);
   `wake` lines say `timer` with `prev_awake_s` around 55–60 when it refreshed and a few
   seconds otherwise; `rotate` and `show-done` once an hour; no `brownout` or `reset`.
3. Numbers:
   - Total drain: battery_mv at the first `sleep` vs now, over the elapsed hours.
   - Awake time per hour: sum of `prev_awake_s`. Awake cost is roughly 40–60 mA × that time;
     an e-paper refresh adds the panel's draw.
   - Use the mV drop over a quiet stretch (Wi-Fi off, no presses) to separate sleep drain
     from refresh drain. The Li-ion curve is flat around 3.7–3.9 V, so treat % as rough;
     several days of data are better than one.
   - Project normal use: 1 refresh/day + 24 short hourly wakes + sleep.
4. Then: `curl -4 -X POST "http://trailframe.local/settings?code=NNNN&rotate=daily"`
   (or keep hourly another day for more data). Record the results in §1.

**Results, night of 2026-12-06 (log: `notes/power-2026-12-07.csv`):** hourly wakes ran
21:36–07:00 without a miss; refresh 51–52 s; no resets. Battery 76% → 69% (4.002 → 3.960 V
at wake) in ~10 h: about 0.7%/h, roughly 6 days per charge. Awake time is only ~52 s/h,
so most of the drain happens in deep sleep: an estimated 10–15 mA (should be < 1 mA).
Suspects: an LED, the SD card, the HAT on always-on 3V3, the regulator or audio amp;
the RLCD itself is unlikely (ST7305 idles at tens of µA).
Planned (Drew agreed, not yet started): an automated sleep-current session. Meter in
series with the battery on the mA jack (check its fuse rating first), a camera on the
display (Mac has ffmpeg + FaceTime/iPhone cameras: `ffmpeg -f avfoundation -i "0"`).
Test firmware steps through configs on timer wakes every 2–3 min, Wi-Fi off the whole
run (fuse), logging which config is active; Claude photographs the meter during each
sleep. Configs: RLCD LPM vs sleep-in; HAT signal pins floating vs held; SD lines/idle;
audio codec/amp off (find pins); RTC-domain power options. Physical-only checks (HAT
unplugged, SD out, LEDs) if those don't explain it.
Next: measure sleep current with a multimeter in series with the battery, then with the
HAT unplugged, the SD card out, and `POST /settings?panel_sleep=off` (v0.6.1: RLCD off in
sleep; `keep` restores the always-on back panel).

**No-meter A/B (v0.7.0, 2026-12-07):** the multimeter can't reach the battery terminals,
so instead: turn every sleep-current saving on and repeat last night's run (rotate=hourly,
Wi-Fi off, USB unplugged) to compare against the 0.7%/h baseline. Savings, as bits of
`POST /settings?lp=N` (default 15 = all):
1 HAT (hold e-paper PWR GPIO0 + signal pins LOW; GPIO0's pull-up likely kept the HAT
powered), 2 amp (PA enable GPIO46 LOW), 4 codecs (ES8311 0x18 + ES7210 0x40 powered down,
SHTC3 0x70 asleep), 8 SD lines held. The cold-boot log line includes an I2C scan.
Board pins from Waveshare's examples: I2C 13/14, I2S mclk 16 bclk 9 ws 45 din 10 dout 8.
Reading it: refreshes cost roughly 2 mA averaged; if the rate drops to ~0.1%/h the
sleep drain is fixed. If it helps, bisect with `lp` (one night each, or a few hours
apiece with rotate=daily so only sleep counts).

**Early result (2026-12-07 13:00):** v0.7.0 savings made no visible difference
(~7.5 mV/h at wake vs ~4.7 mV/h the night before; a fix would be < 1 mV/h).
**A/B test 1 (v0.7.1, started 2026-12-07 ~13:10):** `panel_sleep=alt` turns the back
panel fully off (ST7305 sleep-in) during odd 3-hour blocks of local time (15-18, 21-24,
03-06, 09-12) and keeps it in low-power mode otherwise; `rotate=daily` so no refreshes
muddy it. Each sleep line logs `panel=on|off`. Compare the mV slope per block; if the
off blocks are clearly flatter, the RLCD is the drain. Next: unplug the HAT for a block.
Changed at Drew's request (2026-12-07 ~13:15): `panel_sleep=off` (always blank in sleep) for
a faster signal against today's 10:00-12:52 panel-on data (~7.5 mV/h). Switch to `alt`
or `keep` afterwards.

**Result of test 1 (2026-12-08, log `notes/power-2026-12-08.csv`):** 17:00 → 07:00, Wi-Fi off,
panel off, lp=15, one refresh at 06:00: 3.900 → 3.843 V at wake = **~4.1 mV/h**, about 0.8%/h.
The 06-07 night (hourly refreshes, panel on, lp=0) was ~4.2 mV/h. So the RLCD, the codecs,
the amp, the SD lines and GPIO0 together change nothing, and refreshes are a small share:
nearly all the drain is sleep current from something firmware doesn't control (~6 days per
charge). Next, physical checks: unplug the e-paper HAT for a night, look for a lit LED in a
dark room, then the SD card out. If the HAT is it, switch its 3V3 with a load switch/MOSFET
driven by a GPIO.

**Likely cause found (2026-12-08, schematic):** the board's 3.3 V buck-boost U13 TPS63020 has
EN, VINA and **PS/SYNC tied to VIN**. PS/SYNC high turns its power-save mode off (forced PWM),
which costs a few mA at no load, whatever the firmware does. Another owner reports 6-7 mA
in deep sleep (waveshareteam/ESP32-S3-RLCD-4.2 issue #10, no Waveshare reply). Also on
VSYS: RT9193 LDO for A3V3 (~90 uA), BAT_ADC divider 200k+100k (~13 uA), and a battery LED
(R31 1.2k + LED + R41 1k via Q5 AO3400) worth checking by eye. Fix options: (a) lift
TPS63020 pin 13 and tie it to GND (fine-pitch VSON); (b) a TPL5110-style timer that cuts
battery power between wakes; (c) feed 3V3 from our own low-Iq regulator.
Correction (2026-12-08): the timer idea is NOT simple. The board won't start from battery alone
(issue #2): either the S8261 protection needs a charger to re-enable, or the U3 power latch needs KEY.
Test: USB unplugged, pull and reinsert the battery, press KEY. If it wakes, a timer could pulse KEY;
if not, any switch must sit after the protection and latch (trace cut). So (a) the pin-13 mod is first
choice; also lift R41 if the battery LED glows in sleep.
Alternatives researched (2026-12-08): no Waveshare board has a proven low sleep current. PhotoPainter
(AXP2101) users report ~2-2.8 mA (trmnl-firmware PR #737); ESP32-S3-ePaper-13.3E6 uses the same
ETA6098 + TPS63020 and only supports the 13.3" panel; e-Paper ESP32 Driver Board measured 1.4 mA,
0.7 mA without its LED (forum.arduino.cc/t/1198944). Proven option: Seeed XIAO ESP32-S3, 13.4 uA
measured (qoitech.com/blog/esp32-s3-c3-c6-sleep-power-consumption) wired to the HAT, plus a small
e-paper as the back panel. Keep HAT RST low in sleep (its level shifter draws otherwise).
XIAO variants (Seeed wiki table, 3.8 V deep sleep): ESP32-S3 14 uA (forum-measured ~9 uA), Plus 33.5 uA,
**Sense 3 mA** (camera LDOs always on, PWDN tied to 3V3; ~1 month on our cell, so skip it). Plain SD
breakouts idle ~2 mA: switch the SD (and HAT) power with a load switch from one GPIO.
Sources: wiki.seeedstudio.com/xiao_esp32s3_getting_started, forum.seeedstudio.com/t/271258, /t/274705, /t/276753
**Discharge result (2026-12-12, log `notes/power-2026-12-12.csv`), corrected:** the 4.13 V reading on 12-07
was a brief USB top-up (surface charge), not a full cell; it read 3.96 V/68% before and 3.92 V/63% after.
Clean stretch: 12-08 08:04 (3.843 V, ~48%; Drew remembers ~40%) to 12-12 00:00 (3.555 V, ~7%): 88 h,
~33-41% of 2600 mAh = 860-1070 mAh, so **~10-12 mA average**, incl. ~88 hourly refreshes (~125 mAh);
**sleep ~9-11 mA**. % is voltage-derived, so a full-charge-to-empty run would pin it down. No resets.
Projections at ~11 mA: 18650 alone ~9-10 days; 20 Ah 1S pack ~10 weeks; Voltaic V75 ~6 weeks total.
**Decision (Drew, 2026-12-08): v1 = this RLCD frame + a 10,000 mAh power bank, aiming for ~1 month per
charge; v2 (later, swapped in after the birthday) = XIAO ESP32-S3 (base or Plus) + switched SD/HAT, ~1 year.**
The firmware only stays awake for a USB host (SOF frames), so a power bank lets it sleep normally. The bank
must stay on at ~15-20 mA (always-on / low-current mode); check by the log holding ~4.1-4.2 V for days.
**v2 board pick (2026-12-08): ESP32-S3 PowerFeather V2** (docs.powerfeather.dev; Elecrow/Tindie). Deep sleep
~19-24 uA measured with a PPK2 on battery; switchable 3V3 rail (1 A) to power the HAT + SD only during refresh;
MAX17260 fuel gauge (real battery %); BQ25628E charger, 18650 profiles; 23 GPIO; 8 MB flash + 2 MB PSRAM;
JST PH battery lead. No microSD: add a 3.3 V SPI breakout on the switched rail. Waveshare's ESP32-S3 catalog
has no board with a stated low sleep current (survey 2026-12-08); XIAO ESP32-S3 (14 uA) is the runner-up
(only 11 pins, needs its own load switch and battery divider).
Travel run (2026-12-08 ~08:00 onward): left as is (fw 0.7.1, rotate=daily, panel off, lp=15), battery 48%,
expected to run flat in ~2-3 days; the time-to-empty in /log gives the average current.
Battery is a DMEGC INR18650-26E (2600 mAh nominal, 2500 min). At ~0.8%/h that is roughly
15-20 mA, more than the 6-7 mA reported, so something besides the TPS63020 may also draw
(LED, HAT): keep the LED and HAT checks. A bigger cell can't fix it (best 18650s ~3500 mAh).
Sources:
- 6-7 mA deep sleep report: https://github.com/waveshareteam/ESP32-S3-RLCD-4.2/issues/10
- Won't start from battery until USB is plugged in once (protection circuit; matters for a
  timer that cuts power): https://github.com/waveshareteam/ESP32-S3-RLCD-4.2/issues/2
- Board schematic: https://files.waveshare.com/wiki/ESP32-S3-RLCD-4.2/ESP32-S3-RLCD-4.2-schematic.pdf
- Bare 9.7" Spectra 6 panel standby <0.01 uA: https://www.waveshare.com/9.7inch-e-paper-e.htm

**If the drain looks too high, things to try:** wake every 3–6 h instead of hourly (the
daily map only needs one wake); skip the RLCD redraw on timer wakes; check whether the
RLCD in low-power mode or the SD card dominates sleep current (a USB power meter on
the battery leads gives the real sleep current).

### TODO: renderer and content
- [ ] **Local OSM data** (Geofabrik extracts or a private Overpass) before batch
  rendering; public Overpass failed repeatedly.
- [ ] **Coastlines from OSM** instead of the DEM sea mask (islands look blobby).
- [ ] **Ski maps**: whole-mountain view with the featured run highlighted; Peak to
  Creek distance is short (OSM Upper/Lower pieces don't connect).
- [ ] **Labels**: end towns at the map edge get dropped (Mill Valley, Imabari).
- [ ] **Fonts**: bundle open-license fonts (currently macOS Avenir / Hiragino).
- [ ] **Palette tuning** against the real panel (green tint, stipple density).
- [ ] Drop caption rendering (the back panel now uses `meta.json` instead).
- [ ] **Batch specs**: the full lists in §5 (Bay Area hiking + MTB, Whistler,
  Palisades, Snoqualmie, Japan rides with stage maps for multi-day routes).
- [ ] Personal notes on maps (`note` in specs).

### TODO: hardware and enclosure
- [ ] **Soldered pigtail**: 2×8 right-angle male header (2.54 mm) + heat shrink;
  optional spare GH1.25 9-pin pigtail. Continuity-check, especially pins 1↔3.
- [ ] Optional: small adapter PCB (header ↔ GH1.25, PWR off GPIO0, encoder port).
- [ ] **Enclosure**: thin frame for the panel + HAT; RLCD and 18650 on the back
  (back panel is the control/debug screen); KEY plunger; USB-C reachable for
  charging and recovery; ribbon strain relief; wall mount; battery access.
- [x] **Test RLCD plate** (2026-12-06): `enclosure/rlcd_plate.py` → `enclosure/out/rlcd_plate.stl`;
  8×6 in × 3 mm, glued to the frame's backing board; RLCD on M2 brass standoffs
  (holes countersunk on the glue side for flat-head M2), wire slot under the RLCD,
  optional corner screws. Test fit, then decide laser-cut vs printed for the final.
- [x] **8×10 portrait backing board** (2026-12-06): `enclosure/backing_board.py` →
  `enclosure/out/backing_board.stl`, 202.5×253×3 mm (fits the X1C's 256 mm bed, no brim).
  Front: 0.6 mm locating pocket for the panel (active area centered for the mat).
  Through-window for the ribbon fold + HAT (generous: hole positions unmeasured).
  RLCD on M2 standoffs beside it, countersunk under the panel. Back: RLCD outline, up arrow.
- [x] **Mat covers some pixels**: measured 2026-12-07 against the Peak to Creek render;
  the mat hides 0/20/12/37 px (left/top/right/bottom) of the 784x1120 canvas
  (`MAT_*` and `SAFE` in renderer/src/trailmap/render.py). Text and QR stay inside SAFE.
- [ ] **Dark mat** (Drew, 2026-12-07): the white mat out-contrasts the e-paper. Replace with
  black or charcoal (black-core mat board, so the bevel isn't a white line). Keep the same
  window size and position so the SAFE numbers still hold, or re-measure after.
- [x] **French cleat + spacers** (2026-12-07): `enclosure/cleat.py` → `cleat_frame.stl`,
  `cleat_wall.stl`, `spacer.stl` (×2). 12 mm off the wall; #4×1" screws into the moulding.
- [ ] Print and hang: the RLCD stands ~1/4" proud of the frame's back. Frame: 3/4"
  deep, 1/2" wide moulding all round (measured 2026-12-07). Bumpers of
  that depth at the bottom corners (printed or stacked felt) plus a hanger that clears it.
- [ ] Test-fit: panel in pocket, HAT through the window (then tighten it), frame clips
  still close over 3 mm, wall bumpers at the bottom corners (~stack depth) so it hangs flat.

### TODO: gift
- [ ] Final content pass, schedule for her (e.g. upcoming trips), gift wrap.

## 8. Open questions

- ~~Portrait or landscape?~~ **Portrait** (decided 2026-12-06): maps drawn 784×1120, panel
  turned 90° clockwise with the ribbon on the left (seen from the front). Verified on
  the panel 2026-12-06.
- Distances in Japan: miles/feet like everywhere else, or km/m to match signs?
- Weather: probably not (Wi-Fi is off by default); revisit if wanted.
- Which personal notes / memories to attach to which trails.
