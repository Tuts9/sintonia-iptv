"""Gera windows/sintonia.ico a partir do SVG (o Windows não usa SVG como ícone de programa)."""
import struct
from pathlib import Path

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf

root = Path(__file__).resolve().parent.parent
images = []
for size in (16, 24, 32, 48, 64, 128, 256):
    pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_size(str(root / "sintonia" / "sintonia.svg"), size, size)
    images.append((size, bytes(pixbuf.save_to_bufferv("png", [], [])[1])))
offset, head, body = 6 + 16 * len(images), struct.pack("<HHH", 0, 1, len(images)), b""
for size, png in images:
    head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset + len(body))
    body += png
(root / "windows" / "sintonia.ico").write_bytes(head + body)
