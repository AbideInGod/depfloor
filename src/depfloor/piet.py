"""Does a Piet program, which is a picture, mean the same to every interpreter?

There are no versions of Piet, but there are 20 colours. The effect of any other is
"implementation-dependent", says https://www.dangermouse.net/esoteric/piet.html.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Iterator
from pathlib import Path

from .api import Symbol
from .check import Finding, Result
from .metadata import ProjectError
from .usage import Usage

Colour = tuple[int, int, int]
SUFFIXES = {".png", ".gif"}
MAX_FILE = 16 * 1024 * 1024
MAX_PIXELS = 2_000_000
MAX_OTHERS = 50  # A picture with more colours that are not Piet's is just a picture.
# Where the parts of an interlaced PNG begin, and their steps, from left and from above.
ADAM7 = (
    *((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4)),
    *((0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)),
)
COLOURS: set[Colour] = {(0, 0, 0), (255, 255, 255)} | {
    (high if red else low, high if green else low, high if blue else low)
    for low, high in ((0xC0, 0xFF), (0, 0xFF), (0, 0xC0))
    for red in (0, 1)
    for green in (0, 1)
    for blue in (0, 1)
    if 0 < red + green + blue < 3
}


def find_programs(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    found = (p for p in root.rglob("*") if p.suffix.lower() in SUFFIXES and p.is_file())
    return sorted(p for p in found if p.resolve().is_relative_to(root.resolve()))


def read_rows(data: bytes) -> Iterator[list[Colour]]:
    """The colours of a picture, row by row. Raises ``ValueError`` if it cannot be read."""
    try:
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            yield from _read_png(data)
        elif data.startswith((b"GIF87a", b"GIF89a")):
            yield from _read_gif(data)
        else:
            raise ValueError("it is neither a PNG nor a GIF file")
    except (IndexError, struct.error, zlib.error) as exc:
        raise ValueError(f"the picture is damaged: {exc}") from exc


def _check_size(width: int, height: int) -> None:
    if not 0 < width * height <= MAX_PIXELS:
        raise ValueError(f"cannot read a picture of {width} x {height} pixels")


def _read_png(data: bytes) -> Iterator[list[Colour]]:
    packed, palette, position = [], b"", 8
    while position < len(data):
        length, kind = struct.unpack(">I4s", data[position : position + 8])
        content = data[position + 8 : position + 8 + length]
        position += length + 12
        if kind == b"IHDR":
            width, height, depth, colour, _, _, interlaced = struct.unpack(">IIBBBBB", content)
        elif kind == b"PLTE":
            palette = content
        elif kind == b"IDAT":
            packed.append(content)
        elif kind == b"IEND":
            break
    if not packed or data[12:16] != b"IHDR":
        raise ValueError("the picture is damaged: it lacks data")
    _check_size(width, height)
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(colour)
    if channels is None or depth not in (1, 2, 4, 8, 16) or (depth < 8 and channels > 1):
        raise ValueError("the picture is damaged: it has an unknown format")
    # An interlaced picture is several small ones: each has some columns of some rows.
    passes = ADAM7 if interlaced else ((0, 0, 1, 1),)
    parts = [
        (x, y, by_x, by_y, (width - x + by_x - 1) // by_x, (height - y + by_y - 1) // by_y)
        for x, y, by_x, by_y in passes
        if width > x and height > y
    ]
    bits = depth * channels
    wanted = sum(((columns * bits + 7) // 8 + 1) * rows for *_, columns, rows in parts)
    raw = zlib.decompressobj().decompress(b"".join(packed), wanted)
    if len(raw) < wanted:
        raise ValueError("the picture is damaged: it is incomplete")
    whole: list[list[Colour]] = [[(0, 0, 0)] * width for _ in range(height if interlaced else 0)]
    start = 0
    for x, y, by_x, by_y, columns, rows in parts:
        size = (columns * bits + 7) // 8
        before = bytearray(size)
        for number in range(rows):
            row = bytearray(raw[start + 1 : start + 1 + size])
            _unfilter(raw[start], row, before, max(1, bits // 8))
            start += size + 1
            before = row
            colours = _colours(row, columns, depth, colour, channels, palette)
            if interlaced:
                whole[y + number * by_y][x::by_x] = colours
            else:
                yield colours
    yield from whole


def _colours(
    row: bytearray, width: int, depth: int, colour: int, channels: int, palette: bytes
) -> list[Colour]:
    if depth >= 8:
        samples = bytes(row[:: depth // 8])
    else:
        ones, places = (1 << depth) - 1, range(8 - depth, -1, -depth)
        samples = bytes(byte >> place & ones for byte in row for place in places)[:width]
    if colour == 3:
        return [_entry(palette, sample) for sample in samples]
    if channels < 3:
        most = 255 if depth >= 8 else (1 << depth) - 1
        return [(v * 255 // most,) * 3 for v in samples[::channels]]
    return list(zip(*(samples[first::channels] for first in range(3)), strict=True))


def _entry(palette: bytes, index: int) -> Colour:
    return palette[3 * index], palette[3 * index + 1], palette[3 * index + 2]


def _unfilter(kind: int, row: bytearray, above: bytearray, step: int) -> None:
    if kind == 0:
        return
    if kind > 4:
        raise ValueError("the picture is damaged: it has an unknown filter")
    for i in range(len(row)):
        left = row[i - step] if i >= step else 0
        up = above[i]
        if kind == 1:
            guess = left
        elif kind == 2:
            guess = up
        elif kind == 3:
            guess = (left + up) // 2
        else:
            corner = above[i - step] if i >= step else 0
            by_left, by_up = abs(up - corner), abs(left - corner)
            by_corner = abs(left + up - 2 * corner)
            if by_left <= by_up and by_left <= by_corner:
                guess = left
            else:
                guess = up if by_up <= by_corner else corner
        row[i] = (row[i] + guess) & 255


def _read_gif(data: bytes) -> Iterator[list[Colour]]:
    """The first picture in the file."""
    flags, position = data[10], 13
    palette = b""
    if flags & 128:
        length = 3 << (flags & 7) + 1
        palette, position = data[position : position + length], position + length
    while data[position] == 0x21:  # An extension, such as a comment.
        position += 2
        while data[position]:
            position += data[position] + 1
        position += 1
    if data[position] != 0x2C:
        raise ValueError("the picture is damaged: there is no picture")
    width, height, flags = struct.unpack("<HHB", data[position + 5 : position + 10])
    _check_size(width, height)
    position += 10
    if flags & 128:
        length = 3 << (flags & 7) + 1
        palette, position = data[position : position + length], position + length
    bits, position = data[position], position + 1
    packed = bytearray()
    while data[position]:
        packed += data[position + 1 : position + 1 + data[position]]
        position += data[position] + 1
    pixels = _unpack(bytes(packed), bits, width * height)
    rows = [pixels[start : start + width] for start in range(0, len(pixels), width)]
    if flags & 64:  # The rows are in another order.
        order = [
            y for first, by in ((0, 8), (4, 8), (2, 4), (1, 2)) for y in range(first, height, by)
        ]
        rows = [row for _, row in sorted(zip(order, rows, strict=True))]
    for row in rows:
        yield [_entry(palette, index) for index in row]


def _unpack(packed: bytes, bits: int, wanted: int) -> bytes:
    """LZW, as in GIF files."""
    if not 1 <= bits <= 8:
        raise ValueError("the picture is damaged: it has an unknown format")
    clear = 1 << bits
    table = [bytes([i]) for i in range(clear)] + [b"", b""]
    out = bytearray()
    size, buffer, available = bits + 1, 0, 0
    before = b""
    for byte in packed:
        buffer |= byte << available
        available += 8
        while available >= size:
            code = buffer & (1 << size) - 1
            buffer >>= size
            available -= size
            if code == clear:
                del table[clear + 2 :]
                size, before = bits + 1, b""
                continue
            if code == clear + 1 or len(out) >= wanted:
                break
            if code < len(table):
                entry = table[code]
            elif code == len(table) and before:
                entry = before + before[:1]
            else:
                raise ValueError("the picture is damaged: it has an unknown code")
            out += entry
            if before and len(table) < 4096:
                table.append(before + entry[:1])
                if len(table) == 1 << size and size < 12:
                    size += 1
            before = entry
        else:
            continue
        break
    if len(out) < wanted:
        raise ValueError("the picture is damaged: it is incomplete")
    return bytes(out[:wanted])


def other_colours(data: bytes) -> dict[Colour, tuple[int, int]]:
    """Colours that are not Piet's, and the row and column of the first pixel of each."""
    found: dict[Colour, tuple[int, int]] = {}
    for line, row in enumerate(read_rows(data), 1):
        for colour in set(row) - COLOURS - found.keys():
            found[colour] = line, row.index(colour) + 1
        if len(found) > MAX_OTHERS:
            raise ValueError("it has too many other colours to be a Piet program")
    return found


def _written(colour: Colour) -> str:
    return "#{:02X}{:02X}{:02X}".format(*colour)


def _nearest(colour: Colour) -> Colour:
    def distance(other: Colour) -> int:
        return sum((a - b) ** 2 for a, b in zip(colour, other, strict=True))

    return min(sorted(COLOURS), key=distance)


def check(root: Path) -> Result:
    programs = find_programs(root)
    if not programs:
        raise ProjectError("no .png or .gif files found")
    result = Result()
    findings: dict[Colour, Finding] = {}
    for path in programs:
        try:
            if path.stat().st_size > MAX_FILE:
                raise ValueError("file is too large")
            others = other_colours(path.read_bytes())
        except (OSError, ValueError) as exc:
            result.unparsed.append((path, str(exc)))
            continue
        result.checked.append((path.name, "20 colours", "20 colours"))
        for colour, (line, column) in sorted(others.items(), key=lambda item: item[1]):
            name, near = _written(colour), _written(_nearest(colour))
            symbol = Symbol((name,))
            finding = findings.setdefault(
                colour, Finding("Piet", "20 colours", symbol, "undefined", name, near, None, [])
            )
            finding.usages.append(Usage(symbol, path, line, column))
    result.findings = list(findings.values())
    return result
