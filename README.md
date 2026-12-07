# Trail Frame

A battery-powered wall frame that shows trail maps on a 9.7" six-color e-paper panel
(Waveshare Spectra 6, 1120×784), driven by a Waveshare ESP32-S3-RLCD-4.2 mounted on
the back as a control panel. Maps are rendered from OpenStreetMap and elevation data
(never AI-generated): Bay Area hikes and rides, Whistler / Palisades / Snoqualmie ski
routes, Japan cycling. A birthday gift for Lydia, 2026.

- `PLAN.md`: design, hardware, power budget, status and TODO (start here)
- `content/<slug>/entry.json`: one entry per map (route, title, links, note). The single
  source for both the frame and the website; `content/site.json` holds the site name,
  base URL and collection names
- `renderer/`: Python map renderer. Frame + site files:
  `cd renderer && uv run python tools/styles.py --export ridgelines ../content/*/entry.json`
- `site/`: static site builder (`python3 site/build.py` writes `docs/`, which GitHub Pages
  serves at https://dskill.github.io/trailframe/). Each map's QR code opens its page
- `firmware/frame/`: the frame's firmware (SD map library, back-panel menu, Wi-Fi
  sessions, MCP server, OTA updates, deep sleep, power log); see its README
- `firmware/epd-test/`: first-light test and wiring notes
- `enclosure/`: printable parts (`uv run enclosure/rlcd_plate.py`)
