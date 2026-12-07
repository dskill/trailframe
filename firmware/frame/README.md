# frame: trail frame firmware

E-paper wiring and Arduino settings are the same as `../epd-test/README.md`.
Libraries (pinned, ≥ 4 weeks old when chosen): Adafruit GFX 1.13.0, Adafruit BusIO
1.17.4, ArduinoJson 7.4.3. Core: esp32 3.3.12. CLI: arduino-cli 1.5.1 in ~/.local/bin.

## Back panel (KEY button: short press = next item, long press ≥ 0.7 s = select)
- **Home**: battery %, the map on the frame (name, description, stats), the active
  collection, Wi-Fi state (code, IP, countdown when on). Any press opens the menu.
- **Menu**: Browse maps · Collection · Map change (daily at 6 am / hourly / every 10 or 5 min for testing) · Wi-Fi on/off · Info · Back.
- **Browse**: one map at a time; long press puts it on the e-paper (~50 s).
- Returns to Home after 30 s without a press.

## Power (v0.5.0)
- With Wi-Fi off, 30 s after the last press the board **deep-sleeps**; the back panel
  keeps showing Home (low-power mode). **KEY wakes it straight into the menu.**
- A timer wakes it every hour (on the hour once the clock is set) to log the battery
  and redraw Home, then it sleeps again.
- **Daily map**: from 6 am local time, once a day, the next map of the active
  collection goes on the e-paper. Needs the clock, which NTP sets during any Wi-Fi
  session; it survives deep sleep but not power loss. The first day with a clock
  is skipped so the map doesn't change unexpectedly.
- It never sleeps while a computer is attached over USB (USB frames seen within 3 s).
- **Power log**: `/frame/power.csv` on the SD card, one line per event
  (`boot`, `wake` with how long the previous wake lasted, `sleep`, `awake` every 10 min
  while kept awake, `show-start/done`, `wifi-start/on/off/fail`, `rotate`). Columns:
  time, uptime_s, boot, event, battery_mv, battery_pct, usb, detail. Read it with
  `GET /log?lines=N` or the MCP tool `power_log`. Rotated to `power.old.csv` at 512 KB.

## Maps on the microSD card
`/frame/maps/<collection>/<slug>/` holding `map.bin`, `meta.json`, `thumb.png`
(`caption.bin` from older renders is ignored). The firmware scans this at boot and after uploads. To load a card from
the Mac: `cd renderer && uv run python tools/sync_sd.py "/Volumes/NO NAME" --all`.

## Wi-Fi session
1. `cp secrets.example.h secrets.h` and fill in your network (gitignored).
2. Menu → Wi-Fi (long press). The back panel shows `trailframe.local`, the IP, the **pairing code**
   (persistent) and a 20-minute countdown. Any request or button press resets it.
3. HTTP (pairing code as `?code=NNNN` or header `X-Pair-Code`; `/status` needs none):
   - `GET    /status` JSON: firmware, slot, battery, SD, current map, clock, boot/wake
   - `GET    /log?lines=N` power log (CSV)
   - `POST   /settings?rotate=daily|hourly|10min|5min&collection=<id>|all`
   - `POST   /mcp` MCP server (JSON-RPC over HTTP)
   - `POST   /maps?id=<collection/slug>` multipart: `map.bin meta.json [thumb.png]`
   - `DELETE /maps?id=...`, `POST /show?id=...`, `GET /thumb?id=...`
   - `POST   /update` multipart field `firmware`

IPv6 is enabled so mDNS answers AAAA queries; without it macOS spends ~5 s per
`trailframe.local` lookup (enough to time out MCP clients).

## MCP
Registered for this project (local scope):
```
claude mcp add --transport http trailframe http://trailframe.local/mcp --header "X-Pair-Code: NNNN"
```
Tools: `frame_status`, `list_maps`, `get_map_preview` (thumbnail image + meta),
`show_map`, `delete_map`, `power_log`, `add_map_instructions`. Only works while a Wi-Fi session is on.

## Updating firmware over Wi-Fi
```
firmware/tools/ota.sh NNNN
```
The new build goes into the other OTA slot, then on first boot rejoins Wi-Fi with the
same code and only keeps itself once it's back online. If it can't within 60 s, the
bootloader rolls back. Other failures need USB (`../epd-test/README.md`), so keep
the USB-C port reachable.
