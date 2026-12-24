# ruff: noqa: INP001 - a standalone script beside the icons it writes, not a package
"""Regenerate the bricksmith desktop icons with the standard library only.

The app mark is a rounded tile in the DESIGN.md primary teal carrying two light bricks. The tray
icons are one per state, and each state has its own shape as well as its own color, so color never
carries the state alone: all clear is a filled disc, attention a triangle, critical a diamond,
running a ring, unknown a square with a question mark, nothing set up an outlined square with a dash and offline a
ring crossed by a bar.
Run from anywhere: ``python3 make_icons.py``; it writes beside itself.
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

HERE = Path(__file__).resolve().parent
Color = tuple[int, int, int]
Pixel = tuple[int, int, int, int]
CLEAR: Pixel = (0, 0, 0, 0)

PRIMARY: Color = (0x0F, 0x76, 0x6E)
LIGHT: Color = (0xCC, 0xFB, 0xEF)
AMBER: Color = (0xB4, 0x53, 0x09)
RED: Color = (0xB9, 0x1C, 0x1C)
BLUE: Color = (0x1D, 0x4E, 0xD8)
GRAY: Color = (0x78, 0x71, 0x6C)
STONE: Color = (0x57, 0x53, 0x4E)
WHITE: Color = (0xFF, 0xFF, 0xFF)


def _app(u: float, v: float) -> Pixel:
    """Return the app tile: a rounded square with two bricks."""
    corner = 0.3
    du, dv = max(abs(u) - (0.92 - corner), 0.0), max(abs(v) - (0.92 - corner), 0.0)
    if math.hypot(du, dv) > corner:
        return CLEAR
    top = -0.5 < u < 0.5 and -0.45 < v < -0.08  # noqa: PLR2004 - geometry of the mark
    bottom = (-0.75 < u < -0.05 or 0.05 < u < 0.75) and 0.08 < v < 0.45  # noqa: PLR2004
    return (*LIGHT, 255) if top or bottom else (*PRIMARY, 255)


def _disc(u: float, v: float) -> Pixel:
    r = math.hypot(u, v)
    if r > 0.9:  # noqa: PLR2004
        return CLEAR
    return (*WHITE, 255) if r > 0.78 else (*PRIMARY, 255)  # noqa: PLR2004


def _triangle(u: float, v: float) -> Pixel:
    inside = -0.85 < v < 0.8 and abs(u) < (v + 0.85) * 0.58  # noqa: PLR2004
    if not inside:
        return CLEAR
    mark = abs(u) < 0.1 and (-0.3 < v < 0.3 or 0.45 < v < 0.62)  # noqa: PLR2004
    return (*WHITE, 255) if mark else (*AMBER, 255)


def _diamond(u: float, v: float) -> Pixel:
    d = abs(u) + abs(v)
    if d > 0.95:  # noqa: PLR2004
        return CLEAR
    mark = abs(u) < 0.1 and (-0.5 < v < 0.15 or 0.3 < v < 0.48)  # noqa: PLR2004
    return (*WHITE, 255) if mark else (*RED, 255)


def _ring(u: float, v: float) -> Pixel:
    r = math.hypot(u, v)
    return (*BLUE, 255) if 0.55 < r < 0.9 else CLEAR  # noqa: PLR2004


def _question(u: float, v: float) -> Pixel:
    corner = 0.3
    edge = math.hypot(max(abs(u) - (0.88 - corner), 0.0), max(abs(v) - (0.88 - corner), 0.0))
    if edge > corner:
        return CLEAR
    r, turn = math.hypot(u, v + 0.22), math.atan2(v + 0.22, u)
    hook = 0.2 < r < 0.42 and not math.pi / 2 < turn < math.pi * 0.95  # noqa: PLR2004 - open at its lower left
    stem = abs(u) < 0.11 and (0.1 < v < 0.36 or 0.48 < v < 0.68)  # noqa: PLR2004
    return (*WHITE, 255) if edge > corner - 0.1 or hook or stem else (*STONE, 255)


def _dash(u: float, v: float) -> Pixel:
    corner = 0.3
    edge = math.hypot(max(abs(u) - (0.88 - corner), 0.0), max(abs(v) - (0.88 - corner), 0.0))
    if edge > corner:
        return CLEAR
    inner = max(abs(u), abs(v)) < 0.68  # noqa: PLR2004
    bar = abs(u) < 0.4 and abs(v) < 0.1  # noqa: PLR2004
    return (*WHITE, 255) if inner and not bar else (*GRAY, 255)


def _offline(u: float, v: float) -> Pixel:
    r = math.hypot(u, v)
    bar = abs(u - v) < 0.18 and r < 0.9  # noqa: PLR2004
    return (*GRAY, 255) if bar or 0.6 < r < 0.9 else CLEAR  # noqa: PLR2004


#: The tray icon of each state.
TRAY: dict[str, Callable[[float, float], Pixel]] = {
    "ok": _disc, "attention": _triangle, "critical": _diamond, "running": _ring,
    "unknown": _question, "unset": _dash, "offline": _offline,
}  # fmt: skip


def rgba(size: int, shape: Callable[[float, float], Pixel]) -> bytes:
    """Return the raw RGBA pixels of ``shape`` drawn at ``size`` square."""
    out = bytearray()
    for y in range(size):
        for x in range(size):
            out.extend(shape((2 * x + 1) / size - 1, (2 * y + 1) / size - 1))
    return bytes(out)


def png(size: int, shape: Callable[[float, float], Pixel]) -> bytes:
    """Return a PNG of ``shape`` at ``size`` square."""
    pixels = rgba(size, shape)
    stride = size * 4
    raw = b"".join(b"\x00" + pixels[y * stride : (y + 1) * stride] for y in range(size))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def ico(sizes: list[int]) -> bytes:
    """Return a Windows icon holding the app mark at every size in ``sizes``."""
    images = [png(s, _app) for s in sizes]
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for size, data in zip(sizes, images, strict=True):
        dim = 0 if size >= 256 else size  # noqa: PLR2004 - 0 means 256 in the ICO directory
        out += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return out + b"".join(images)


def main() -> None:
    """Write every icon beside this script."""
    for name, size in (("32x32.png", 32), ("128x128.png", 128), ("128x128@2x.png", 256), ("icon.png", 512)):
        (HERE / name).write_bytes(png(size, _app))
    (HERE / "icon.ico").write_bytes(ico([16, 32, 48, 256]))
    for state, shape in TRAY.items():
        (HERE / f"tray-{state}.png").write_bytes(png(64, shape))


if __name__ == "__main__":
    main()
