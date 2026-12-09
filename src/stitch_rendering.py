# Pixem
# Copyright 2024 Ricardo Quesada
"""Stateless QPainter stitch rendering primitives and color contrast helpers.

Shared by ``Canvas`` and ``EmbroideryReportRenderer`` to keep Realistic and
Technical stitch appearance consistent without widget or circular-import coupling.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF

from embroidery import ColorBlock, StitchCommand

THREAD_WIDTH_MM = 0.38
THREE_PASS_MIN_WIDTH_PX = 2.2
HIGH_ZOOM_DOT_SCALE_THRESHOLD = 10.0
WCAG_TECHNICAL_MIN_RATIO = 2.2
REL_LUM_THRESHOLD = 0.179128784747792
TRIM_JUMP_COLOR = QColor(136, 136, 136, 210)
TRIMLESS_JUMP_COLOR = QColor(230, 126, 34, 225)
TRIM_JUMP_DASH_PATTERN: tuple[float, float] = (4.0, 3.0)
TRIMLESS_JUMP_DASH_PATTERN: tuple[float, float] = (2.5, 2.0)


class ViewMode(IntEnum):
    """Rendering mode for the Canvas viewport and report stitch previews."""

    PIXEL = 0
    REALISTIC_STITCH = 1
    TECHNICAL_STITCH = 2


def _srgb_channel_linear(channel: int) -> float:
    s = channel / 255.0
    if s <= 0.04045:
        return s / 12.92
    return ((s + 0.055) / 1.055) ** 2.4


def relative_luminance(color: QColor) -> float:
    """Compute WCAG 2.1 relative luminance for a sRGB QColor in [0.0, 1.0]."""
    return (
        0.2126 * _srgb_channel_linear(color.red())
        + 0.7152 * _srgb_channel_linear(color.green())
        + 0.0722 * _srgb_channel_linear(color.blue())
    )


def wcag_contrast_ratio(fg: QColor, bg: QColor) -> float:
    """Compute WCAG contrast ratio in [1.0, 21.0] between two opaque colors."""
    l1 = relative_luminance(fg)
    l2 = relative_luminance(bg)
    lighter, darker = (l1, l2) if l1 >= l2 else (l2, l1)
    return (lighter + 0.05) / (darker + 0.05)


def mix_color(color: QColor, target: QColor, factor: float) -> QColor:
    """Linearly mix ``color`` toward ``target`` by ``factor`` in [0.0, 1.0]."""
    inv = 1.0 - factor
    return QColor(
        round(color.red() * inv + target.red() * factor),
        round(color.green() * inv + target.green() * factor),
        round(color.blue() * inv + target.blue() * factor),
        color.alpha(),
    )


def contrasting_thread_color(
    thread_color: QColor,
    bg_color: QColor,
    min_ratio: float = WCAG_TECHNICAL_MIN_RATIO,
) -> QColor:
    """Return a Technical View thread color meeting minimum WCAG contrast against bg."""
    if wcag_contrast_ratio(thread_color, bg_color) >= min_ratio:
        return QColor(thread_color)

    target = (
        QColor("#ffffff") if relative_luminance(bg_color) < REL_LUM_THRESHOLD else QColor("#000000")
    )
    lo = 0.0
    hi = 1.0
    best = QColor(target)
    best.setAlpha(thread_color.alpha())
    for _ in range(16):
        mid = 0.5 * (lo + hi)
        candidate = mix_color(thread_color, target, mid)
        if wcag_contrast_ratio(candidate, bg_color) >= min_ratio:
            best = candidate
            hi = mid
        else:
            lo = mid
    return best


def block_endpoints(
    block: ColorBlock,
) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
    """Return ``(first_stitch_pt, last_needle_stitch_pt)``, with ``None`` if absent."""
    return block.endpoints


def _bounds_intersect(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> bool:
    """Return True when two axis-aligned ``(min_x, min_y, max_x, max_y)`` rects overlap."""
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


def _run_intersects_clip(
    run: object,
    clip_rect_mm: tuple[float, float, float, float],
) -> tuple[bool, tuple[float, float] | None]:
    """Return ``(intersects, last_pt)`` for one ``StitchRun`` against ``clip_rect_mm``."""
    stitches = getattr(run, "stitches", ())
    if not stitches:
        return False, None
    c_min_x, c_min_y, c_max_x, c_max_y = clip_rect_mm
    min_x = math.inf
    min_y = math.inf
    max_x = -math.inf
    max_y = -math.inf
    last_pt: tuple[float, float] | None = None
    for stitch in stitches:
        if stitch.command in (StitchCommand.STITCH, StitchCommand.JUMP):
            last_pt = (stitch.x_mm, stitch.y_mm)
        min_x = min(min_x, stitch.x_mm)
        max_x = max(max_x, stitch.x_mm)
        min_y = min(min_y, stitch.y_mm)
        max_y = max(max_y, stitch.y_mm)
    intersects = math.isfinite(min_x) and not (
        max_x < c_min_x or min_x > c_max_x or max_y < c_min_y or min_y > c_max_y
    )
    return intersects, last_pt


@dataclass(frozen=True, slots=True)
class StitchPlaybackStep:
    """Vector primitives introduced when sewing a single needle penetration.

    Attributes:
        pt: Needle penetration coordinate ``(x_mm, y_mm)``.
        is_dimmed: Whether this stitch's run is dimmed by partition selection.
        segment: Optional stitch stroke ``(prev_pt, pt)``, or None at run start.
        start_pt: Optional run start marker coordinate, or None.
        trim_pt: Optional thread trim marker coordinate, or None.
        trim_is_dimmed: Whether ``trim_pt`` belongs to a dimmed bucket.
        intra_jumps: Trimless jump segments preceding this stitch.
        intra_trim_jumps: Trimmed jump segments preceding this stitch.
    """

    pt: tuple[float, float]
    is_dimmed: bool
    segment: tuple[tuple[float, float], tuple[float, float]] | None
    start_pt: tuple[float, float] | None
    trim_pt: tuple[float, float] | None
    trim_is_dimmed: bool
    intra_jumps: tuple[tuple[tuple[float, float], tuple[float, float]], ...]
    intra_trim_jumps: tuple[tuple[tuple[float, float], tuple[float, float]], ...]


def build_block_playback_steps(
    block: ColorBlock,
    selected_partition_uuid: str | None = None,
) -> tuple[StitchPlaybackStep, ...]:
    """Precomputes per-stitch rendering steps matching ``extract_block_buckets``.

    Allows Canvas simulator playback to slice any ``[start_idx:end_idx]`` range
    in ``O(end_idx - start_idx)`` without re-scanning earlier stitches.
    """
    steps: list[StitchPlaybackStep] = []
    last_pt: tuple[float, float] | None = None
    last_was_dimmed = False

    for run_idx, run in enumerate(block.runs):
        is_dimmed = (
            selected_partition_uuid is not None and run.partition_uuid != selected_partition_uuid
        )
        prev_solid_pt: tuple[float, float] | None = None
        pending_trim_jump = run_idx > 0 and run.trim_before and last_pt is not None
        pending_trim_marker = pending_trim_jump
        trim_anchor_pt = last_pt
        trim_anchor_dimmed = last_was_dimmed

        pending_trim_pt: tuple[float, float] | None = None
        pending_trim_dimmed = False
        pending_intra_jumps: list[tuple[tuple[float, float], tuple[float, float]]] = []
        pending_intra_trim_jumps: list[tuple[tuple[float, float], tuple[float, float]]] = []

        for stitch in run.stitches:
            pt = (stitch.x_mm, stitch.y_mm)
            if stitch.command == StitchCommand.JUMP:
                if pending_trim_marker and trim_anchor_pt is not None and pending_trim_pt is None:
                    pending_trim_pt = trim_anchor_pt
                    pending_trim_dimmed = trim_anchor_dimmed
                    pending_trim_marker = False
                if last_pt is not None and pt != last_pt:
                    if pending_trim_jump:
                        pending_intra_trim_jumps.append((last_pt, pt))
                    else:
                        pending_intra_jumps.append((last_pt, pt))
                last_pt = pt
                last_was_dimmed = is_dimmed
                prev_solid_pt = None
                pending_trim_jump = False
                continue

            if stitch.command != StitchCommand.STITCH:
                continue

            if pending_trim_marker and trim_anchor_pt is not None and pending_trim_pt is None:
                pending_trim_pt = trim_anchor_pt
                pending_trim_dimmed = trim_anchor_dimmed
                pending_trim_marker = False

            if pending_trim_jump and last_pt is not None:
                pending_intra_trim_jumps.append((last_pt, pt))
                pending_trim_jump = False

            start_pt: tuple[float, float] | None = None
            if (run_idx == 0 and prev_solid_pt is None) or (
                run.trim_before and prev_solid_pt is None
            ):
                start_pt = pt

            segment = (prev_solid_pt, pt) if prev_solid_pt is not None else None
            steps.append(
                StitchPlaybackStep(
                    pt=pt,
                    is_dimmed=is_dimmed,
                    segment=segment,
                    start_pt=start_pt,
                    trim_pt=pending_trim_pt,
                    trim_is_dimmed=pending_trim_dimmed,
                    intra_jumps=tuple(pending_intra_jumps),
                    intra_trim_jumps=tuple(pending_intra_trim_jumps),
                )
            )
            pending_trim_pt = None
            pending_intra_jumps.clear()
            pending_intra_trim_jumps.clear()
            prev_solid_pt = pt
            last_pt = pt
            last_was_dimmed = is_dimmed

    return tuple(steps)


def extract_steps_slice_buckets(
    steps: Sequence[StitchPlaybackStep],
    start_idx: int,
    end_idx: int,
) -> tuple[PrimitiveBucket, PrimitiveBucket, tuple[float, float] | None]:
    """Converts ``steps[start_idx:end_idx]`` into ``(primary, dimmed, last_pt)``."""
    primary = PrimitiveBucket()
    dimmed = PrimitiveBucket()
    last_pt: tuple[float, float] | None = None
    lo = max(0, start_idx)
    hi = min(len(steps), end_idx)
    for idx in range(lo, hi):
        step = steps[idx]
        target = dimmed if step.is_dimmed else primary
        if step.trim_pt is not None:
            (dimmed if step.trim_is_dimmed else primary).trim_points.append(step.trim_pt)
        if step.intra_jumps:
            target.intra_jumps.extend(step.intra_jumps)
        if step.intra_trim_jumps:
            target.intra_trim_jumps.extend(step.intra_trim_jumps)
        if step.start_pt is not None:
            target.start_points.append(step.start_pt)
        target.dot_points.append(step.pt)
        if step.segment is not None:
            target.segments.append(step.segment)
        last_pt = step.pt
    return primary, dimmed, last_pt


class PrimitiveBucket:
    """Mutable collector of vector primitives for one opacity pass."""

    __slots__ = (
        "dot_points",
        "intra_jumps",
        "intra_trim_jumps",
        "segments",
        "start_points",
        "trim_points",
    )

    def __init__(self):
        """Initializes an empty vector primitive collector."""
        self.segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
        self.dot_points: list[tuple[float, float]] = []
        self.start_points: list[tuple[float, float]] = []
        self.trim_points: list[tuple[float, float]] = []
        self.intra_jumps: list[tuple[tuple[float, float], tuple[float, float]]] = []
        self.intra_trim_jumps: list[tuple[tuple[float, float], tuple[float, float]]] = []


def extract_block_buckets(
    block: ColorBlock,
    selected_partition_uuid: str | None = None,
    max_stitches: int | None = None,
    clip_rect_mm: tuple[float, float, float, float] | None = None,
) -> tuple[PrimitiveBucket, PrimitiveBucket, int, tuple[float, float] | None]:
    """Extract primary (un-dimmed) and dimmed primitives from one ColorBlock.

    Returns:
        Tuple ``(primary, dimmed, emitted_count, last_pt)`` where ``last_pt``
        is None if no stitch coordinate was emitted.
    """
    primary = PrimitiveBucket()
    dimmed = PrimitiveBucket()
    emitted = 0
    last_pt: tuple[float, float] | None = None
    last_bucket: PrimitiveBucket | None = None

    for run_idx, run in enumerate(block.runs):
        if max_stitches is not None and emitted >= max_stitches:
            break

        is_dimmed = (
            selected_partition_uuid is not None and run.partition_uuid != selected_partition_uuid
        )
        target = dimmed if is_dimmed else primary
        if clip_rect_mm is not None and max_stitches is None:
            intersects, run_last_pt = _run_intersects_clip(run, clip_rect_mm)
            if not intersects:
                if run_last_pt is not None:
                    last_pt = run_last_pt
                    last_bucket = target
                continue
        prev_solid_pt: tuple[float, float] | None = None
        pending_trim_jump = run_idx > 0 and run.trim_before and last_pt is not None
        pending_trim_marker = pending_trim_jump
        trim_anchor_pt = last_pt
        trim_anchor_bucket = last_bucket

        for stitch in run.stitches:
            pt = (stitch.x_mm, stitch.y_mm)
            if stitch.command == StitchCommand.JUMP:
                if max_stitches is not None and emitted >= max_stitches:
                    break
                if pending_trim_marker and trim_anchor_pt is not None:
                    (trim_anchor_bucket or target).trim_points.append(trim_anchor_pt)
                    pending_trim_marker = False
                if last_pt is not None and pt != last_pt:
                    if pending_trim_jump:
                        target.intra_trim_jumps.append((last_pt, pt))
                    else:
                        target.intra_jumps.append((last_pt, pt))
                last_pt = pt
                last_bucket = target
                prev_solid_pt = None
                pending_trim_jump = False
                continue

            if stitch.command != StitchCommand.STITCH:
                continue

            if max_stitches is not None and emitted >= max_stitches:
                break

            if pending_trim_marker and trim_anchor_pt is not None:
                (trim_anchor_bucket or target).trim_points.append(trim_anchor_pt)
                pending_trim_marker = False

            if pending_trim_jump and last_pt is not None:
                target.intra_trim_jumps.append((last_pt, pt))
                pending_trim_jump = False

            if (run_idx == 0 and prev_solid_pt is None) or (
                run.trim_before and prev_solid_pt is None
            ):
                target.start_points.append(pt)

            target.dot_points.append(pt)
            if prev_solid_pt is not None:
                target.segments.append((prev_solid_pt, pt))
            prev_solid_pt = pt
            last_pt = pt
            last_bucket = target
            emitted += 1

    return primary, dimmed, emitted, last_pt


def draw_realistic_single_pass(
    painter: QPainter,
    segments: Sequence[tuple[tuple[float, float], tuple[float, float]]],
    color: QColor,
    scale: float,
) -> None:
    """Render segments as single anti-aliased strokes at low zoom levels."""
    safe_scale = max(scale, 1e-6)
    single_lines = [
        QLineF(x1, y1, x2, y2)
        for (x1, y1), (x2, y2) in segments
        if math.hypot(x2 - x1, y2 - y1) * safe_scale >= 0.05
    ]
    if not single_lines:
        return
    pen_w_mm = max(1.0 / safe_scale, THREAD_WIDTH_MM)
    painter.setPen(
        QPen(
            color,
            pen_w_mm,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawLines(single_lines)


def build_realistic_thread_lines(
    segments: Sequence[tuple[tuple[float, float], tuple[float, float]]],
    scale: float,
) -> tuple[list[QLineF], list[QLineF]]:
    """Build inset thread-body segments and offset specular highlight segments."""
    safe_scale = max(scale, 1e-6)
    body_lines: list[QLineF] = []
    highlight_lines: list[QLineF] = []
    w_mm = THREAD_WIDTH_MM
    offset_mm = 0.14 * w_mm

    for (x1, y1), (x2, y2) in segments:
        seg_len = math.hypot(x2 - x1, y2 - y1)
        if seg_len * safe_scale < 0.05:
            continue
        ux = (x2 - x1) / seg_len
        uy = (y2 - y1) / seg_len
        # Perpendicular unit normal biased toward top-left (nx + ny <= 0).
        # Break exact 45-degree ties consistently toward upper (-y).
        nx = -uy
        ny = ux
        if nx + ny > 1e-12 or (abs(nx + ny) <= 1e-12 and ny > 0.0):
            nx = -nx
            ny = -ny
        ox = nx * offset_mm
        oy = ny * offset_mm

        # Pinch specular highlight endpoints slightly inward so needle penetration
        # dips remain dark between consecutive stitches.
        inset = min(0.30 * w_mm, 0.20 * seg_len)
        ax = x1 + ux * inset
        ay = y1 + uy * inset
        bx = x2 - ux * inset
        by = y2 - uy * inset
        body_lines.append(QLineF(ax, ay, bx, by))

        hx0 = ax + (bx - ax) * 0.15 + ox
        hy0 = ay + (by - ay) * 0.15 + oy
        hx1 = ax + (bx - ax) * 0.85 + ox
        hy1 = ay + (by - ay) * 0.85 + oy
        highlight_lines.append(QLineF(hx0, hy0, hx1, hy1))

    return body_lines, highlight_lines


def draw_realistic_segments(
    painter: QPainter,
    segments: Sequence[tuple[tuple[float, float], tuple[float, float]]],
    color: QColor,
    scale: float,
) -> None:
    """Draw thread segments using the 3-pass Realistic Thread Shader.

    Falls back to a single 1-pass stroke when the rendered thread width is
    below ``THREE_PASS_MIN_WIDTH_PX`` (2.2 px) to preserve anti-aliased clarity
    at low zoom levels.

    Args:
        painter: Active world-coordinate painter.
        segments: List of ``((x1_mm, y1_mm), (x2_mm, y2_mm))`` stitch strokes.
        color: Base thread color.
        scale: Effective device pixels per millimeter.
    """
    if not segments:
        return

    safe_scale = max(scale, 1e-6)
    w_mm = THREAD_WIDTH_MM
    if w_mm * safe_scale < THREE_PASS_MIN_WIDTH_PX:
        draw_realistic_single_pass(painter, segments, color, safe_scale)
        return

    body_lines, highlight_lines = build_realistic_thread_lines(segments, safe_scale)
    if not body_lines:
        return

    shadow_color = mix_color(color, QColor("#000000"), 0.50)
    highlight_color = mix_color(color, QColor("#ffffff"), 0.45)

    painter.setBrush(Qt.BrushStyle.NoBrush)
    passes = (
        (shadow_color, w_mm, body_lines),
        (color, 0.72 * w_mm, body_lines),
        (highlight_color, max(0.8 / safe_scale, 0.22 * w_mm), highlight_lines),
    )
    for stroke_color, pen_width, lines in passes:
        painter.setPen(
            QPen(
                stroke_color,
                pen_width,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawLines(lines)


def draw_technical_segments(
    painter: QPainter,
    segments: Sequence[tuple[tuple[float, float], tuple[float, float]]],
    dot_points: Sequence[tuple[float, float]],
    start_points: Sequence[tuple[float, float]],
    trim_points: Sequence[tuple[float, float]],
    color: QColor,
    bg_color: QColor,
    scale: float,
    min_stroke_mm: float = 0.0,
    draw_penetration_dots: bool | None = None,
) -> None:
    """Render WCAG-contrasting vectors, penetration dots, and start/trim markers.

    Args:
        painter: Active world-coordinate painter.
        segments: List of ``((x1_mm, y1_mm), (x2_mm, y2_mm))`` stitch strokes.
        dot_points: Needle penetration coordinates in world millimeters.
        start_points: Run start coordinates marked with green circles.
        trim_points: Thread trim coordinates marked with red squares.
        color: Base thread color adjusted for WCAG contrast against ``bg_color``.
        bg_color: Surface background color behind the stitches.
        scale: Effective device pixels per millimeter.
        min_stroke_mm: Physical stroke floor in millimeters. Prevents ``1.2 / scale``
            strokes and markers from vanishing at 300-1200 DPI print resolution.
        draw_penetration_dots: Explicit override for needle penetration dots. When
            ``None``, dots render only when ``scale > HIGH_ZOOM_DOT_SCALE_THRESHOLD``.
    """
    safe_scale = max(scale, 1e-6)
    stroke_color = contrasting_thread_color(color, bg_color, WCAG_TECHNICAL_MIN_RATIO)
    stroke_mm = max(min_stroke_mm, 1.2 / safe_scale)

    lines = [QLineF(x1, y1, x2, y2) for (x1, y1), (x2, y2) in segments]
    if lines:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                stroke_color,
                stroke_mm,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawLines(lines)

    show_dots = (
        safe_scale > HIGH_ZOOM_DOT_SCALE_THRESHOLD
        if draw_penetration_dots is None
        else draw_penetration_dots
    )
    if show_dots and dot_points:
        dot_radius_mm = max(min_stroke_mm, max(1.2, min(2.2, 0.12 * safe_scale)) / safe_scale)
        painter.setPen(
            QPen(
                stroke_color,
                dot_radius_mm * 2.0,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPoints(QPolygonF([QPointF(px, py) for px, py in dot_points]))

    if start_points:
        # Scale marker radius with min_stroke_mm so circles remain legible on 300-1200 DPI prints.
        marker_r = max(min_stroke_mm * 2.0, 2.6 / safe_scale)
        painter.setPen(QPen(QColor("#34c759"), stroke_mm))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for sx, sy in start_points:
            painter.drawEllipse(QPointF(sx, sy), marker_r, marker_r)

    if trim_points:
        half_s = max(min_stroke_mm * 2.0, 2.4 / safe_scale)
        painter.setPen(QPen(QColor("#ff3b30"), stroke_mm))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for tx, ty in trim_points:
            painter.drawRect(QRectF(tx - half_s, ty - half_s, half_s * 2.0, half_s * 2.0))


def draw_dashed_jumps(
    painter: QPainter,
    jump_segments: Sequence[tuple[tuple[float, float], tuple[float, float]]],
    scale: float,
    min_stroke_mm: float = 0.0,
    *,
    trimless: bool = False,
) -> None:
    """Draw dashed travel/jump indicators between disconnected stitch sequences.

    Args:
        painter: Active world-coordinate painter.
        jump_segments: List of ``((x1_mm, y1_mm), (x2_mm, y2_mm))`` travel moves.
        scale: Effective device pixels per millimeter.
        min_stroke_mm: Physical pen width floor in millimeters for high-DPI output.
        trimless: When True, render Band-2 trimless jumps in amber with short
            dashes; otherwise render trimmed Band-3 / color-change jumps in gray.
    """
    if not jump_segments:
        return
    safe_scale = max(scale, 1e-6)
    # Qt dash patterns scale in multiples of pen_w_mm, so enforcing
    # min_stroke_mm fixes dash gaps too.
    pen_w_mm = max(min_stroke_mm, 1.2 / safe_scale)
    color = TRIMLESS_JUMP_COLOR if trimless else TRIM_JUMP_COLOR
    dash_pattern = list(TRIMLESS_JUMP_DASH_PATTERN if trimless else TRIM_JUMP_DASH_PATTERN)
    pen = QPen(color, pen_w_mm, Qt.PenStyle.CustomDashLine)
    pen.setDashPattern(dash_pattern)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawLines([QLineF(x1, y1, x2, y2) for (x1, y1), (x2, y2) in jump_segments])


def draw_primitive_bucket(
    painter: QPainter,
    bucket: PrimitiveBucket,
    color: QColor,
    bg_color: QColor,
    view_mode: ViewMode,
    scale: float,
    min_stroke_mm: float = 0.0,
    draw_penetration_dots: bool | None = None,
) -> None:
    """Render a PrimitiveBucket onto painter in Realistic or Technical view mode."""
    if view_mode == ViewMode.REALISTIC_STITCH:
        draw_realistic_segments(painter, bucket.segments, color, scale)
        return

    draw_technical_segments(
        painter=painter,
        segments=bucket.segments,
        dot_points=bucket.dot_points,
        start_points=bucket.start_points,
        trim_points=bucket.trim_points,
        color=color,
        bg_color=bg_color,
        scale=scale,
        min_stroke_mm=min_stroke_mm,
        draw_penetration_dots=draw_penetration_dots,
    )


def draw_color_blocks(
    painter: QPainter,
    blocks: Sequence[ColorBlock],
    view_mode: ViewMode,
    bg_color: QColor,
    scale_px_per_mm: float,
    show_jumps: bool = False,
    min_stroke_mm: float = 0.0,
    draw_penetration_dots: bool | None = None,
    clip_rect_mm: tuple[float, float, float, float] | None = None,
) -> None:
    """Render ordered ``ColorBlock`` items in Realistic or Technical stitch mode.

    Args:
        painter: Active world-coordinate painter.
        blocks: Sequence of ``ColorBlock`` objects in stitch order.
        view_mode: Target ``ViewMode`` (no-op for ``ViewMode.PIXEL``).
        bg_color: Background color behind the blocks for Technical contrast checks.
        scale_px_per_mm: Effective device pixels per millimeter.
        show_jumps: When True, draw dashed intra-block and cross-block jump lines.
        min_stroke_mm: Physical stroke floor in millimeters for high-DPI printing.
        draw_penetration_dots: Optional override passed to Technical rendering.
        clip_rect_mm: Optional world-millimeter clip rectangle used to cull off-tile
            blocks and runs during multi-page PDF printing, or None to draw all.
    """
    if not blocks:
        return
    mode = ViewMode(view_mode)
    if mode == ViewMode.PIXEL:
        return

    padded_clip: tuple[float, float, float, float] | None = None
    if clip_rect_mm is not None:
        padded_clip = (
            clip_rect_mm[0] - 1.0,
            clip_rect_mm[1] - 1.0,
            clip_rect_mm[2] + 1.0,
            clip_rect_mm[3] + 1.0,
        )

    buckets: list[PrimitiveBucket] = []
    for block in blocks:
        if padded_clip is not None:
            b_bounds = block.bounds_mm
            if b_bounds is not None and not _bounds_intersect(b_bounds, padded_clip):
                continue
        primary, _dimmed, _emitted, _last_pt = extract_block_buckets(
            block,
            selected_partition_uuid=None,
            max_stitches=None,
            clip_rect_mm=padded_clip,
        )
        if show_jumps:
            buckets.append(primary)
        if primary.segments or primary.dot_points or primary.start_points or primary.trim_points:
            draw_primitive_bucket(
                painter=painter,
                bucket=primary,
                color=QColor(block.color_hex),
                bg_color=bg_color,
                view_mode=mode,
                scale=scale_px_per_mm,
                min_stroke_mm=min_stroke_mm,
                draw_penetration_dots=draw_penetration_dots,
            )

    if not show_jumps:
        return

    trim_jumps: list[tuple[tuple[float, float], tuple[float, float]]] = []
    trimless_jumps: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for primary in buckets:
        trimless_jumps.extend(primary.intra_jumps)
        trim_jumps.extend(primary.intra_trim_jumps)

    prev_blk: ColorBlock | None = None
    prev_end: tuple[float, float] | None = None
    for curr_blk in blocks:
        curr_start, curr_end = block_endpoints(curr_blk)
        if curr_start is None or curr_end is None:
            continue
        if prev_blk is not None and prev_end is not None:
            first_run = next((run for run in curr_blk.runs if run.stitches), None)
            dist = math.hypot(curr_start[0] - prev_end[0], curr_start[1] - prev_end[1])
            # Coalesced blocks set layer_uuid=None, so also check trims, JUMP
            # commands, and distance.
            has_jump = (
                (
                    first_run is not None
                    and (
                        first_run.trim_before or first_run.stitches[0].command == StitchCommand.JUMP
                    )
                )
                or (
                    prev_blk.layer_uuid is not None
                    and curr_blk.layer_uuid is not None
                    and prev_blk.layer_uuid != curr_blk.layer_uuid
                )
                or dist > 0.35
            )
            if has_jump and curr_start != prev_end:
                is_trimless = (
                    prev_blk.color_hex.lower() == curr_blk.color_hex.lower()
                    and first_run is not None
                    and not first_run.trim_before
                    and first_run.stitches[0].command == StitchCommand.JUMP
                )
                if is_trimless:
                    trimless_jumps.append((prev_end, curr_start))
                else:
                    trim_jumps.append((prev_end, curr_start))
        prev_blk = curr_blk
        prev_end = curr_end

    if trim_jumps or trimless_jumps:
        painter.save()
        if trim_jumps:
            draw_dashed_jumps(
                painter,
                trim_jumps,
                scale_px_per_mm,
                min_stroke_mm=min_stroke_mm,
                trimless=False,
            )
        if trimless_jumps:
            draw_dashed_jumps(
                painter,
                trimless_jumps,
                scale_px_per_mm,
                min_stroke_mm=min_stroke_mm,
                trimless=True,
            )
        painter.restore()


def render_design_ghost_silhouette(
    blocks: Sequence[ColorBlock],
    world_bounds_mm: tuple[float, float, float, float],
    target_size_px: int = 240,
    stroke_color: QColor | None = None,
) -> QImage:
    """Render all stitch segments once at full opacity into a transparent ``QImage``.

    Callers draw the cached image at low opacity behind each isolated color
    block in O(1) time per row. Drawing once at 100% opacity prevents overlapping
    strokes from double-darkening at seams.

    Args:
        blocks: Full sequence of ``ColorBlock`` objects in the design.
        world_bounds_mm: Shared world bounds ``(min_x, min_y, max_x, max_y)`` in mm.
        target_size_px: Width and height of the square output ``QImage`` in pixels.
        stroke_color: Neutral stroke color for the silhouette, or ``None`` to
            use the default neutral gray ``#8c8c8c``.

    Returns:
        Transparent ``Format_ARGB32_Premultiplied`` square ``QImage``.
    """
    size_px = max(1, int(target_size_px))
    image = QImage(size_px, size_px, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    if not blocks:
        return image

    min_x, min_y, max_x, max_y = world_bounds_mm
    # Clamp degenerate zero-width or zero-height designs before computing scale.
    span_x = max(1e-3, max_x - min_x)
    span_y = max(1e-3, max_y - min_y)
    max_span = max(span_x, span_y)
    cx_mm = 0.5 * (min_x + max_x)
    cy_mm = 0.5 * (min_y + max_y)
    scale = size_px / max_span

    lines: list[QLineF] = []
    isolated_points: list[tuple[float, float]] = []
    for block in blocks:
        primary, _dimmed, _emitted, _last_pt = extract_block_buckets(
            block, selected_partition_uuid=None, max_stitches=None
        )
        for (x1, y1), (x2, y2) in primary.segments:
            lines.append(QLineF(x1, y1, x2, y2))
        if not primary.segments and primary.dot_points:
            isolated_points.extend(primary.dot_points)

    if not lines and not isolated_points:
        return image

    pen_color = QColor("#8c8c8c") if stroke_color is None else QColor(stroke_color)
    pen_w_mm = max(1.2 / scale, min(THREAD_WIDTH_MM, 0.25 * max_span))

    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.translate(size_px * 0.5, size_px * 0.5)
    painter.scale(scale, scale)
    painter.translate(-cx_mm, -cy_mm)

    if lines:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                pen_color,
                pen_w_mm,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawLines(lines)

    if isolated_points:
        radius_mm = pen_w_mm * 0.5
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(pen_color)
        for px, py in isolated_points:
            painter.drawEllipse(QPointF(px, py), radius_mm, radius_mm)

    painter.end()
    return image
