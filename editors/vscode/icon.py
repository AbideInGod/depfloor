"""Draw icon.png: layers of versions, and a mark at the lowest one that works."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

SIZE = 128
SCALE = 4  # Draw larger and shrink, for smooth edges.
BACK = (23, 51, 43)
# left, top, right, bottom, colour
BARS = [
    (28, 28, 100, 42, (120, 214, 178)),
    (28, 50, 100, 64, (74, 168, 134)),
    (28, 72, 100, 86, (42, 127, 98)),
    (20, 95, 108, 101, (255, 196, 84)),
]


def inside(x: float, y: float, box: tuple[float, ...], radius: float) -> bool:
    left, top, right, bottom = box
    dx = max(left + radius - x, x - (right - radius), 0)
    dy = max(top + radius - y, y - (bottom - radius), 0)
    return bool(dx * dx + dy * dy <= radius * radius)


def colour(x: float, y: float) -> tuple[int, int, int, int]:
    if not inside(x, y, (0, 0, SIZE, SIZE), 24):
        return (0, 0, 0, 0)
    for *box, fill in BARS:
        if inside(x, y, tuple(box), 3):
            return (*fill, 255)
    return (*BACK, 255)


def pixel(column: int, row: int) -> bytes:
    steps = [(i + 0.5) / SCALE for i in range(SCALE)]
    parts = [colour(column + dx, row + dy) for dy in steps for dx in steps]
    alpha = sum(p[3] for p in parts)
    if not alpha:
        return bytes(4)
    mixed = [round(sum(p[i] * p[3] for p in parts) / alpha) for i in range(3)]
    return bytes([*mixed, round(alpha / len(parts))])


def png() -> bytes:
    rows = (b"\0" + b"".join(pixel(x, y) for x in range(SIZE)) for y in range(SIZE))
    chunks = [
        (b"IHDR", struct.pack(">2I5B", SIZE, SIZE, 8, 6, 0, 0, 0)),
        (b"IDAT", zlib.compress(b"".join(rows), 9)),
        (b"IEND", b""),
    ]
    data = b"\x89PNG\r\n\x1a\n"
    for name, body in chunks:
        data += struct.pack(">I", len(body)) + name + body
        data += struct.pack(">I", zlib.crc32(name + body))
    return data


if __name__ == "__main__":
    Path(__file__).with_name("icon.png").write_bytes(png())
