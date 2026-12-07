# Pixem
# Copyright 2024 - Ricardo Quesada

"""Image encoding, PETSCII bitmap text rendering, SVG icons, and geometry helpers."""

import base64
import logging
import math

from PySide6.QtCore import QBuffer, QByteArray, QFile, QIODevice, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

logger = logging.getLogger(__name__)


def qimage_to_base64_string(image: QImage | None, fmt: str = "PNG") -> str | None:
    """Encodes a ``QImage`` as a Base64 string.

    Args:
        image: The ``QImage`` to encode, or None.
        fmt: Image format name (e.g., ``"PNG"``, ``"JPEG"``). Defaults to ``"PNG"``.

    Returns:
        A Base64-encoded image string, None if ``image`` is None, or an empty
        string if encoding fails.
    """
    if image is None:
        logger.info("Image is None, returning None")
        return None

    try:
        byte_array = QByteArray()
        buffer = QBuffer(byte_array)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, fmt)
        return base64.b64encode(byte_array.data()).decode("utf-8")
    except (TypeError, ValueError, RuntimeError, AttributeError, OSError) as exc:
        logger.error("Error encoding QImage: %s", exc)
        return ""


def base64_string_to_qimage(base64_string: str) -> QImage:
    """Decodes a Base64 string to a ``QImage``.

    Args:
        base64_string: Base64-encoded image payload.

    Returns:
        Decoded ``QImage``, or a null ``QImage`` if decoding fails.
    """
    try:
        image_bytes = base64.b64decode(base64_string)
        qimage = QImage()
        qimage.loadFromData(QByteArray(image_bytes))
        return qimage
    except (ValueError, TypeError, RuntimeError) as exc:
        logger.error("Error decoding Base64 string: %s", exc)
        return QImage()


# Table taken from Contiki OS:
# https://github.com/contiki-os/contiki/blob/master/core/lib/petsciiconv.c
# fmt: off
_ASCII_TO_PETSCII_TABLE = (
    0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x14, 0x09, 0x0D, 0x11, 0x93, 0x0A, 0x0E, 0x0F,
    0x10, 0x0B, 0x12, 0x13, 0x08, 0x15, 0x16, 0x17, 0x18, 0x19, 0x1A, 0x1B, 0x1C, 0x1D, 0x1E, 0x1F,
    0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x29, 0x2A, 0x2B, 0x2C, 0x2D, 0x2E, 0x2F,
    0x30, 0x31, 0x32, 0x33, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3A, 0x3B, 0x3C, 0x3D, 0x3E, 0x3F,
    0x40, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE, 0xCF,
    0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA, 0x5B, 0x5C, 0x5D, 0x5E, 0x5F,
    0xC0, 0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49, 0x4A, 0x4B, 0x4C, 0x4D, 0x4E, 0x4F,
    0x50, 0x51, 0x52, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5A, 0xDB, 0xDD, 0xDD, 0x5E, 0xDF,
)
# fmt: on


def _ascii_to_petscii_screencode(ascii_chr: str) -> int | None:
    """Converts a single ASCII character to its Commodore 64 screen code.

    Args:
        ascii_chr: Single-character string to convert.

    Returns:
        C64 screen code as an integer, or None if ``ascii_chr`` is not a single
        7-bit ASCII character.
    """
    if len(ascii_chr) != 1:
        logger.warning("Invalid ASCII value: %s", ascii_chr)
        return None

    ascii_val = ord(ascii_chr)
    if ascii_val >= 128:
        return None

    petscii = _ASCII_TO_PETSCII_TABLE[ascii_val]

    # Convert PETSCII to screen code (http://sta.c64.org/cbm64pettoscr.html).
    if petscii <= 31:
        petscii += 128
    elif petscii <= 63:
        pass
    elif petscii <= 95:
        petscii -= 64
    elif petscii <= 127:
        petscii -= 32
    elif petscii <= 159:
        petscii += 64
    elif petscii <= 191:
        petscii -= 64
    elif petscii <= 254:
        petscii -= 128
    else:
        petscii = 94

    return petscii


def text_to_qimage(text: str | None, font_path: str | None, color_name: str) -> QImage | None:
    """Renders text into a ``QImage`` using an 8x8 raw bitmap font file.

    Args:
        text: String to render, or None.
        font_path: Path or Qt resource path to the 8x8 bitmap font file, or None.
        color_name: Hex color string (e.g., ``"#RRGGBB"``).

    Returns:
        Rendered ``QImage`` on a transparent background, or None if ``text`` or
        ``font_path`` is empty/None or the font file cannot be opened.
    """
    if not text or not font_path:
        return None

    color = QColor(color_name)
    image = QImage(len(text) * 8, 8, QImage.Format_ARGB32)
    image.fill(Qt.transparent)

    file = QFile(font_path)
    if not file.open(QIODevice.OpenModeFlag.ReadOnly):
        logger.warning("text_to_qimage: Invalid file %s", font_path)
        return None

    try:
        data = bytes(file.readAll())
    finally:
        file.close()

    for char_idx, char in enumerate(text):
        screencode = _ascii_to_petscii_screencode(char)
        if screencode is None:
            continue
        data_offset = screencode * 8
        if data_offset + 8 > len(data):
            logger.warning("text_to_qimage: Font %s truncated at offset %d", font_path, data_offset)
            continue
        for offset_y in range(8):
            row_byte = data[data_offset + offset_y]
            for x in range(8):
                if row_byte & (1 << (7 - x)):
                    image.setPixel(x + char_idx * 8, offset_y, color.rgb())
    return image


def create_icon_from_svg(svg_path: str, size: int = 32) -> QIcon | None:
    """Creates a square ``QIcon`` from an SVG file or Qt resource path.

    Args:
        svg_path: Path or Qt resource path to the SVG asset.
        size: Icon width and height in pixels.

    Returns:
        Rendered ``QIcon``, or None if the SVG cannot be loaded.
    """
    renderer = QSvgRenderer(svg_path)
    if not renderer.isValid():
        logger.error("Invalid SVG resource: %s", svg_path)
        return None

    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()

    return QIcon(pixmap)


def rotated_rectangle_dimensions(
    width: float, height: float, angle_degrees: float
) -> tuple[float, float]:
    """Calculates the axis-aligned bounding box of a rotated rectangle.

    Args:
        width: Original rectangle width.
        height: Original rectangle height.
        angle_degrees: Rotation angle in degrees.

    Returns:
        Tuple ``(new_width, new_height)`` of the rotated bounding box.
    """
    angle_radians = math.radians(angle_degrees)
    cos_theta = math.cos(angle_radians)
    sin_theta = math.sin(angle_radians)

    new_width = abs(width * cos_theta) + abs(height * sin_theta)
    new_height = abs(width * sin_theta) + abs(height * cos_theta)

    return new_width, new_height


def contrast_text_color(color: QColor) -> str:
    """Returns ``"#000000"`` or ``"#ffffff"`` for legible text over ``color``.

    Composites ``color`` over a white background using its alpha channel before
    computing perceived luminance so translucent light/dark swatches remain readable.

    Args:
        color: Background swatch color.

    Returns:
        Hex foreground color string (``"#000000"`` or ``"#ffffff"``).
    """
    alpha = color.alphaF()
    r = alpha * color.red() + (1.0 - alpha) * 255.0
    g = alpha * color.green() + (1.0 - alpha) * 255.0
    b = alpha * color.blue() + (1.0 - alpha) * 255.0
    luminance = 0.299 * r + 0.587 * g + 0.114 * b
    return "#000000" if luminance >= 140.0 else "#ffffff"
