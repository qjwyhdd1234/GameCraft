"""Generate multi-resolution Apple .icns icon from PNG with macOS HIG optical padding."""

from __future__ import annotations

import io
from pathlib import Path
import struct
import sys

from PIL import Image

# Standard modern macOS ICNS PNG chunk types (macOS 10.7+ through Sequoia/M4)
_ICNS_CHUNKS: list[tuple[bytes, int]] = [
    (b"icp4", 16),
    (b"icp5", 32),
    (b"icp6", 64),
    (b"ic07", 128),
    (b"ic08", 256),
    (b"ic09", 512),
    (b"ic10", 1024),
]


def build_icns(src_png: Path, out_icns: Path) -> None:
    im = Image.open(src_png).convert("RGBA")
    # Crop transparent border so we can apply consistent ~86% macOS Dock optical margin
    bbox = im.getbbox()
    if bbox:
        im = im.crop(bbox)

    master_size = 1024
    inner_size = int(round(master_size * 0.86))
    master = Image.new("RGBA", (master_size, master_size), (0, 0, 0, 0))
    fitted = im.resize((inner_size, inner_size), Image.Resampling.LANCZOS)
    offset = (master_size - inner_size) // 2
    master.paste(fitted, (offset, offset), fitted)

    body = bytearray()
    for tag, px in _ICNS_CHUNKS:
        resized = master if px == master_size else master.resize((px, px), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        resized.save(buf, format="PNG", optimize=True)
        png_bytes = buf.getvalue()
        body.extend(tag)
        body.extend(struct.pack(">I", 8 + len(png_bytes)))
        body.extend(png_bytes)

    total_len = 8 + len(body)
    out_icns.parent.mkdir(parents=True, exist_ok=True)
    with open(out_icns, "wb") as fh:
        fh.write(b"icns")
        fh.write(struct.pack(">I", total_len))
        fh.write(body)


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else (root / "assets" / "dreamcraft_icon.png")
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else (root / "assets" / "dreamcraft.icns")
    build_icns(src, dst)
    print(f"Generated {dst} ({dst.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
