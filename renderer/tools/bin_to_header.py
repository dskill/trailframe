"""Convert a rendered map.bin into a C header for firmware tests.

Usage: uv run python tools/bin_to_header.py out/bay-area/dipsea/map.bin ../firmware/epd-test/map_dipsea.h MAP_DIPSEA
"""

import sys
from pathlib import Path

src, dst, name = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
b = src.read_bytes()
if len(b) != 1120 * 784 // 2:
    sys.exit(f"{src} is {len(b)} bytes, expected {1120 * 784 // 2}")
lines = [
    f"// Generated from {src} (1120x784, 4bpp panel codes) by renderer/tools/bin_to_header.py",
    "#pragma once",
    "#include <stdint.h>",
    f"const uint8_t {name}[{len(b)}] = {{",
]
lines += ["  " + ",".join(f"0x{x:02x}" for x in b[i : i + 32]) + "," for i in range(0, len(b), 32)]
lines.append("};")
dst.write_text("\n".join(lines) + "\n")
print(f"wrote {dst} ({len(b)} bytes of image data)")
