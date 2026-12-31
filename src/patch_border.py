# Pixem
# Copyright 2026 - Ricardo Quesada

"""One-click pixel-art silhouette patch border generator."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

from PySide6.QtGui import QColor, QImage

from layer import EmbroideryParameters, ImageLayer, Layer

__all__ = [
    "PatchBorderOptions",
    "build_patch_border_image",
    "build_patch_border_layer",
]


@dataclass(frozen=True, slots=True)
class PatchBorderOptions:
    """Configuration for generating a patch border layer around a sprite silhouette.

    Attributes:
        margin_px: Gap in pixels between the sprite silhouette and the border ring.
        thickness_px: Width of the border ring in pixels (``>= 1``).
        border_color: Hex color of the outer border ring.
        backing_color: Optional hex color filling the inner patch backing behind
            the sprite, or None to leave the interior transparent.
        fill_method: Embroidery fill mode for the border layer (default ``"contour_fill"``).
        row_spacing_mm: Stitch row spacing for dense patch edging (default ``0.25`` mm).
        rounded_corners: Use circular Euclidean dilation instead of square dilation.
        add_placement_stop: Mark the backing partition (if present) with ``stop_after=True``
            so the machine pauses for iron-on / appliqué placement.
    """

    margin_px: int = 1
    thickness_px: int = 2
    border_color: str = "#111111"
    backing_color: str | None = None
    fill_method: str = "contour_fill"
    row_spacing_mm: float = 0.25
    rounded_corners: bool = True
    add_placement_stop: bool = False


def _disk_offsets(radius: int, *, rounded: bool) -> tuple[tuple[int, int], ...]:
    """Returns integer ``(dx, dy)`` structuring-element offsets for morphological dilation."""
    if radius <= 0:
        return ((0, 0),)
    offsets: list[tuple[int, int]] = []
    r2 = (radius + 0.35) ** 2
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if not rounded or (dx * dx + dy * dy) <= r2:
                offsets.append((dx, dy))
    return tuple(offsets)


def _dilate_mask(
    mask: bytearray, width: int, height: int, radius: int, *, rounded: bool
) -> bytearray:
    """Dilates a binary ``width × height`` mask by ``radius`` pixels."""
    if radius <= 0:
        return bytearray(mask)
    offsets = _disk_offsets(radius, rounded=rounded)
    out = bytearray(width * height)
    for y in range(height):
        row_off = y * width
        for x in range(width):
            if not mask[row_off + x]:
                continue
            for dx, dy in offsets:
                nx = x + dx
                ny = y + dy
                if 0 <= nx < width and 0 <= ny < height:
                    out[ny * width + nx] = 1
    return out


def _fill_enclosed_holes(mask: bytearray, width: int, height: int) -> bytearray:
    """Fills transparent pockets completely enclosed inside ``mask`` so borders stay outer-only."""
    exterior = bytearray(width * height)
    queue: deque[tuple[int, int]] = deque()

    def _seed(x: int, y: int) -> None:
        idx = y * width + x
        if not mask[idx] and not exterior[idx]:
            exterior[idx] = 1
            queue.append((x, y))

    for x in range(width):
        _seed(x, 0)
        _seed(x, height - 1)
    for y in range(height):
        _seed(0, y)
        _seed(width - 1, y)

    while queue:
        cx, cy = queue.popleft()
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx, ny = cx + dx, cy + dy
            if 0 <= nx < width and 0 <= ny < height:
                idx = ny * width + nx
                if not mask[idx] and not exterior[idx]:
                    exterior[idx] = 1
                    queue.append((nx, ny))

    filled = bytearray(width * height)
    for i in range(width * height):
        filled[i] = 0 if exterior[i] else 1
    return filled


def build_patch_border_image(
    source_image: QImage,
    options: PatchBorderOptions,
) -> tuple[QImage, tuple[int, int]]:
    """Generates a padded patch-border ``QImage`` around ``source_image``'s outer silhouette.

    Args:
        source_image: Source sprite ``QImage``.
        options: ``PatchBorderOptions`` controlling margin, ring thickness, and colors.

    Returns:
        Tuple ``(border_image, (pad_x_px, pad_y_px))`` where ``pad_x_px`` and
        ``pad_y_px`` are the pixel offsets subtracted from the source layer origin.
    """
    if source_image.isNull() or source_image.width() <= 0 or source_image.height() <= 0:
        return QImage(), (0, 0)

    margin = max(0, int(options.margin_px))
    thickness = max(1, int(options.thickness_px))
    pad = margin + thickness

    src = (
        source_image
        if source_image.format() == QImage.Format.Format_ARGB32
        else source_image.convertToFormat(QImage.Format.Format_ARGB32)
    )
    sw, sh = src.width(), src.height()
    dw, dh = sw + 2 * pad, sh + 2 * pad

    base_mask = bytearray(dw * dh)
    src_buf = memoryview(src.constBits()).cast("I")
    src_stride = src.bytesPerLine() // 4
    any_opaque = False

    for y in range(sh):
        s_off = y * src_stride
        d_off = (y + pad) * dw + pad
        for x in range(sw):
            if ((int(src_buf[s_off + x]) >> 24) & 0xFF) > 0:
                base_mask[d_off + x] = 1
                any_opaque = True

    if not any_opaque:
        return QImage(), (0, 0)

    # Close enclosed holes so the border wraps only the outer patch silhouette.
    solid_silhouette = _fill_enclosed_holes(base_mask, dw, dh)
    inner_mask = _dilate_mask(solid_silhouette, dw, dh, margin, rounded=options.rounded_corners)
    outer_mask = _dilate_mask(
        solid_silhouette, dw, dh, margin + thickness, rounded=options.rounded_corners
    )

    border_qcol = QColor(options.border_color)
    if not border_qcol.isValid():
        border_qcol = QColor("#111111")
    border_argb = (
        (0xFF << 24) | (border_qcol.red() << 16) | (border_qcol.green() << 8) | border_qcol.blue()
    )

    backing_argb: int | None = None
    if options.backing_color:
        back_qcol = QColor(options.backing_color)
        if back_qcol.isValid():
            backing_argb = (
                (0xFF << 24) | (back_qcol.red() << 16) | (back_qcol.green() << 8) | back_qcol.blue()
            )

    out_img = QImage(dw, dh, QImage.Format.Format_ARGB32)
    out_img.fill(QColor(0, 0, 0, 0))
    out_buf = memoryview(out_img.bits()).cast("I")
    out_stride = out_img.bytesPerLine() // 4

    for y in range(dh):
        m_off = y * dw
        o_off = y * out_stride
        for x in range(dw):
            idx = m_off + x
            if outer_mask[idx] and not inner_mask[idx]:
                out_buf[o_off + x] = border_argb
            elif backing_argb is not None and inner_mask[idx]:
                out_buf[o_off + x] = backing_argb

    return out_img, (pad, pad)


def build_patch_border_layer(
    source_layer: Layer,
    options: PatchBorderOptions,
) -> ImageLayer | None:
    """Creates a digitized ``ImageLayer`` containing a patch border aligned to ``source_layer``.

    Preserves pixel size, aspect mode, and rotation center of ``source_layer`` so
    the generated patch ring aligns seamlessly on rotated or non-square pixel layers.
    """
    border_img, (pad_x, pad_y) = build_patch_border_image(source_layer.image, options)
    if border_img.isNull():
        return None

    px_w = source_layer.pixel_size.width()
    px_h = source_layer.pixel_size.height()
    # Padding equally on all 4 sides keeps the geometric center identical; shifting
    # top-left by (-pad_x * px_w, -pad_y * px_h) aligns rotated centers identically!
    src_pos = source_layer.properties.position
    new_pos = (
        round(src_pos[0] - pad_x * px_w, 2),
        round(src_pos[1] - pad_y * px_h, 2),
    )

    layer = ImageLayer(border_img)
    base_name = source_layer.name or "Layer"
    layer.properties.name = f"{base_name} Patch Border"
    layer.properties.position = new_pos
    layer.properties.pixel_size = (px_w, px_h)
    layer.properties.pixel_aspect_ratio_mode = source_layer.properties.pixel_aspect_ratio_mode
    layer.properties.rotation = source_layer.properties.rotation
    layer.properties.visible = True
    layer.properties.locked = False

    row_spacing = max(0.15, min(2.0, float(options.row_spacing_mm)))
    layer.embroidery_params = EmbroideryParameters(
        fill_method=options.fill_method,
        row_spacing_mm=row_spacing,
        pull_compensation_mm=max(0.2, source_layer.embroidery_params.pull_compensation_mm),
        max_stitch_length_mm=source_layer.embroidery_params.max_stitch_length_mm,
        min_jump_stitch_length_mm=source_layer.embroidery_params.min_jump_stitch_length_mm,
        fill_underlay=True,
    )
    layer.create_partitions(QColor(0, 0, 0, 0))

    # Ensure backing sews BEFORE border ring (and optionally pauses after backing).
    if options.backing_color and len(layer.partitions) >= 2:
        back_hex = QColor(options.backing_color).name().lower()
        ordered = sorted(
            layer.partitions.items(),
            key=lambda kv: 0 if (kv[1].color or "").lower() == back_hex else 1,
        )
        layer.partitions = dict(ordered)
        if options.add_placement_stop:
            first_part = next(iter(layer.partitions.values()))
            first_part.stop_after = True
    elif options.add_placement_stop and layer.partitions:
        # Without separate backing, pause after border ring if requested.
        first_part = next(iter(layer.partitions.values()))
        first_part.stop_after = True

    # Keep math import used if extended later; validate finite coordinates.
    if not (math.isfinite(new_pos[0]) and math.isfinite(new_pos[1])):
        return None
    return layer
