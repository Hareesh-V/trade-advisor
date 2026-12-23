"""Pure-Python 64x64 RGBA .ico generator for Groww TradeLab (zero external dependencies)."""
from __future__ import annotations

import struct
from pathlib import Path


def create_ico(out_path: Path, size: int = 64) -> None:
    pixels = bytearray(size * size * 4)  # BGRA bottom-up for BMP/ICO

    for y in range(size):
        # y=0 is top in logical coords; BMP stores bottom-up
        for x in range(size):
            # Rounded square mask (radius=14)
            cx = max(14 - x, 0, x - (size - 15))
            cy = max(14 - y, 0, y - (size - 15))
            dist2 = cx * cx + cy * cy
            if dist2 > 14 * 14:
                a = 0
                b = g = r = 0
            else:
                # Diagonal teal-to-blue gradient
                t = (x + y) / float(2 * (size - 1))
                r = int(0 + t * 56)
                g = int(208 - t * 20)
                b = int(156 + t * 92)
                a = 255

                # Subtle dark inner card
                margin = 7
                if margin <= x < size - margin and margin <= y < size - margin:
                    icx = max(15 - x, 0, x - (size - 16))
                    icy = max(15 - y, 0, y - (size - 16))
                    if icx * icx + icy * icy <= 8 * 8:
                        r, g, b = 12, 19, 32

                # Draw 3 bullish ascending candlesticks inside
                candles = [
                    (19, 30, 46, 35, 44, (244, 63, 94)),   # red candle
                    (32, 22, 42, 26, 38, (16, 185, 129)),  # green candle
                    (45, 14, 34, 18, 30, (56, 189, 248)),  # cyan breakout candle
                ]
                for px, wick_t, wick_b, body_t, body_b, (cr, cg, cb) in candles:
                    if abs(x - px) <= 1 and wick_t <= y <= wick_b:
                        r, g, b = cr, cg, cb
                    if abs(x - px) <= 4 and body_t <= y <= body_b:
                        r, g, b = cr, cg, cb

            by = (size - 1 - y) * size * 4 + x * 4
            pixels[by + 0] = b
            pixels[by + 1] = g
            pixels[by + 2] = r
            pixels[by + 3] = a

    # AND mask (1 bit per pixel, padded to 4-byte rows)
    row_bytes = ((size + 31) // 32) * 4
    and_mask = b"\x00" * (row_bytes * size)

    # BITMAPINFOHEADER (40 bytes); height is 2*size for XOR+AND masks in ICO
    bmp_header = struct.pack(
        "<IIIHHIIIIII",
        40,
        size,
        size * 2,
        1,
        32,
        0,
        len(pixels) + len(and_mask),
        0,
        0,
        0,
        0,
    )
    image_data = bmp_header + bytes(pixels) + and_mask

    # ICONDIR + ICONDIRENTRY
    ico_dir = struct.pack("<HHH", 0, 1, 1)
    ico_entry = struct.pack(
        "<BBBBHHII",
        size,
        size,
        0,
        0,
        1,
        32,
        len(image_data),
        6 + 16,
    )
    out_path.write_bytes(ico_dir + ico_entry + image_data)
    print(f"Created icon: {out_path} ({len(ico_dir + ico_entry + image_data)} bytes)")


if __name__ == "__main__":
    create_ico(Path(__file__).resolve().parent / "tradelab.ico")
