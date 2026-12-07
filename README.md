# Trail Frame

A battery-powered wall frame that shows trail maps on a 9.7" six-color e-paper panel
(Waveshare Spectra 6, 1120×784), driven by a Waveshare ESP32-S3-RLCD-4.2 mounted on
the back as a control panel. Maps are rendered from OpenStreetMap and elevation data
(never AI-generated): Bay Area hikes and rides, Whistler / Palisades / Snoqualmie ski
routes, Japan cycling. A birthday gift for Lydia, 2026.

- `PLAN.md`: design, hardware, power budget, status and TODO (start here)
- `renderer/`: Python map renderer (`uv run trailmap render specs/...`)
- `firmware/frame/`: the frame's firmware (SD map library, back-panel menu, Wi-Fi
  sessions, MCP server, OTA updates, deep sleep, power log); see its README
- `firmware/epd-test/`: first-light test and wiring notes
- `enclosure/`: printable parts (`uv run enclosure/rlcd_plate.py`)
