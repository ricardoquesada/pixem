# Pixem
# Copyright 2026 - Ricardo Quesada

"""Pixel-art image preprocessing helpers for ``ImageImportOptionsDialog``.

Provides integer upscale detection, nearest-neighbor downscaling, fabric color
knock-out (turning a chosen background color transparent), median-cut color
quantization (optionally snapped to a manufacturer thread palette), and
4-connected isolated speck absorption.
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass

from PySide6.QtGui import QImage

from embroidery.threads import ThreadMatcher, get_thread_matcher, has_thread_palette
from image_utils import find_content_crop_rect

__all__ = [
    "ImagePrepOptions",
    "despeckle_image",
    "detect_integer_pixel_scale",
    "downscale_pixel_art",
    "knockout_fabric_color",
    "preprocess_import_image",
    "quantize_image_colors",
]

_OPAQUE_ALPHA_MIN = 1


@dataclass(frozen=True, slots=True)
class ImagePrepOptions:
    """Immutable configuration for the image-import preprocessing pipeline.

    Attributes:
        crop_to_content: Whether to trim outer transparent/matching margins first.
        downscale_factor: Integer pixel-grid downscale factor (``1`` = no-op).
        knockout_rgb: Optional ``(r, g, b)`` fabric color made transparent, or None.
        knockout_tolerance: Euclidean RGB distance tolerance for fabric knock-out.
        max_colors: Optional target color cap (``2..64``), or None for unchanged.
        snap_palette_id: Optional thread palette ID to snap quantized colors into.
        ignore_specks: Absorb 4-connected opaque islands with ``<= ignore_specks``
            pixels into their most frequent opaque neighbor (``0`` = off).
    """

    crop_to_content: bool = False
    downscale_factor: int = 1
    knockout_rgb: tuple[int, int, int] | None = None
    knockout_tolerance: int = 24
    max_colors: int | None = None
    snap_palette_id: str | None = None
    ignore_specks: int = 0


def _to_argb32(image: QImage) -> QImage:
    """Returns an owned ``Format_ARGB32`` copy of ``image``."""
    if image.format() == QImage.Format.Format_ARGB32:
        return image.copy()
    return image.convertToFormat(QImage.Format.Format_ARGB32)


def detect_integer_pixel_scale(image: QImage, *, max_factor: int = 16) -> int:
    """Detects a clean integer pixel-art upscale factor (e.g., 2x, 4x, 8x).

    Checks candidate divisors of both ``width`` and ``height`` from largest to
    smallest and accepts the highest factor where at least 98% of sampled blocks
    are uniform in color.

    Args:
        image: Source ``QImage`` to inspect.
        max_factor: Largest candidate integer scale factor to test.

    Returns:
        Detected integer scale factor ``>= 1`` (``1`` when already native).
    """
    if image.isNull():
        return 1
    w = image.width()
    h = image.height()
    if w < 4 or h < 4:
        return 1

    argb = _to_argb32(image)
    raw = memoryview(argb.constBits()).cast("I")
    stride = argb.bytesPerLine() // 4

    upper = min(max_factor, w // 2, h // 2)
    for factor in range(upper, 1, -1):
        if w % factor != 0 or h % factor != 0:
            continue
        blocks_x = w // factor
        blocks_y = h // factor
        # Cap sampled blocks so large images stay instantaneous.
        step_x = max(1, blocks_x // 48)
        step_y = max(1, blocks_y // 48)
        checked = 0
        uniform = 0
        for by in range(0, blocks_y, step_y):
            y0 = by * factor
            y1 = y0 + factor - 1
            ym = y0 + factor // 2
            for bx in range(0, blocks_x, step_x):
                x0 = bx * factor
                x1 = x0 + factor - 1
                xm = x0 + factor // 2
                c0 = raw[y0 * stride + x0]
                checked += 1
                if (
                    raw[y0 * stride + x1] == c0
                    and raw[y1 * stride + x0] == c0
                    and raw[y1 * stride + x1] == c0
                    and raw[ym * stride + xm] == c0
                ):
                    uniform += 1
        if checked > 0 and (uniform / checked) >= 0.98:
            return factor
    return 1


def downscale_pixel_art(image: QImage, factor: int) -> QImage:
    """Downscales ``image`` by an integer ``factor`` using block-mode sampling.

    For each ``factor x factor`` cell, picks the most common pixel value
    (preserving crisp pixel-art edges without anti-aliasing blur).

    Args:
        image: Source ``QImage``.
        factor: Integer downscale divisor (values ``<= 1`` return a copy).

    Returns:
        Downscaled ``Format_ARGB32`` ``QImage``.
    """
    if image.isNull() or factor <= 1:
        return _to_argb32(image)

    argb = _to_argb32(image)
    w = argb.width()
    h = argb.height()
    new_w = max(1, w // factor)
    new_h = max(1, h // factor)

    raw = memoryview(argb.constBits()).cast("I")
    stride = argb.bytesPerLine() // 4

    out = QImage(new_w, new_h, QImage.Format.Format_ARGB32)
    out.fill(0)
    out_raw = memoryview(out.bits()).cast("I")
    out_stride = out.bytesPerLine() // 4

    for ny in range(new_h):
        y0 = ny * factor
        y_end = min(h, y0 + factor)
        for nx in range(new_w):
            x0 = nx * factor
            x_end = min(w, x0 + factor)
            counts: Counter[int] = Counter()
            for yy in range(y0, y_end):
                row_off = yy * stride
                for xx in range(x0, x_end):
                    counts[int(raw[row_off + xx])] += 1
            best_pixel = counts.most_common(1)[0][0]
            out_raw[ny * out_stride + nx] = best_pixel
    return out


def knockout_fabric_color(
    image: QImage,
    target_rgb: tuple[int, int, int],
    tolerance: int = 24,
) -> QImage:
    """Turns opaque pixels within ``tolerance`` of ``target_rgb`` transparent.

    Args:
        image: Source ``QImage``.
        target_rgb: Fabric ``(red, green, blue)`` color in ``0..255``.
        tolerance: Euclidean RGB distance threshold in ``0..442``.

    Returns:
        New ``Format_ARGB32`` ``QImage`` with matching pixels cleared to alpha 0.
    """
    out = _to_argb32(image)
    if out.isNull():
        return out

    tr, tg, tb = target_rgb
    tol_sq = max(0, int(tolerance)) ** 2
    w = out.width()
    h = out.height()
    buf = memoryview(out.bits()).cast("I")
    stride = out.bytesPerLine() // 4

    for y in range(h):
        row_off = y * stride
        for x in range(w):
            px = int(buf[row_off + x])
            alpha = (px >> 24) & 0xFF
            if alpha < _OPAQUE_ALPHA_MIN:
                continue
            r = (px >> 16) & 0xFF
            g = (px >> 8) & 0xFF
            b = px & 0xFF
            dist_sq = (r - tr) ** 2 + (g - tg) ** 2 + (b - tb) ** 2
            if dist_sq <= tol_sq:
                buf[row_off + x] = 0
    return out


def _median_cut_palette(
    color_counts: list[tuple[tuple[int, int, int], int]],
    max_colors: int,
) -> list[tuple[int, int, int]]:
    """Computes up to ``max_colors`` representative RGB centroids via weighted median cut."""
    if len(color_counts) <= max_colors:
        return [rgb for rgb, _cnt in color_counts]

    buckets: list[list[tuple[tuple[int, int, int], int]]] = [color_counts]

    def _bucket_span(bucket: list[tuple[tuple[int, int, int], int]]) -> tuple[int, int, int]:
        r_lo = min(c[0][0] for c in bucket)
        r_hi = max(c[0][0] for c in bucket)
        g_lo = min(c[0][1] for c in bucket)
        g_hi = max(c[0][1] for c in bucket)
        b_lo = min(c[0][2] for c in bucket)
        b_hi = max(c[0][2] for c in bucket)
        spans = (r_hi - r_lo, g_hi - g_lo, b_hi - b_lo)
        axis = (
            0
            if spans[0] >= spans[1] and spans[0] >= spans[2]
            else (1 if spans[1] >= spans[2] else 2)
        )
        weight = sum(cnt for _rgb, cnt in bucket)
        return (spans[axis], weight, axis)

    while len(buckets) < max_colors:
        splittable = [(i, _bucket_span(b)) for i, b in enumerate(buckets) if len(b) > 1]
        if not splittable:
            break
        # Split the bucket with the largest color range (tie-break by pixel count).
        best_idx, (max_span, _w, axis) = max(splittable, key=lambda item: (item[1][0], item[1][1]))
        if max_span <= 0:
            break
        bucket = buckets.pop(best_idx)
        bucket.sort(key=lambda item: item[0][axis])
        total_w = sum(cnt for _rgb, cnt in bucket)
        half_w = total_w * 0.5
        acc = 0
        split_at = 1
        for i, (_rgb, cnt) in enumerate(bucket):
            acc += cnt
            if acc >= half_w and i + 1 < len(bucket):
                split_at = i + 1
                break
        buckets.append(bucket[:split_at])
        buckets.append(bucket[split_at:])

    centroids: list[tuple[int, int, int]] = []
    for bucket in buckets:
        total_w = sum(cnt for _rgb, cnt in bucket)
        if total_w <= 0:
            continue
        rr = round(sum(rgb[0] * cnt for rgb, cnt in bucket) / total_w)
        gg = round(sum(rgb[1] * cnt for rgb, cnt in bucket) / total_w)
        bb = round(sum(rgb[2] * cnt for rgb, cnt in bucket) / total_w)
        centroids.append((rr, gg, bb))
    return centroids


def quantize_image_colors(
    image: QImage,
    max_colors: int | None,
    *,
    snap_palette_id: str | None = None,
) -> QImage:
    """Reduces unique opaque colors via weighted median cut and optional palette snapping.

    Args:
        image: Source ``QImage``.
        max_colors: Target maximum opaque colors (``>= 1``), or None to skip
            median-cut reduction (still snapping if ``snap_palette_id`` is set).
        snap_palette_id: Optional registered thread palette ID to snap every
            resulting color to a physical thread spool via CIEDE2000.

    Returns:
        Quantized ``Format_ARGB32`` ``QImage``.
    """
    out = _to_argb32(image)
    if out.isNull() or (max_colors is None and not snap_palette_id):
        return out

    w = out.width()
    h = out.height()
    buf = memoryview(out.bits()).cast("I")
    stride = out.bytesPerLine() // 4

    counts: Counter[tuple[int, int, int]] = Counter()
    for y in range(h):
        row_off = y * stride
        for x in range(w):
            px = int(buf[row_off + x])
            if ((px >> 24) & 0xFF) < _OPAQUE_ALPHA_MIN:
                continue
            counts[((px >> 16) & 0xFF, (px >> 8) & 0xFF, px & 0xFF)] += 1

    if not counts:
        return out

    if max_colors is not None and max_colors >= 1 and len(counts) > max_colors:
        palette = _median_cut_palette(list(counts.items()), int(max_colors))
    else:
        palette = list(counts.keys())

    matcher: ThreadMatcher | None = None
    if snap_palette_id and has_thread_palette(snap_palette_id):
        matcher = get_thread_matcher(snap_palette_id)

    rgb_to_argb: dict[tuple[int, int, int], int] = {}
    for src_rgb in counts:
        if len(palette) < len(counts):
            sr, sg, sb = src_rgb
            best_rgb = min(
                palette,
                key=lambda c: (c[0] - sr) ** 2 + (c[1] - sg) ** 2 + (c[2] - sb) ** 2,
            )
        else:
            best_rgb = src_rgb

        if matcher is not None:
            hex_str = f"#{best_rgb[0]:02x}{best_rgb[1]:02x}{best_rgb[2]:02x}"
            matched = matcher.match(hex_str, preserve_color=False)
            best_rgb = matched.rgb

        rgb_to_argb[src_rgb] = (0xFF << 24) | (best_rgb[0] << 16) | (best_rgb[1] << 8) | best_rgb[2]

    for y in range(h):
        row_off = y * stride
        for x in range(w):
            px = int(buf[row_off + x])
            if ((px >> 24) & 0xFF) < _OPAQUE_ALPHA_MIN:
                continue
            rgb = ((px >> 16) & 0xFF, (px >> 8) & 0xFF, px & 0xFF)
            buf[row_off + x] = rgb_to_argb[rgb]

    return out


def despeckle_image(image: QImage, max_speck_pixels: int) -> QImage:
    """Absorbs small isolated opaque islands into their dominant neighbor color.

    Any 4-connected opaque region of a single color with size
    ``<= max_speck_pixels`` is recolored to the most common opaque 4-neighbor
    color bordering it. Islands completely surrounded by transparency are left
    untouched unless they have an opaque neighbor.

    Args:
        image: Source ``QImage``.
        max_speck_pixels: Maximum island size to absorb (``<= 0`` is a no-op).

    Returns:
        Despeckled ``Format_ARGB32`` ``QImage``.
    """
    out = _to_argb32(image)
    if out.isNull() or max_speck_pixels <= 0:
        return out

    w = out.width()
    h = out.height()
    buf = memoryview(out.bits()).cast("I")
    stride = out.bytesPerLine() // 4

    visited = bytearray(w * h)
    neighbors_4 = ((-1, 0), (1, 0), (0, -1), (0, 1))

    for y in range(h):
        for x in range(w):
            flat = y * w + x
            if visited[flat]:
                continue
            px = int(buf[y * stride + x])
            if ((px >> 24) & 0xFF) < _OPAQUE_ALPHA_MIN:
                visited[flat] = 1
                continue

            queue: deque[tuple[int, int]] = deque([(x, y)])
            visited[flat] = 1
            island: list[tuple[int, int]] = []
            border_colors: Counter[int] = Counter()

            while queue:
                cx, cy = queue.popleft()
                island.append((cx, cy))
                for dx, dy in neighbors_4:
                    nx, ny = cx + dx, cy + dy
                    if nx < 0 or nx >= w or ny < 0 or ny >= h:
                        continue
                    npx = int(buf[ny * stride + nx])
                    if npx == px:
                        nflat = ny * w + nx
                        if not visited[nflat]:
                            visited[nflat] = 1
                            queue.append((nx, ny))
                    elif ((npx >> 24) & 0xFF) >= _OPAQUE_ALPHA_MIN:
                        border_colors[npx] += 1

            if len(island) <= max_speck_pixels and border_colors:
                replacement = border_colors.most_common(1)[0][0]
                for ix, iy in island:
                    buf[iy * stride + ix] = replacement

    return out


def preprocess_import_image(image: QImage, options: ImagePrepOptions) -> QImage:
    """Runs the complete image-import preprocessing pipeline in deterministic order."""
    current = _to_argb32(image)
    if current.isNull():
        return current

    if options.crop_to_content:
        crop_rect = find_content_crop_rect(current)
        if crop_rect is not None and crop_rect != current.rect():
            current = current.copy(crop_rect)

    if options.downscale_factor > 1:
        current = downscale_pixel_art(current, options.downscale_factor)

    if options.knockout_rgb is not None:
        current = knockout_fabric_color(
            current, options.knockout_rgb, tolerance=options.knockout_tolerance
        )

    if options.max_colors is not None or options.snap_palette_id:
        current = quantize_image_colors(
            current,
            options.max_colors,
            snap_palette_id=options.snap_palette_id,
        )

    if options.ignore_specks > 0:
        current = despeckle_image(current, options.ignore_specks)

    return current
