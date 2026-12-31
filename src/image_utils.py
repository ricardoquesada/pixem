# Pixem
# Copyright 2024 - Ricardo Quesada

"""Image encoding, PETSCII bitmap text rendering, SVG icons, and geometry helpers."""

import base64
import logging
import math
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from PySide6.QtCore import QBuffer, QByteArray, QFile, QIODevice, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QGuiApplication,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
)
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
        if not image.save(buffer, fmt):
            logger.warning("Failed to encode QImage with format %r", fmt)
            return ""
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


def _paint_glyph_export(painter: QPainter, fg: QColor) -> None:
    pen = QPen(fg, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    # Tray at bottom
    path = QPainterPath()
    path.moveTo(2.5, 10.5)
    path.lineTo(2.5, 13.5)
    path.lineTo(13.5, 13.5)
    path.lineTo(13.5, 10.5)
    painter.drawPath(path)
    # Upward export arrow
    painter.drawLine(QPointF(8.0, 10.0), QPointF(8.0, 2.5))
    arrow = QPainterPath()
    arrow.moveTo(4.8, 5.7)
    arrow.lineTo(8.0, 2.5)
    arrow.lineTo(11.2, 5.7)
    painter.drawPath(arrow)


def _paint_glyph_pixel_view(painter: QPainter, fg: QColor) -> None:
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    painter.setPen(Qt.PenStyle.NoPen)
    muted = QColor(fg)
    muted.setAlpha(110)
    for row in range(3):
        for col in range(3):
            color = fg if (row + col) % 2 == 0 else muted
            painter.fillRect(QRectF(2.0 + col * 4.2, 2.0 + row * 4.2, 3.6, 3.6), color)


def _paint_glyph_realistic_stitch(painter: QPainter, fg: QColor) -> None:
    # Diagonal satin thread stitches
    pen = QPen(fg, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    for offset in (0.0, 3.8, 7.6):
        painter.drawLine(QPointF(2.5 + offset, 12.5), QPointF(6.0 + offset, 3.5))


def _paint_glyph_technical_stitch(painter: QPainter, fg: QColor) -> None:
    pen = QPen(fg, 1.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    nodes = (
        QPointF(2.5, 12.0),
        QPointF(5.5, 4.5),
        QPointF(10.0, 10.5),
        QPointF(13.5, 3.5),
    )
    painter.drawPolyline(QPolygonF(nodes))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(fg))
    for node in nodes:
        painter.drawEllipse(node, 1.5, 1.5)


def _paint_glyph_jump_stitches(painter: QPainter, fg: QColor) -> None:
    pen = QPen(fg, 1.35, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    arc = QPainterPath()
    arc.moveTo(3.0, 11.0)
    arc.quadTo(8.0, 2.0, 13.0, 11.0)
    painter.drawPath(arc)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(fg))
    painter.drawRect(QRectF(1.5, 10.0, 3.0, 3.0))
    painter.drawRect(QRectF(11.5, 10.0, 3.0, 3.0))


def _paint_glyph_stitch_player(painter: QPainter, fg: QColor) -> None:
    pen = QPen(fg, 1.35, Qt.PenStyle.SolidLine)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(QRectF(1.8, 1.8, 12.4, 12.4))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(fg))
    triangle = QPolygonF([QPointF(6.3, 4.8), QPointF(11.4, 8.0), QPointF(6.3, 11.2)])
    painter.drawPolygon(triangle)


def _paint_glyph_reorder(painter: QPainter, fg: QColor) -> None:
    pen = QPen(fg, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    # Three stacked bars on the left
    painter.drawLine(QPointF(2.0, 4.0), QPointF(8.0, 4.0))
    painter.drawLine(QPointF(2.0, 8.0), QPointF(8.0, 8.0))
    painter.drawLine(QPointF(2.0, 12.0), QPointF(8.0, 12.0))
    # Up/down arrow on the right
    painter.drawLine(QPointF(12.0, 3.0), QPointF(12.0, 13.0))
    painter.drawPolyline(QPolygonF([QPointF(10.0, 5.2), QPointF(12.0, 3.0), QPointF(14.0, 5.2)]))
    painter.drawPolyline(QPolygonF([QPointF(10.0, 10.8), QPointF(12.0, 13.0), QPointF(14.0, 10.8)]))


def _paint_glyph_edit_partition(painter: QPainter, fg: QColor) -> None:
    pen = QPen(fg, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    # Pencil body angled from top-right to bottom-left
    pencil = QPolygonF(
        [
            QPointF(11.8, 2.2),
            QPointF(13.8, 4.2),
            QPointF(6.0, 12.0),
            QPointF(3.2, 12.8),
            QPointF(4.0, 10.0),
        ]
    )
    painter.drawPolygon(pencil)
    painter.drawLine(QPointF(9.8, 4.2), QPointF(11.8, 6.2))


def _paint_glyph_delete(painter: QPainter, fg: QColor) -> None:
    pen = QPen(fg, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    # Trash lid and handle
    painter.drawLine(QPointF(2.8, 4.2), QPointF(13.2, 4.2))
    painter.drawLine(QPointF(6.2, 2.4), QPointF(9.8, 2.4))
    # Can body
    body = QPolygonF(
        [
            QPointF(4.2, 4.2),
            QPointF(5.0, 13.5),
            QPointF(11.0, 13.5),
            QPointF(11.8, 4.2),
        ]
    )
    painter.drawPolyline(body)
    painter.drawLine(QPointF(6.8, 6.8), QPointF(6.8, 11.2))
    painter.drawLine(QPointF(9.2, 6.8), QPointF(9.2, 11.2))


def _paint_glyph_flood_fill(painter: QPainter, fg: QColor) -> None:
    pen = QPen(fg, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    # Tilted paint bucket body
    bucket = QPolygonF(
        [
            QPointF(3.0, 8.2),
            QPointF(7.6, 3.6),
            QPointF(11.6, 7.6),
            QPointF(7.0, 12.2),
        ]
    )
    painter.drawPolygon(bucket)
    # Bucket handle arc
    handle = QPainterPath()
    handle.moveTo(5.6, 5.6)
    handle.quadTo(6.2, 2.0, 9.2, 4.4)
    painter.drawPath(handle)
    # Pouring paint droplet on the right
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(fg))
    droplet = QPainterPath()
    droplet.moveTo(12.6, 9.0)
    droplet.quadTo(14.3, 11.8, 12.6, 13.6)
    droplet.quadTo(10.9, 11.8, 12.6, 9.0)
    painter.drawPath(droplet)


def _paint_glyph_color_replace(painter: QPainter, fg: QColor) -> None:
    pen = QPen(fg, 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    # Source swatch (top-left, outlined)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(QRectF(2.2, 2.2, 5.4, 5.4), 1.0, 1.0)
    # Target swatch (bottom-right, filled)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(fg))
    painter.drawRoundedRect(QRectF(8.4, 8.4, 5.4, 5.4), 1.0, 1.0)
    # Swap/replace arrow from top-right to target
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    arrow = QPainterPath()
    arrow.moveTo(9.4, 3.5)
    arrow.quadTo(13.2, 3.5, 13.2, 6.8)
    painter.drawPath(arrow)
    painter.drawPolyline(QPolygonF([QPointF(11.5, 5.6), QPointF(13.2, 7.0), QPointF(14.6, 5.4)]))


def _paint_glyph_zoom_fit(painter: QPainter, fg: QColor) -> None:
    pen = QPen(fg, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    # Four corner brackets
    corners = (
        (QPointF(2.2, 5.4), QPointF(2.2, 2.2), QPointF(5.4, 2.2)),
        (QPointF(10.6, 2.2), QPointF(13.8, 2.2), QPointF(13.8, 5.4)),
        (QPointF(13.8, 10.6), QPointF(13.8, 13.8), QPointF(10.6, 13.8)),
        (QPointF(5.4, 13.8), QPointF(2.2, 13.8), QPointF(2.2, 10.6)),
    )
    for pts in corners:
        painter.drawPolyline(QPolygonF(pts))
    # Centered inner frame
    painter.drawRect(QRectF(5.4, 5.4, 5.2, 5.2))


def _paint_glyph_change_color(painter: QPainter, fg: QColor) -> None:
    pen = QPen(fg, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    # Outer ring with half-filled swatch center representing color replacement
    painter.drawEllipse(QRectF(2.2, 2.2, 11.6, 11.6))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(fg))
    wedge = QPainterPath()
    wedge.moveTo(8.0, 8.0)
    wedge.arcTo(QRectF(4.4, 4.4, 7.2, 7.2), 45.0, 180.0)
    wedge.closeSubpath()
    painter.drawPath(wedge)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(QRectF(4.4, 4.4, 7.2, 7.2))


def _set_round_stroke(painter: QPainter, fg: QColor, width: float = 1.35) -> QPen:
    pen = QPen(fg, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    return pen


def _paint_glyph_open(painter: QPainter, fg: QColor) -> None:
    _set_round_stroke(painter, fg)
    # Folder back with top-left tab
    back = QPainterPath()
    back.moveTo(2.0, 13.0)
    back.lineTo(2.0, 4.0)
    back.lineTo(6.2, 4.0)
    back.lineTo(7.6, 5.6)
    back.lineTo(13.0, 5.6)
    back.lineTo(13.0, 7.4)
    painter.drawPath(back)
    # Open angled front flap
    flap = QPolygonF(
        [
            QPointF(2.0, 13.0),
            QPointF(4.0, 7.4),
            QPointF(14.2, 7.4),
            QPointF(12.2, 13.0),
        ]
    )
    painter.drawPolygon(flap)


def _paint_glyph_save(painter: QPainter, fg: QColor) -> None:
    _set_round_stroke(painter, fg)
    # Outer floppy silhouette with beveled top-right corner
    body = QPolygonF(
        [
            QPointF(2.5, 2.5),
            QPointF(11.3, 2.5),
            QPointF(13.5, 4.7),
            QPointF(13.5, 13.5),
            QPointF(2.5, 13.5),
        ]
    )
    painter.drawPolygon(body)
    # Top metal shutter and bottom label area
    painter.drawRect(QRectF(5.0, 2.5, 5.4, 3.6))
    painter.drawRect(QRectF(4.6, 8.6, 6.8, 4.9))


def _paint_glyph_add_image(painter: QPainter, fg: QColor) -> None:
    _set_round_stroke(painter, fg)
    painter.drawRoundedRect(QRectF(2.2, 2.5, 11.6, 11.0), 1.2, 1.2)
    # Mountain horizon inside frame
    mountains = QPolygonF(
        [
            QPointF(2.6, 12.6),
            QPointF(6.2, 8.2),
            QPointF(8.8, 10.8),
            QPointF(10.8, 8.8),
            QPointF(13.4, 12.6),
        ]
    )
    painter.drawPolyline(mountains)
    # Sun dot
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(fg))
    painter.drawEllipse(QRectF(4.4, 4.4, 2.4, 2.4))


def _paint_glyph_add_text(painter: QPainter, fg: QColor) -> None:
    _set_round_stroke(painter, fg, 1.5)
    # Serif-style capital T
    painter.drawLine(QPointF(3.0, 3.2), QPointF(13.0, 3.2))
    painter.drawLine(QPointF(3.0, 3.2), QPointF(3.0, 4.8))
    painter.drawLine(QPointF(13.0, 3.2), QPointF(13.0, 4.8))
    painter.drawLine(QPointF(8.0, 3.2), QPointF(8.0, 13.0))
    painter.drawLine(QPointF(6.0, 13.0), QPointF(10.0, 13.0))


def _paint_glyph_duplicate(painter: QPainter, fg: QColor) -> None:
    _set_round_stroke(painter, fg)
    # Back offset frame (top and left edges visible)
    back = QPainterPath()
    back.moveTo(5.6, 10.2)
    back.lineTo(2.4, 10.2)
    back.lineTo(2.4, 2.4)
    back.lineTo(10.2, 2.4)
    back.lineTo(10.2, 5.6)
    painter.drawPath(back)
    # Front duplicated card
    painter.drawRoundedRect(QRectF(5.6, 5.6, 8.0, 8.0), 1.0, 1.0)


def _paint_glyph_undo(painter: QPainter, fg: QColor) -> None:
    _set_round_stroke(painter, fg, 1.4)
    # Curved arrow sweeping right-and-down from top-left arrowhead
    arc = QPainterPath()
    arc.moveTo(3.2, 6.2)
    arc.cubicTo(6.2, 3.2, 12.8, 4.2, 12.8, 9.0)
    arc.cubicTo(12.8, 11.4, 10.8, 12.8, 8.2, 12.8)
    painter.drawPath(arc)
    painter.drawPolyline(QPolygonF([QPointF(3.0, 3.0), QPointF(3.0, 6.4), QPointF(6.4, 6.4)]))


def _paint_glyph_redo(painter: QPainter, fg: QColor) -> None:
    painter.save()
    painter.translate(16.0, 0.0)
    painter.scale(-1.0, 1.0)
    _paint_glyph_undo(painter, fg)
    painter.restore()


def _paint_glyph_zoom_reset(painter: QPainter, fg: QColor) -> None:
    _set_round_stroke(painter, fg)
    painter.drawRoundedRect(QRectF(2.0, 3.0, 12.0, 10.0), 1.4, 1.4)
    # Crisp vector "1:1" strokes inside the frame
    painter.drawLine(QPointF(5.2, 5.5), QPointF(5.2, 10.5))
    painter.drawLine(QPointF(4.2, 6.5), QPointF(5.2, 5.5))
    painter.drawLine(QPointF(10.8, 5.5), QPointF(10.8, 10.5))
    painter.drawLine(QPointF(9.8, 6.5), QPointF(10.8, 5.5))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(fg))
    painter.drawEllipse(QRectF(7.3, 6.0, 1.4, 1.4))
    painter.drawEllipse(QRectF(7.3, 8.8, 1.4, 1.4))


def _paint_glyph_lock(painter: QPainter, fg: QColor) -> None:
    _set_round_stroke(painter, fg, 1.4)
    # Padlock shackle arch
    shackle = QPainterPath()
    shackle.moveTo(5.2, 7.2)
    shackle.lineTo(5.2, 5.2)
    shackle.cubicTo(5.2, 2.8, 10.8, 2.8, 10.8, 5.2)
    shackle.lineTo(10.8, 7.2)
    painter.drawPath(shackle)
    # Padlock body
    painter.drawRoundedRect(QRectF(3.6, 7.2, 8.8, 6.4), 1.2, 1.2)
    # Keyhole dot
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(fg))
    painter.drawEllipse(QRectF(7.2, 9.6, 1.6, 1.6))


def _paint_glyph_move_up(painter: QPainter, fg: QColor) -> None:
    _set_round_stroke(painter, fg, 1.6)
    painter.drawLine(QPointF(8.0, 12.6), QPointF(8.0, 3.6))
    painter.drawPolyline(QPolygonF([QPointF(4.2, 7.2), QPointF(8.0, 3.4), QPointF(11.8, 7.2)]))


def _paint_glyph_move_down(painter: QPainter, fg: QColor) -> None:
    _set_round_stroke(painter, fg, 1.6)
    painter.drawLine(QPointF(8.0, 3.4), QPointF(8.0, 12.4))
    painter.drawPolyline(QPolygonF([QPointF(4.2, 8.8), QPointF(8.0, 12.6), QPointF(11.8, 8.8)]))


def _paint_glyph_stop(painter: QPainter, fg: QColor) -> None:
    _set_round_stroke(painter, fg, 1.4)
    painter.setBrush(QBrush(fg))
    painter.drawRoundedRect(QRectF(4.0, 4.0, 8.0, 8.0), 1.2, 1.2)


_GLYPH_PAINTERS: Mapping[str, Callable[[QPainter, QColor], None]] = MappingProxyType(
    {
        "export": _paint_glyph_export,
        "pixel_view": _paint_glyph_pixel_view,
        "realistic_stitch": _paint_glyph_realistic_stitch,
        "technical_stitch": _paint_glyph_technical_stitch,
        "jump_stitches": _paint_glyph_jump_stitches,
        "stitch_player": _paint_glyph_stitch_player,
        "reorder": _paint_glyph_reorder,
        "edit_partition": _paint_glyph_edit_partition,
        "delete": _paint_glyph_delete,
        "flood_fill": _paint_glyph_flood_fill,
        "color_replace": _paint_glyph_color_replace,
        "zoom_fit": _paint_glyph_zoom_fit,
        "change_color": _paint_glyph_change_color,
        "open": _paint_glyph_open,
        "save": _paint_glyph_save,
        "add_image": _paint_glyph_add_image,
        "add_text": _paint_glyph_add_text,
        "duplicate": _paint_glyph_duplicate,
        "undo": _paint_glyph_undo,
        "redo": _paint_glyph_redo,
        "zoom_reset": _paint_glyph_zoom_reset,
        "lock": _paint_glyph_lock,
        "move_up": _paint_glyph_move_up,
        "move_down": _paint_glyph_move_down,
        "stop": _paint_glyph_stop,
    }
)

TOOLBAR_GLYPH_KINDS: frozenset[str] = frozenset(_GLYPH_PAINTERS)


def create_toolbar_glyph_icon(kind: str, size: int = 16) -> QIcon:
    """Creates a crisp, palette-aware vector glyph ``QIcon`` using ``QPainter``.

    Args:
        kind: Glyph identifier key from ``TOOLBAR_GLYPH_KINDS``.
        size: Square icon dimension in logical pixels. Defaults to ``16``.

    Returns:
        Rendered ``QIcon``.

    Raises:
        ValueError: If ``kind`` is not a supported glyph key.
    """
    paint_fn = _GLYPH_PAINTERS.get(kind)
    if paint_fn is None:
        raise ValueError(f"Unsupported toolbar glyph kind: {kind!r}")

    icon_size = max(1, int(size))
    app = QGuiApplication.instance()
    fg = (
        app.palette().color(QPalette.ColorRole.WindowText) if app is not None else QColor("#222222")
    )

    pixmap = QPixmap(icon_size, icon_size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(icon_size / 16.0, icon_size / 16.0)
    paint_fn(painter, fg)
    painter.end()
    return QIcon(pixmap)


def _is_transparent_argb(argb: int) -> bool:
    """Returns True when the 8-bit alpha channel of a 32-bit ARGB pixel is zero."""
    return (argb >> 24) == 0


def _collect_border_matchers(
    tl: int,
    tr: int,
    bl: int,
    br: int,
) -> tuple[tuple[bool, int | None], ...]:
    """Determines ordered GIMP-style border matchers from the four image corners.

    Returns tuples of ``(match_transparent, target_argb)`` in priority order:
    transparent margins take precedence whenever any adjacent corner pair is
    transparent; otherwise opaque corner colors shared by at least one adjacent
    edge pair are ordered by matching-pair count descending, then ``tl -> tr -> bl``.
    """
    pairs = ((tl, tr), (bl, br), (tl, bl), (tr, br))
    if any(_is_transparent_argb(a) and _is_transparent_argb(b) for a, b in pairs):
        return ((True, None),)

    pair_counts: dict[int, int] = {}
    for a, b in pairs:
        if a == b and not _is_transparent_argb(a):
            pair_counts[a] = pair_counts.get(a, 0) + 1

    if not pair_counts:
        return ()

    corner_order = (tl, tr, bl)
    ordered_colors = sorted(
        pair_counts.keys(),
        key=lambda color: (-pair_counts[color], corner_order.index(color)),
    )
    return tuple((False, color) for color in ordered_colors)


def _scan_crop_bounds(
    width: int,
    height: int,
    pixel_at: Callable[[int, int], int],
    *,
    match_transparent: bool,
    target_argb: int | None,
) -> QRect | None:
    """Scans inward from all four edges to find the tight non-border rectangle.

    Returns ``None`` if every pixel in the image matches the border condition.
    """

    def is_border(x: int, y: int) -> bool:
        argb = pixel_at(x, y)
        if match_transparent:
            return (argb >> 24) == 0
        return argb == target_argb

    top = 0
    while top < height and all(is_border(x, top) for x in range(width)):
        top += 1
    if top == height:
        return None

    bottom = height - 1
    while bottom > top and all(is_border(x, bottom) for x in range(width)):
        bottom -= 1

    left = 0
    while left < width and all(is_border(left, y) for y in range(top, bottom + 1)):
        left += 1

    right = width - 1
    while right > left and all(is_border(right, y) for y in range(top, bottom + 1)):
        right -= 1

    return QRect(left, top, right - left + 1, bottom - top + 1)


def find_content_crop_rect(image: QImage) -> QRect | None:
    """Computes the GIMP-style crop-to-content bounding rectangle for ``image``.

    Inspects the four corner pixels to detect transparent margins (any adjacent
    corner pair with zero alpha) or matching solid outer borders (adjacent corner
    pair sharing an exact opaque ARGB color), then trims inward from each edge.

    Args:
        image: Source ``QImage`` to analyze.

    Returns:
        Tight content ``QRect`` within ``image`` (equal to ``image.rect()`` when
        no trimmable border exists), or ``None`` if ``image`` is null, empty, or
        entirely uniform/transparent.
    """
    if image.isNull():
        return None
    width = image.width()
    height = image.height()
    if width <= 0 or height <= 0:
        return None

    # Keep the converted QImage alive for the lifetime of the constBits() memoryview.
    argb_img = (
        image
        if image.format() == QImage.Format.Format_ARGB32
        else image.convertToFormat(QImage.Format.Format_ARGB32)
    )
    bytes_per_line = argb_img.bytesPerLine()
    stride_px = bytes_per_line // 4
    if sys.byteorder == "little" and bytes_per_line % 4 == 0 and stride_px >= width:
        buf = memoryview(argb_img.constBits()).cast("I")

        def pixel_at(x: int, y: int) -> int:
            return int(buf[y * stride_px + x])

    else:

        def pixel_at(x: int, y: int) -> int:
            return int(argb_img.pixel(x, y))

    tl = pixel_at(0, 0)
    tr = pixel_at(width - 1, 0)
    bl = pixel_at(0, height - 1)
    br = pixel_at(width - 1, height - 1)

    matchers = _collect_border_matchers(tl, tr, bl, br)
    full_rect = QRect(0, 0, width, height)
    if not matchers:
        return full_rect

    for match_transparent, target_argb in matchers:
        candidate = _scan_crop_bounds(
            width,
            height,
            pixel_at,
            match_transparent=match_transparent,
            target_argb=target_argb,
        )
        if candidate is None:
            return None
        if candidate != full_rect:
            return candidate

    return full_rect


@dataclass(frozen=True)
class ImageStats:
    """Summary of opaque pixel count and unique color count for a ``QImage``.

    Attributes:
        opaque_pixel_count: Number of fully opaque pixels (alpha == 255).
        unique_color_count: Number of distinct 24-bit RGB colors among opaque
            pixels, capped at ``max_unique_colors`` when ``color_count_capped``
            is True.
        color_count_capped: True when more than ``max_unique_colors`` distinct
            colors exist in the image.
    """

    opaque_pixel_count: int
    unique_color_count: int
    color_count_capped: bool


def compute_image_stats(image: QImage, *, max_unique_colors: int = 1000) -> ImageStats:
    """Computes opaque pixel and unique color counts for ``image``.

    Matches ``PathFinder`` semantics by counting only fully opaque pixels
    (alpha == 255) and stops inserting into the unique color set once
    ``max_unique_colors`` is exceeded so large photographs scan quickly.

    Args:
        image: Source ``QImage`` to inspect.
        max_unique_colors: Maximum distinct colors to track before capping.

    Returns:
        ``ImageStats`` summarizing opaque pixels and unique RGB colors.
    """
    if image.isNull():
        return ImageStats(opaque_pixel_count=0, unique_color_count=0, color_count_capped=False)
    width = image.width()
    height = image.height()
    if width <= 0 or height <= 0:
        return ImageStats(opaque_pixel_count=0, unique_color_count=0, color_count_capped=False)

    argb_img = (
        image
        if image.format() == QImage.Format.Format_ARGB32
        else image.convertToFormat(QImage.Format.Format_ARGB32)
    )
    bytes_per_line = argb_img.bytesPerLine()
    stride_px = bytes_per_line // 4
    colors: set[int] = set()
    opaque_count = 0
    capped = False

    if sys.byteorder == "little" and bytes_per_line % 4 == 0 and stride_px >= width:
        buf = memoryview(argb_img.constBits()).cast("I")
        for y in range(height):
            row_offset = y * stride_px
            for x in range(width):
                argb = buf[row_offset + x]
                if (argb >> 24) == 0xFF:
                    opaque_count += 1
                    if not capped:
                        colors.add(argb & 0xFFFFFF)
                        if len(colors) > max_unique_colors:
                            capped = True
    else:
        for y in range(height):
            for x in range(width):
                argb = argb_img.pixel(x, y)
                if ((argb >> 24) & 0xFF) == 0xFF:
                    opaque_count += 1
                    if not capped:
                        colors.add(argb & 0xFFFFFF)
                        if len(colors) > max_unique_colors:
                            capped = True

    unique_count = max_unique_colors if capped else len(colors)
    return ImageStats(
        opaque_pixel_count=opaque_count,
        unique_color_count=unique_count,
        color_count_capped=capped,
    )


def crop_image_to_content(image: QImage) -> QImage:
    """Returns a copy of ``image`` trimmed to its visible content if possible.

    Args:
        image: Source ``QImage`` to crop.

    Returns:
        Cropped ``QImage`` preserving the source format, a full copy when no
        outer border can be trimmed (including completely uniform/transparent
        images), or a null ``QImage`` if ``image`` is null.
    """
    if image.isNull():
        return QImage()
    crop_rect = find_content_crop_rect(image)
    if crop_rect is None or crop_rect == image.rect():
        return image.copy()
    return image.copy(crop_rect)
