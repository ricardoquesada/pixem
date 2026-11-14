# Pixem
# Copyright 2024 Ricardo Quesada

"""The main canvas widget for the application."""

import copy
import logging
import math
from enum import IntEnum, auto

try:
    from typing import override
except ImportError:
    from typing_extensions import override

from PySide6.QtCore import QLineF, QPointF, QRectF, QSize, QSizeF, Qt, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPaintDevice,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QTransform,
    QWheelEvent,
)
from PySide6.QtWidgets import QScrollArea, QWidget

import image_utils
from embroidery import ColorBlock, StitchCommand, StitchPlan
from layer import Layer
from preferences import get_global_preferences
from shape import Path, Rect
from state import State
from state_properties import StatePropertyFlags
from stitch_cache import StitchPlanCache, Tier2CacheKey, Tier2Entry

logger = logging.getLogger(__name__)

DEFAULT_SCALE_FACTOR = 5.0
INCHES_TO_MM = 25.4
THREAD_WIDTH_MM = 0.38
THREE_PASS_MIN_WIDTH_PX = 2.2
HIGH_ZOOM_DOT_SCALE_THRESHOLD = 10.0
DIMMED_PARTITION_OPACITY = 0.35
UNDERLAY_OPACITY = 0.15
WCAG_TECHNICAL_MIN_RATIO = 2.2
_REL_LUM_THRESHOLD = 0.179128784747792
MAX_PREVIEW_IMAGE_DIM = 4096
MAX_TIER2_TILE_DIM = 8192
_UNSET = object()


def _center_rotation_transform(center: QPointF, angle_deg: float) -> QTransform:
    """Return a QTransform rotating clockwise by ``angle_deg`` around ``center``."""
    transform = QTransform()
    transform.translate(center.x(), center.y())
    transform.rotate(angle_deg)
    transform.translate(-center.x(), -center.y())
    return transform


def _make_tile_image_and_painter(
    img_w: int,
    img_h: int,
    dpr: float,
    scale: float,
    bounds_mm: QRectF,
) -> tuple[QImage, QPainter] | None:
    """Allocate a transparent premultiplied tile and world-mapped QPainter, or None."""
    if img_w <= 0 or img_h <= 0 or max(img_w, img_h) > MAX_TIER2_TILE_DIM:
        return None
    img = QImage(img_w, img_h, QImage.Format.Format_ARGB32_Premultiplied)
    if img.isNull():
        return None
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)
    painter.translate(-bounds_mm.x(), -bounds_mm.y())
    return img, painter


def _painter_device_pixel_ratio(painter: QPainter) -> float:
    """Return the active finite device pixel ratio >= 1.0 for ``painter``."""
    device = painter.device()
    if device is None:
        return 1.0
    dpr = float(device.devicePixelRatioF())
    if not math.isfinite(dpr) or dpr < 1.0:
        return 1.0
    return dpr


class ViewMode(IntEnum):
    """Rendering mode for the Canvas viewport."""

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


def _mix_color(color: QColor, target: QColor, factor: float) -> QColor:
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
        QColor("#ffffff")
        if relative_luminance(bg_color) < _REL_LUM_THRESHOLD
        else QColor("#000000")
    )
    lo = 0.0
    hi = 1.0
    best = QColor(target)
    best.setAlpha(thread_color.alpha())
    for _ in range(16):
        mid = 0.5 * (lo + hi)
        candidate = _mix_color(thread_color, target, mid)
        if wcag_contrast_ratio(candidate, bg_color) >= min_ratio:
            best = candidate
            hi = mid
        else:
            lo = mid
    return best


def _layer_qtransform(
    position: QPointF,
    pixel_size: QSizeF,
    rotation: float,
    image_size_px: tuple[int, int],
) -> QTransform:
    """Build the local-pixel to world-millimeter QTransform for a layer.

    Mirrors ``LayerTransform`` and Qt paint ordering by rotating around the
    unrotated physical layer center in world coordinates.

    Args:
        position: Top-left unrotated layer origin in world millimeters.
        pixel_size: Physical pixel width and height in millimeters.
        rotation: Clockwise rotation angle in degrees around the layer center.
        image_size_px: Layer bitmap dimensions as ``(width_px, height_px)``.

    Returns:
        Affine ``QTransform`` mapping local pixel units to world millimeters.
    """
    orig_w = image_size_px[0] * pixel_size.width()
    orig_h = image_size_px[1] * pixel_size.height()
    cx = position.x() + orig_w * 0.5
    cy = position.y() + orig_h * 0.5

    transform = QTransform()
    transform.translate(cx, cy)
    transform.rotate(rotation)
    transform.translate(-cx, -cy)
    transform.translate(position.x(), position.y())
    transform.scale(pixel_size.width(), pixel_size.height())
    return transform


def _compute_transform_delta(
    layer: Layer,
    new_pos: QPointF,
    new_px: QSizeF,
    new_rot: float,
) -> QTransform | None:
    """Compute the incremental preview transform between cached and live layer poses.

    Qt ``QTransform`` uses row-vector multiplication (``p' = p * T``). Because cached
    stitches already store ``p_old = p_local * T_old``, mapping them to the live
    pose ``p_new = p_local * T_new`` uses ``T_delta = T_old.inverted() * T_new``.

    Args:
        layer: Layer whose committed state defines the cached ``T_old`` pose.
        new_pos: Live drag position in world millimeters.
        new_px: Live drag pixel scale in millimeters.
        new_rot: Live drag rotation angle in degrees.

    Returns:
        Delta ``QTransform`` for ``QPainter.setTransform(delta, True)``, or ``None``
        when the layer image is empty or ``T_old`` is singular.
    """
    img_size = (layer.image.width(), layer.image.height())
    if img_size[0] <= 0 or img_size[1] <= 0:
        return None
    t_old = _layer_qtransform(layer.position, layer.pixel_size, layer.rotation, img_size)
    t_new = _layer_qtransform(new_pos, new_px, new_rot, img_size)
    inv_old, invertible = t_old.inverted()
    if not invertible:
        return None
    return inv_old * t_new


def _snap_bounds_to_scale(
    min_x_mm: float,
    min_y_mm: float,
    max_x_mm: float,
    max_y_mm: float,
    scale: float,
    pad_mm: float,
) -> tuple[QRectF, int, int]:
    """Snap padded world bounds onto exact integer pixels at ``scale``.

    Aligns offscreen cache rectangles to the exact pixel grid so 1:1 blits
    avoid fractional resampling blur.

    Args:
        min_x_mm: Minimum world X coordinate in millimeters.
        min_y_mm: Minimum world Y coordinate in millimeters.
        max_x_mm: Maximum world X coordinate in millimeters.
        max_y_mm: Maximum world Y coordinate in millimeters.
        scale: Effective device pixels per millimeter.
        pad_mm: Extra world-space margin in millimeters for stroke caps and halos.

    Returns:
        Tuple ``(bounds_mm, img_w, img_h)`` with snapped world rect and pixel size.
    """
    px_left = math.floor((min_x_mm - pad_mm) * scale)
    px_top = math.floor((min_y_mm - pad_mm) * scale)
    px_right = math.ceil((max_x_mm + pad_mm) * scale)
    px_bottom = math.ceil((max_y_mm + pad_mm) * scale)
    img_w = max(1, px_right - px_left)
    img_h = max(1, px_bottom - px_top)
    bounds_mm = QRectF(
        px_left / scale,
        px_top / scale,
        img_w / scale,
        img_h / scale,
    )
    return bounds_mm, img_w, img_h


def _compute_layer_world_bounds(
    layer: Layer,
    blocks: list[ColorBlock],
    include_underlay: bool,
) -> tuple[float, float, float, float] | None:
    """Compute world-mm bounding box across a layer's stitches and optional underlay."""
    xs: list[float] = []
    ys: list[float] = []
    for block in blocks:
        for run in block.runs:
            for stitch in run.stitches:
                xs.append(stitch.x_mm)
                ys.append(stitch.y_mm)

    if include_underlay:
        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)
        tr = _center_rotation_transform(rect.center(), layer.rotation)
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()):
            mapped = tr.map(corner)
            xs.append(mapped.x())
            ys.append(mapped.y())

    if not xs or not ys:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _block_endpoints(
    block: ColorBlock,
) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
    """Return (first_stitch_pt, last_needle_stitch_pt) for a ColorBlock."""
    first_pt: tuple[float, float] | None = None
    last_pt: tuple[float, float] | None = None
    for run in block.runs:
        for stitch in run.stitches:
            if first_pt is None:
                first_pt = (stitch.x_mm, stitch.y_mm)
            if stitch.command == StitchCommand.STITCH:
                last_pt = (stitch.x_mm, stitch.y_mm)
    return first_pt, last_pt


def _draw_realistic_segments(
    painter: QPainter,
    segments: list[tuple[tuple[float, float], tuple[float, float]]],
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

    w_mm = THREAD_WIDTH_MM
    w_px = w_mm * scale
    if w_px < THREE_PASS_MIN_WIDTH_PX:
        single_lines: list[QLineF] = []
        for (x1, y1), (x2, y2) in segments:
            if math.hypot(x2 - x1, y2 - y1) * scale < 0.05:
                continue
            single_lines.append(QLineF(x1, y1, x2, y2))
        if not single_lines:
            return
        pen_w_mm = max(1.0 / scale, w_mm)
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
        return

    body_lines: list[QLineF] = []
    highlight_lines: list[QLineF] = []
    offset_mm = 0.14 * w_mm

    for (x1, y1), (x2, y2) in segments:
        seg_len = math.hypot(x2 - x1, y2 - y1)
        if seg_len * scale < 0.05:
            continue
        ux = (x2 - x1) / seg_len
        uy = (y2 - y1) / seg_len
        # Perpendicular unit normal biased toward top-left (nx + ny <= 0).
        # Break exact 45-degree ties (nx + ny == 0) consistently toward upper (-y).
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

    if not body_lines:
        return

    shadow_color = _mix_color(color, QColor("#000000"), 0.50)
    highlight_color = _mix_color(color, QColor("#ffffff"), 0.45)

    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(
        QPen(
            shadow_color,
            w_mm,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    painter.drawLines(body_lines)

    painter.setPen(
        QPen(
            color,
            0.72 * w_mm,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    painter.drawLines(body_lines)

    painter.setPen(
        QPen(
            highlight_color,
            max(0.8 / scale, 0.22 * w_mm),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    painter.drawLines(highlight_lines)


def _draw_technical_segments(
    painter: QPainter,
    segments: list[tuple[tuple[float, float], tuple[float, float]]],
    dot_points: list[tuple[float, float]],
    start_points: list[tuple[float, float]],
    trim_points: list[tuple[float, float]],
    color: QColor,
    bg_color: QColor,
    scale: float,
) -> None:
    """Render crisp WCAG-contrasting vectors, penetration dots, and start/trim markers."""
    stroke_color = contrasting_thread_color(color, bg_color, WCAG_TECHNICAL_MIN_RATIO)
    stroke_mm = 1.2 / scale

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

    if scale > HIGH_ZOOM_DOT_SCALE_THRESHOLD and dot_points:
        dot_radius_mm = max(1.2, min(2.2, 0.12 * scale)) / scale
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(stroke_color)
        for px, py in dot_points:
            painter.drawEllipse(QPointF(px, py), dot_radius_mm, dot_radius_mm)

    if start_points:
        marker_r = 2.6 / scale
        painter.setPen(QPen(QColor("#34c759"), 1.2 / scale))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for sx, sy in start_points:
            painter.drawEllipse(QPointF(sx, sy), marker_r, marker_r)

    if trim_points:
        half_s = 2.4 / scale
        painter.setPen(QPen(QColor("#ff3b30"), 1.2 / scale))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for tx, ty in trim_points:
            painter.drawRect(QRectF(tx - half_s, ty - half_s, half_s * 2.0, half_s * 2.0))


def _draw_dashed_jumps(
    painter: QPainter,
    jump_segments: list[tuple[tuple[float, float], tuple[float, float]]],
    scale: float,
) -> None:
    """Draw dashed gray travel/jump indicators between disconnected stitch sequences."""
    if not jump_segments:
        return
    pen = QPen(QColor(136, 136, 136, 210), 1.2 / scale, Qt.PenStyle.CustomDashLine)
    pen.setDashPattern([4.0, 3.0])
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawLines([QLineF(x1, y1, x2, y2) for (x1, y1), (x2, y2) in jump_segments])


def _draw_needle_reticle(
    painter: QPainter,
    point_mm: tuple[float, float],
    thread_color: QColor,
    bg_color: QColor,
    scale: float,
) -> None:
    """Draw a high-contrast 10-px crosshair + ring at the simulated needle position."""
    rx, ry = point_mm
    arm_mm = 5.0 / scale
    ring_r_mm = 4.2 / scale
    reticle_color = contrasting_thread_color(thread_color, bg_color, 4.5)
    halo_color = (
        QColor(0, 0, 0, 210)
        if relative_luminance(reticle_color) > 0.35
        else QColor(255, 255, 255, 210)
    )

    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(halo_color, 3.0 / scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawEllipse(QPointF(rx, ry), ring_r_mm, ring_r_mm)
    painter.drawLine(QLineF(rx - arm_mm, ry, rx + arm_mm, ry))
    painter.drawLine(QLineF(rx, ry - arm_mm, rx, ry + arm_mm))

    painter.setPen(QPen(reticle_color, 1.5 / scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawEllipse(QPointF(rx, ry), ring_r_mm, ring_r_mm)
    painter.drawLine(QLineF(rx - arm_mm, ry, rx + arm_mm, ry))
    painter.drawLine(QLineF(rx, ry - arm_mm, rx, ry + arm_mm))
    painter.restore()


class _PrimitiveBucket:
    """Mutable collector of vector primitives for one opacity pass."""

    __slots__ = ("dot_points", "intra_jumps", "segments", "start_points", "trim_points")

    def __init__(self) -> None:
        self.segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
        self.dot_points: list[tuple[float, float]] = []
        self.start_points: list[tuple[float, float]] = []
        self.trim_points: list[tuple[float, float]] = []
        self.intra_jumps: list[tuple[tuple[float, float], tuple[float, float]]] = []


def _extract_block_buckets(
    block: ColorBlock,
    selected_partition_uuid: str | None,
    max_stitches: int | None = None,
) -> tuple[_PrimitiveBucket, _PrimitiveBucket, int, tuple[float, float] | None]:
    """Extract primary (un-dimmed) and dimmed primitives from one ColorBlock."""
    primary = _PrimitiveBucket()
    dimmed = _PrimitiveBucket()
    emitted = 0
    last_pt: tuple[float, float] | None = None
    last_bucket: _PrimitiveBucket | None = None

    for run_idx, run in enumerate(block.runs):
        if max_stitches is not None and emitted >= max_stitches:
            break

        is_dimmed = (
            selected_partition_uuid is not None and run.partition_uuid != selected_partition_uuid
        )
        target = dimmed if is_dimmed else primary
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
                target.intra_jumps.append((last_pt, pt))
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


def _draw_primitive_bucket(
    painter: QPainter,
    bucket: _PrimitiveBucket,
    color: QColor,
    bg_color: QColor,
    view_mode: ViewMode,
    scale: float,
) -> None:
    """Render a _PrimitiveBucket onto painter in Realistic or Technical view mode."""
    if view_mode == ViewMode.REALISTIC_STITCH:
        _draw_realistic_segments(painter, bucket.segments, color, scale)
        return

    _draw_technical_segments(
        painter=painter,
        segments=bucket.segments,
        dot_points=bucket.dot_points,
        start_points=bucket.start_points,
        trim_points=bucket.trim_points,
        color=color,
        bg_color=bg_color,
        scale=scale,
    )


def _paint_layer_pixel_underlay(painter: QPainter, layer: Layer) -> None:
    """Paint a 15% opacity pixel-art underlay using exact floating-point world bounds."""
    orig_w = layer.image.width() * layer.pixel_size.width()
    orig_h = layer.image.height() * layer.pixel_size.height()
    if orig_w <= 0.0 or orig_h <= 0.0:
        return
    rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)
    painter.save()
    painter.setOpacity(painter.opacity() * UNDERLAY_OPACITY)
    painter.translate(rect.center().x(), rect.center().y())
    painter.rotate(layer.rotation)
    painter.translate(-rect.center().x(), -rect.center().y())
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    painter.drawImage(rect, layer.image)
    painter.restore()


class Canvas(QWidget):
    """
    The main drawing area of the Pixem application.

    It's responsible for rendering the image layers, handling user input for
    navigation (panning, zooming), and layer manipulation (moving, selecting).
    """

    ViewMode = ViewMode

    position_changed = Signal(QPointF)
    layer_selection_changed = Signal(str)
    layer_double_clicked = Signal(str)
    cursor_position_changed = Signal(object, object, object, object)
    view_mode_changed = Signal(object)

    class Mode(IntEnum):
        """The operating mode of the canvas."""

        MOVE = auto()
        DRAWING = auto()

    class HandleType(IntEnum):
        NONE = 0
        TOP_LEFT = 1
        TOP_RIGHT = 2
        BOTTOM_LEFT = 3
        BOTTOM_RIGHT = 4
        ROTATION = 5

    class ModeStatus(IntEnum):
        """The status of the current mode."""

        IDLE = auto()
        MOVING = auto()
        SCALING = auto()
        ROTATING = auto()

    def __init__(self, state: State | None, stitch_cache: StitchPlanCache | None = None):
        """
        Initializes the Canvas.

        Args:
            state: The application state.
            stitch_cache: Optional shared StitchPlanCache instance.
        """
        super().__init__()
        self._state = state
        self._view_mode = ViewMode.PIXEL
        self._show_jump_stitches = True
        self._show_pixel_underlay_in_stitch_view = False
        self._stitch_limit: int | None = None

        self._stitch_cache: StitchPlanCache = (
            stitch_cache if stitch_cache is not None else StitchPlanCache(state, parent=self)
        )
        if stitch_cache is not None and state is not None:
            self._stitch_cache.bind_state(state)
        self._stitch_cache.plan_updated.connect(self._on_stitch_plan_updated)

        self.setMouseTracking(True)

        preferences = get_global_preferences()
        if self._state is None:
            self._cached_hoop_size = preferences.get_hoop_size()
            self._cached_hoop_color = QColor(preferences.get_hoop_color_name())
            self._cached_hoop_visible = preferences.get_hoop_visible()
            self._cached_partition_background_color = QColor(
                preferences.get_partition_background_color_name()
            )
            self._cached_canvas_background_color = QColor(
                preferences.get_canvas_background_color_name()
            )
        else:
            self._cached_hoop_size = self._state.hoop_size
            self._cached_hoop_color = QColor(self._state.hoop_color)
            self._cached_hoop_visible = self._state.hoop_visible
            self._cached_partition_background_color = QColor(self._state.partition_background_color)
            self._cached_canvas_background_color = QColor(self._state.canvas_background_color)

        self.recalculate_fixed_size()

        self._mouse_start_coords = QPointF(0.0, 0.0)
        self._mouse_delta = QPointF(0.0, 0.0)
        self._scale_preview = QSizeF(1.0, 1.0)
        self._position_preview_delta = QPointF(0.0, 0.0)
        self._rotation_preview = 0.0
        self._active_handle = Canvas.HandleType.NONE
        self._cached_handle_color = QColor(preferences.get_canvas_handle_color_name())
        self._pan_last_pos = None
        self._space_held = False

        self._cached_grid_visible = preferences.get_grid_visible()
        self._cached_grid_size = preferences.get_grid_size_mm()
        self._snap_guide_x = None
        self._snap_guide_y = None

        self._mode = Canvas.Mode.MOVE
        self._mode_status = Canvas.ModeStatus.IDLE

        self._pan_last_pos = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._connect_state_signals(self._state)

        preferences.partition_background_color_changed.connect(
            self._on_partition_background_color_changed
        )
        preferences.canvas_background_color_changed.connect(
            self._on_canvas_color_background_changed
        )
        preferences.canvas_hoop_color_changed.connect(self._on_hoop_color_changed)
        preferences.canvas_handle_color_changed.connect(self._on_handle_color_changed)
        preferences.hoop_visible_changed.connect(self._on_hoop_visible_changed)
        preferences.hoop_size_changed.connect(self._on_hoop_size_changed)
        preferences.grid_visible_changed.connect(self._on_grid_visible_changed)
        preferences.grid_size_changed.connect(self._on_grid_size_changed)

    def zoom_in(self):
        """Increases the zoom factor."""
        if self._state:
            # You might want to define max zoom in your state or preferences
            self._state.zoom_factor = min(2.5, self._state.zoom_factor * 1.25)
            self.recalculate_fixed_size()

    def zoom_out(self):
        """Decreases the zoom factor."""
        if self._state:
            # You might want to define min zoom in your state or preferences
            self._state.zoom_factor = max(0.25, self._state.zoom_factor / 1.25)
            self.recalculate_fixed_size()

    def zoom_reset(self):
        """Resets the zoom factor to 1."""
        if self._state:
            self._state.zoom_factor = 1
            self.recalculate_fixed_size()

    def zoom_fit(self):
        """Fits the canvas zoom to the parent viewport size."""
        if not self._state:
            return

        # Find the parent QScrollArea viewport
        scroll_area = self
        while scroll_area and not isinstance(scroll_area, QScrollArea):
            scroll_area = scroll_area.parent()

        if not scroll_area:
            return

        viewport_w = scroll_area.viewport().width()
        viewport_h = scroll_area.viewport().height()

        # Unzoomed dimensions
        max_w = self._cached_hoop_size[0] * INCHES_TO_MM
        max_h = self._cached_hoop_size[1] * INCHES_TO_MM
        margin = 5

        for layer in self._state.layers:
            orig_w = layer.image.width() * layer.pixel_size.width()
            orig_h = layer.image.height() * layer.pixel_size.height()
            rot_w, rot_h = image_utils.rotated_rectangle_dimensions(orig_w, orig_h, layer.rotation)
            diff_w = (orig_w - rot_w) / 2
            diff_h = (orig_h - rot_h) / 2
            w = layer.position.x() - diff_w + rot_w
            h = layer.position.y() - diff_h + rot_h
            max_w = max(max_w, w)
            max_h = max(max_h, h)

        unzoomed_pixel_w = (max_w + margin) * DEFAULT_SCALE_FACTOR
        unzoomed_pixel_h = (max_h + margin) * DEFAULT_SCALE_FACTOR

        # Let's add a small padding (e.g. 20 pixels) so it doesn't touch the borders
        padding = 20
        target_w = max(10, viewport_w - padding)
        target_h = max(10, viewport_h - padding)

        ratio_w = target_w / unzoomed_pixel_w
        ratio_h = target_h / unzoomed_pixel_h
        target_zoom = min(ratio_w, ratio_h)

        # Clamp the zoom factor to reasonable limits (e.g., between 0.1 and 4.0)
        self._state.zoom_factor = max(0.1, min(4.0, target_zoom))
        self.recalculate_fixed_size()

    def _paint_to_qimage(
        self,
        image: QPaintDevice,
        show_background_color: bool,
        show_selected_partition: bool,
        show_hoop: bool,
        show_handles: bool = True,
        view_mode_override: ViewMode | None = None,
        stitch_limit_override: object = _UNSET,
        show_reticle: bool = True,
        render_scale_factor: float = 1.0,
    ) -> None:
        """
        Renders the canvas to a QPaintDevice.

        Args:
            image: The QPaintDevice to render to.
            show_background_color: Whether to show the background color.
            show_selected_partition: Whether to highlight the selected partition.
            show_hoop: Whether to show the hoop.
            show_handles: Whether to render interactive layer selection handles.
            view_mode_override: Optional stateless override for ViewMode.
            stitch_limit_override: Optional stateless override for stitch_limit.
            show_reticle: Whether to render the needle reticle during partial playback.
        """
        active_view_mode = (
            self._view_mode if view_mode_override is None else ViewMode(view_mode_override)
        )
        active_stitch_limit = (
            self._stitch_limit if stitch_limit_override is _UNSET else stitch_limit_override
        )
        if active_stitch_limit is not None:
            active_stitch_limit = max(0, int(active_stitch_limit))

        bg_color = self._cached_canvas_background_color
        painter = QPainter(image)
        if show_background_color:
            if isinstance(image, QImage):
                logical_size = image.deviceIndependentSize()
                painter.fillRect(
                    QRectF(0, 0, logical_size.width(), logical_size.height()), bg_color
                )
            else:
                size = self.sizeHint()
                painter.fillRect(QRectF(0, 0, size.width(), size.height()), bg_color)

        scale = self._state.zoom_factor * DEFAULT_SCALE_FACTOR * render_scale_factor
        painter.scale(scale, scale)

        # Draw grid
        if self._cached_grid_visible:
            painter.save()
            pen = QPen(QColor(200, 200, 200, 100), 0)  # 0 width is cosmetic (1px)
            painter.setPen(pen)

            hoop_w = self._cached_hoop_size[0] * INCHES_TO_MM
            hoop_h = self._cached_hoop_size[1] * INCHES_TO_MM
            grid_size = self._cached_grid_size

            # Draw vertical lines
            x = 0.0
            while x <= hoop_w:
                painter.drawLine(QPointF(x, 0), QPointF(x, hoop_h))
                x += grid_size

            # Draw horizontal lines
            y = 0.0
            while y <= hoop_h:
                painter.drawLine(QPointF(0, y), QPointF(hoop_w, y))
                y += grid_size
            painter.restore()

        # Get selected layer preview properties
        selected_layer = self._state.selected_layer
        sel_offset = None
        sel_pixel_size = None
        sel_rotation = None
        if selected_layer:
            sel_offset = selected_layer.position
            sel_pixel_size = selected_layer.pixel_size
            sel_rotation = selected_layer.rotation
            if self._mode_status == Canvas.ModeStatus.MOVING:
                sel_offset = selected_layer.position + self._mouse_delta
            elif self._mode_status == Canvas.ModeStatus.SCALING:
                sel_offset = selected_layer.position + self._position_preview_delta
                sel_pixel_size = QSizeF(
                    selected_layer.pixel_size.width() * self._scale_preview.width(),
                    selected_layer.pixel_size.height() * self._scale_preview.height(),
                )
            elif self._mode_status == Canvas.ModeStatus.ROTATING:
                sel_rotation = selected_layer.rotation + self._rotation_preview

        if active_view_mode == ViewMode.PIXEL:
            self._paint_pixel_view_layers(
                painter=painter,
                selected_layer=selected_layer,
                sel_offset=sel_offset,
                sel_pixel_size=sel_pixel_size,
                sel_rotation=sel_rotation,
                show_selected_partition=show_selected_partition,
                show_handles=show_handles,
            )
        else:
            self._paint_stitch_view_layers(
                painter=painter,
                view_mode=active_view_mode,
                bg_color=bg_color,
                scale=scale,
                selected_layer=selected_layer,
                sel_offset=sel_offset,
                sel_pixel_size=sel_pixel_size,
                sel_rotation=sel_rotation,
                show_selected_partition=show_selected_partition,
                show_handles=show_handles,
                stitch_limit=active_stitch_limit,
                show_reticle=show_reticle,
                allow_async=(show_handles and show_reticle and view_mode_override is None),
            )

        # 3. Draw hoop
        if show_hoop:
            painter.save()
            painter.setPen(QPen(self._cached_hoop_color, 1, Qt.PenStyle.DashDotDotLine))
            path = QPainterPath()
            path.moveTo(0, 0)
            path.lineTo(0.0, 0.0)
            path.lineTo(0.0, self._cached_hoop_size[1] * INCHES_TO_MM)
            path.lineTo(
                self._cached_hoop_size[0] * INCHES_TO_MM, self._cached_hoop_size[1] * INCHES_TO_MM
            )
            path.lineTo(self._cached_hoop_size[0] * INCHES_TO_MM, 0.0)
            path.lineTo(0.0, 0.0)

            painter.drawPath(path)
            painter.restore()

        # Draw snap guides
        if self._snap_guide_x is not None or self._snap_guide_y is not None:
            painter.save()
            pen = QPen(QColor(255, 69, 0, 180), 1.5 / scale, Qt.PenStyle.DashLine)
            painter.setPen(pen)

            hoop_w = self._cached_hoop_size[0] * INCHES_TO_MM
            hoop_h = self._cached_hoop_size[1] * INCHES_TO_MM
            margin = 50.0

            if self._snap_guide_x is not None:
                painter.drawLine(
                    QPointF(self._snap_guide_x, -margin),
                    QPointF(self._snap_guide_x, hoop_h + margin),
                )
            if self._snap_guide_y is not None:
                painter.drawLine(
                    QPointF(-margin, self._snap_guide_y),
                    QPointF(hoop_w + margin, self._snap_guide_y),
                )
            painter.restore()

        painter.end()

    def _paint_pixel_view_layers(
        self,
        painter: QPainter,
        selected_layer: Layer | None,
        sel_offset: QPointF | None,
        sel_pixel_size: QSizeF | None,
        sel_rotation: float | None,
        show_selected_partition: bool,
        show_handles: bool,
    ) -> None:
        """Render pixel-art layer bitmaps, handles, and partition highlight overlay."""
        # 1. Draw the layers. Use the cached image to draw them
        for layer in self._state.layers:
            if selected_layer and layer.uuid == selected_layer.uuid:
                offset = sel_offset
                pixel_size = sel_pixel_size
                rotation = sel_rotation
            else:
                offset = layer.position
                pixel_size = layer.pixel_size
                rotation = layer.rotation

            if layer.visible:
                painter.save()
                painter.setOpacity(layer.opacity)
                # Scale the image based on pixel size
                scaled_x = layer.image.width() * pixel_size.width()
                scaled_y = layer.image.height() * pixel_size.height()
                transformed_image = layer.image.scaled(
                    round(scaled_x),
                    round(scaled_y),
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.FastTransformation,
                )
                painter.translate(scaled_x / 2 + offset.x(), scaled_y / 2 + offset.y())
                painter.rotate(rotation)
                painter.translate(
                    -(scaled_x / 2 + offset.x()),
                    -(scaled_y / 2 + offset.y()),
                )
                painter.drawImage(offset, transformed_image)
                painter.restore()

                # Draw handles if selected
                if show_handles and selected_layer and layer.uuid == selected_layer.uuid:
                    self._draw_layer_handles(painter, offset, pixel_size, rotation)

        # 2. Draw selected partition pixels
        layer = self._state.selected_layer
        if (
            layer is not None
            and layer.selected_partition_uuid is not None
            and layer.visible
            and self._mode_status == Canvas.ModeStatus.IDLE
            and show_selected_partition
        ):
            offset = layer.position
            painter.save()
            # Scale the image based on pixel size
            scaled_x = layer.image.width() * layer.pixel_size.width()
            scaled_y = layer.image.height() * layer.pixel_size.height()
            painter.translate(scaled_x / 2 + offset.x(), scaled_y / 2 + offset.y())
            painter.rotate(layer.rotation)
            painter.translate(
                -(scaled_x / 2 + offset.x()),
                -(scaled_y / 2 + offset.y()),
            )

            painter.setPen(QPen(Qt.GlobalColor.gray, 0.2, Qt.PenStyle.SolidLine))

            # Set the brush (fill)
            brush = painter.brush()
            brush.setColor(self._cached_partition_background_color)
            brush.setStyle(Qt.BrushStyle.SolidPattern)  # Solid fill
            painter.setBrush(brush)

            W = layer.pixel_size.width()
            H = layer.pixel_size.height()
            if layer.selected_partition_uuid in layer.partitions:
                partition = layer.partitions[layer.selected_partition_uuid]

                for shape in partition.route:
                    if isinstance(shape, Rect):
                        x, y = shape.x, shape.y
                        polygon = [
                            QPointF(offset.x() + x * W, offset.y() + y * H),
                            QPointF(offset.x() + (x + 1) * W, offset.y() + y * H),
                            QPointF(offset.x() + (x + 1) * W, offset.y() + (y + 1) * H),
                            QPointF(offset.x() + x * W, offset.y() + (y + 1) * H),
                        ]
                        # Use drawPolygon instead of drawRects because drawPolygon supports floats
                        painter.drawPolygon(polygon)
                    elif isinstance(shape, Path):
                        if not shape.path:
                            continue

                        # Convert our Path of Points to a list of QPointF,
                        # scaling them to the canvas coordinates.
                        # The path should connect the center of the pixels.
                        q_points = [
                            QPointF(offset.x() + p.x * W, offset.y() + p.y * H) for p in shape.path
                        ]

                        # Save the current painter state to not affect
                        # subsequent drawing of Rects.
                        painter.save()

                        # Use a different pen to represent the jump-stitch path
                        pen = QPen(
                            self._cached_partition_background_color, 0.3, Qt.PenStyle.DashLine
                        )
                        painter.setPen(pen)
                        painter.setBrush(Qt.BrushStyle.NoBrush)

                        painter.drawPolyline(q_points)

                        painter.restore()
            else:
                logger.warning(
                    f"paintEvent: key {layer.selected_partition_uuid} not found in layer {layer.uuid}"
                )
            painter.restore()

    def _get_or_build_tier2_entry(
        self,
        layer: Layer,
        plan: StitchPlan,
        layer_blocks: list[ColorBlock],
        view_mode: ViewMode,
        bg_color: QColor,
        scale: float,
        selected_partition_uuid: str | None,
        dpr: float = 1.0,
    ) -> Tier2Entry | None:
        """Fetch or rasterize the Tier-2 cache tile for a single layer."""
        zoom = float(self._state.zoom_factor)
        show_underlay = bool(self._show_pixel_underlay_in_stitch_view)
        block_hash = self._stitch_cache.get_layer_block_hash(layer, plan, show_underlay)
        cache_key = Tier2CacheKey(
            layer.uuid,
            int(view_mode),
            bg_color.name(),
            round(zoom, 6),
            round(scale, 6),
            round(dpr, 4),
            show_underlay,
            selected_partition_uuid,
            block_hash,
        )
        cached = self._stitch_cache.get_tier2(cache_key)
        if cached is not None:
            return cached

        raw_bounds = _compute_layer_world_bounds(layer, layer_blocks, show_underlay)
        if raw_bounds is None:
            return None

        pad_mm = max(2.0, 6.0 / scale)
        device_scale = scale * dpr
        bounds_mm, img_w, img_h = _snap_bounds_to_scale(
            raw_bounds[0], raw_bounds[1], raw_bounds[2], raw_bounds[3], device_scale, pad_mm
        )
        if max(img_w, img_h) > MAX_TIER2_TILE_DIM:
            return None

        block_buckets = [
            (
                block,
                *_extract_block_buckets(block, selected_partition_uuid, max_stitches=None)[:2],
            )
            for block in layer_blocks
        ]
        has_any_jumps = any(
            pri.intra_jumps or (selected_partition_uuid is not None and dim.intra_jumps)
            for _b, pri, dim in block_buckets
        )

        stitch_tile = _make_tile_image_and_painter(img_w, img_h, dpr, scale, bounds_mm)
        if stitch_tile is None:
            return None
        stitch_image, stitch_painter = stitch_tile

        jump_image: QImage | None = None
        jump_painter: QPainter | None = None
        if has_any_jumps:
            jump_tile = _make_tile_image_and_painter(img_w, img_h, dpr, scale, bounds_mm)
            if jump_tile is None:
                stitch_painter.end()
                return None
            jump_image, jump_painter = jump_tile

        if show_underlay:
            _paint_layer_pixel_underlay(stitch_painter, layer)

        if selected_partition_uuid is not None:
            self._composite_dimmed_layer_buckets(
                stitch_painter=stitch_painter,
                jump_painter=jump_painter,
                block_buckets=block_buckets,
                bounds_mm=bounds_mm,
                img_w=img_w,
                img_h=img_h,
                scale=scale,
                view_mode=view_mode,
                bg_color=bg_color,
                dpr=dpr,
            )

        for block, primary, _dimmed in block_buckets:
            thread_color = QColor(block.color_hex)
            _draw_primitive_bucket(
                stitch_painter, primary, thread_color, bg_color, view_mode, scale
            )
            if jump_painter is not None:
                _draw_dashed_jumps(jump_painter, primary.intra_jumps, scale)

        stitch_painter.end()
        if jump_painter is not None:
            jump_painter.end()

        entry = Tier2Entry(
            stitch_image=stitch_image,
            jump_image=jump_image,
            bounds_mm=bounds_mm,
        )
        self._stitch_cache.put_tier2(cache_key, entry)
        return entry

    def _composite_dimmed_layer_buckets(
        self,
        stitch_painter: QPainter,
        jump_painter: QPainter | None,
        block_buckets: list[tuple[ColorBlock, _PrimitiveBucket, _PrimitiveBucket]],
        bounds_mm: QRectF,
        img_w: int,
        img_h: int,
        scale: float,
        view_mode: ViewMode,
        bg_color: QColor,
        dpr: float = 1.0,
    ) -> None:
        """Composite dimmed non-selected partition stitches without seam darkening.

        Draws all dimmed stitches at full opacity into a transparent scratch
        ``QImage``, then blits that buffer at 35% opacity so overlapping passes
        do not double-darken at intersections.

        Args:
            stitch_painter: Layer offscreen stitch cache painter.
            jump_painter: Layer offscreen jump overlay painter, or None when no jumps exist.
            block_buckets: Per-block pairs of ``(primary_bucket, dimmed_bucket)``.
            bounds_mm: Snapped world-space offscreen buffer bounds in millimeters.
            img_w: Offscreen buffer width in device pixels.
            img_h: Offscreen buffer height in device pixels.
            scale: Effective device pixels per millimeter.
            view_mode: Active canvas view mode (``REALISTIC`` or ``TECHNICAL``).
            bg_color: Resolved canvas background color for adaptive ink styling.
        """
        has_dimmed_stitches = any(
            dimmed.segments or dimmed.dot_points or dimmed.start_points or dimmed.trim_points
            for _blk, _pri, dimmed in block_buckets
        )
        if has_dimmed_stitches:
            scratch_tile = _make_tile_image_and_painter(img_w, img_h, dpr, scale, bounds_mm)
            if scratch_tile is not None:
                scratch_stitch, sp = scratch_tile
                for block, _pri, dimmed in block_buckets:
                    _draw_primitive_bucket(
                        sp, dimmed, QColor(block.color_hex), bg_color, view_mode, scale
                    )
                sp.end()
                stitch_painter.save()
                stitch_painter.setOpacity(DIMMED_PARTITION_OPACITY)
                stitch_painter.drawImage(bounds_mm, scratch_stitch)
                stitch_painter.restore()
            else:
                stitch_painter.save()
                stitch_painter.setOpacity(DIMMED_PARTITION_OPACITY)
                for block, _pri, dimmed in block_buckets:
                    _draw_primitive_bucket(
                        stitch_painter,
                        dimmed,
                        QColor(block.color_hex),
                        bg_color,
                        view_mode,
                        scale,
                    )
                stitch_painter.restore()

        has_dimmed_jumps = any(dimmed.intra_jumps for _blk, _pri, dimmed in block_buckets)
        if has_dimmed_jumps and jump_painter is not None:
            jump_tile = _make_tile_image_and_painter(img_w, img_h, dpr, scale, bounds_mm)
            if jump_tile is not None:
                scratch_jump, jp = jump_tile
                for _block, _pri, dimmed in block_buckets:
                    _draw_dashed_jumps(jp, dimmed.intra_jumps, scale)
                jp.end()
                jump_painter.save()
                jump_painter.setOpacity(DIMMED_PARTITION_OPACITY)
                jump_painter.drawImage(bounds_mm, scratch_jump)
                jump_painter.restore()
            else:
                jump_painter.save()
                jump_painter.setOpacity(DIMMED_PARTITION_OPACITY)
                for _block, _pri, dimmed in block_buckets:
                    _draw_dashed_jumps(jump_painter, dimmed.intra_jumps, scale)
                jump_painter.restore()

    def _draw_partial_buckets(
        self,
        target_painter: QPainter,
        layer: Layer,
        indexed_blocks: list[tuple[int, ColorBlock]],
        sliced_buckets: list[tuple[ColorBlock, _PrimitiveBucket, _PrimitiveBucket]],
        view_mode: ViewMode,
        bg_color: QColor,
        scale: float,
        dpr: float,
        selected_partition_uuid: str | None,
        show_jumps: bool,
        base_opacity: float,
    ) -> None:
        if self._show_pixel_underlay_in_stitch_view:
            _paint_layer_pixel_underlay(target_painter, layer)

        if selected_partition_uuid is not None:
            has_dimmed = any(
                d.segments or d.dot_points or d.start_points or d.trim_points or d.intra_jumps
                for _b, _p, d in sliced_buckets
            )
            if has_dimmed:
                raw_bounds = _compute_layer_world_bounds(
                    layer, [blk for _, blk in indexed_blocks], False
                )
                scratch_tile = None
                bounds_mm = QRectF()
                if raw_bounds is not None:
                    pad_mm = max(2.0, 6.0 / scale)
                    bounds_mm, img_w, img_h = _snap_bounds_to_scale(
                        raw_bounds[0],
                        raw_bounds[1],
                        raw_bounds[2],
                        raw_bounds[3],
                        scale * dpr,
                        pad_mm,
                    )
                    scratch_tile = _make_tile_image_and_painter(img_w, img_h, dpr, scale, bounds_mm)
                if scratch_tile is not None:
                    scratch, sp = scratch_tile
                    for block, _pri, dimmed in sliced_buckets:
                        _draw_primitive_bucket(
                            sp, dimmed, QColor(block.color_hex), bg_color, view_mode, scale
                        )
                        if show_jumps:
                            _draw_dashed_jumps(sp, dimmed.intra_jumps, scale)
                    sp.end()
                    target_painter.save()
                    target_painter.setOpacity(base_opacity * DIMMED_PARTITION_OPACITY)
                    target_painter.drawImage(bounds_mm, scratch)
                    target_painter.restore()
                else:
                    target_painter.save()
                    target_painter.setOpacity(base_opacity * DIMMED_PARTITION_OPACITY)
                    for block, _pri, dimmed in sliced_buckets:
                        _draw_primitive_bucket(
                            target_painter,
                            dimmed,
                            QColor(block.color_hex),
                            bg_color,
                            view_mode,
                            scale,
                        )
                        if show_jumps:
                            _draw_dashed_jumps(target_painter, dimmed.intra_jumps, scale)
                    target_painter.restore()

        for block, primary, _dimmed in sliced_buckets:
            _draw_primitive_bucket(
                target_painter, primary, QColor(block.color_hex), bg_color, view_mode, scale
            )
            if show_jumps:
                _draw_dashed_jumps(target_painter, primary.intra_jumps, scale)

    def _paint_partial_layer_blocks(
        self,
        painter: QPainter,
        layer: Layer,
        indexed_blocks: list[tuple[int, ColorBlock]],
        max_stitches: int,
        view_mode: ViewMode,
        bg_color: QColor,
        scale: float,
        selected_partition_uuid: str | None,
        layer_delta: QTransform | None,
        show_jumps: bool,
    ) -> tuple[tuple[float, float] | None, QColor | None, set[int]]:
        """Render a partially stitched layer up to ``max_stitches`` without Tier-2 pollution."""
        remaining = max_stitches
        drawn_indices: set[int] = set()
        reticle_pt: tuple[float, float] | None = None
        reticle_color: QColor | None = None
        sliced_buckets: list[tuple[ColorBlock, _PrimitiveBucket, _PrimitiveBucket]] = []

        for block_idx, block in indexed_blocks:
            if remaining <= 0:
                break
            primary, dimmed, count, last_pt = _extract_block_buckets(
                block, selected_partition_uuid, max_stitches=remaining
            )
            if count > 0:
                drawn_indices.add(block_idx)
                remaining -= count
                sliced_buckets.append((block, primary, dimmed))
                if last_pt is not None:
                    reticle_pt = last_pt
                    reticle_color = QColor(block.color_hex)

        dpr = _painter_device_pixel_ratio(painter)
        if layer.opacity < 1.0 - 1e-6:
            show_underlay = bool(self._show_pixel_underlay_in_stitch_view)
            raw_bounds = _compute_layer_world_bounds(
                layer, [blk for _, blk in indexed_blocks], show_underlay
            )
            if raw_bounds is not None:
                pad_mm = max(2.0, 6.0 / scale)
                bounds_mm, img_w, img_h = _snap_bounds_to_scale(
                    raw_bounds[0],
                    raw_bounds[1],
                    raw_bounds[2],
                    raw_bounds[3],
                    scale * dpr,
                    pad_mm,
                )
                offscreen_tile = _make_tile_image_and_painter(img_w, img_h, dpr, scale, bounds_mm)
                if offscreen_tile is not None:
                    offscreen_img, offscreen_painter = offscreen_tile
                    self._draw_partial_buckets(
                        target_painter=offscreen_painter,
                        layer=layer,
                        indexed_blocks=indexed_blocks,
                        sliced_buckets=sliced_buckets,
                        view_mode=view_mode,
                        bg_color=bg_color,
                        scale=scale,
                        dpr=dpr,
                        selected_partition_uuid=selected_partition_uuid,
                        show_jumps=show_jumps,
                        base_opacity=1.0,
                    )
                    offscreen_painter.end()
                    painter.save()
                    painter.setOpacity(layer.opacity)
                    if layer_delta is not None:
                        painter.setTransform(layer_delta, True)
                    painter.drawImage(bounds_mm, offscreen_img)
                    painter.restore()
                    return reticle_pt, reticle_color, drawn_indices

        painter.save()
        painter.setOpacity(layer.opacity)
        if layer_delta is not None:
            painter.setTransform(layer_delta, True)
        self._draw_partial_buckets(
            target_painter=painter,
            layer=layer,
            indexed_blocks=indexed_blocks,
            sliced_buckets=sliced_buckets,
            view_mode=view_mode,
            bg_color=bg_color,
            scale=scale,
            dpr=dpr,
            selected_partition_uuid=selected_partition_uuid,
            show_jumps=show_jumps,
            base_opacity=layer.opacity,
        )
        painter.restore()
        return reticle_pt, reticle_color, drawn_indices

    def _paint_stitch_view_layers(
        self,
        painter: QPainter,
        view_mode: ViewMode,
        bg_color: QColor,
        scale: float,
        selected_layer: Layer | None,
        sel_offset: QPointF | None,
        sel_pixel_size: QSizeF | None,
        sel_rotation: float | None,
        show_selected_partition: bool,
        show_handles: bool,
        stitch_limit: int | None,
        show_reticle: bool,
        allow_async: bool,
    ) -> None:
        """Paint stitch-simulation layers via the two-tier cache and delta transforms.

        Uses committed Tier-2 per-layer bitmap caches during interactive drags
        and applies ``layer_delta`` to preview moves, scales, and rotations at
        interactive frame rates.

        Args:
            painter: Active world-coordinate painter.
            view_mode: Active view mode (``REALISTIC`` or ``TECHNICAL``).
            bg_color: Resolved canvas background color.
            scale: Effective device pixels per millimeter.
            selected_layer: Currently selected layer, or ``None``.
            sel_offset: Live drag offset position for ``selected_layer``.
            sel_pixel_size: Live drag pixel size for ``selected_layer``.
            sel_rotation: Live drag rotation angle for ``selected_layer``.
            show_selected_partition: Whether non-selected partitions should dim.
            show_handles: Whether selection handles are visible on canvas.
            stitch_limit: Optional playback cutoff stitch count, or ``None``.
            show_reticle: Whether to draw the needle reticle at ``stitch_limit``.
            allow_async: Whether cache misses may schedule background digitization.
        """
        plan = self._stitch_cache.request_plan(self._state, allow_async=allow_async)
        layer_delta: QTransform | None = None
        moving_layer_uuid: str | None = None
        if (
            selected_layer is not None
            and self._mode_status != Canvas.ModeStatus.IDLE
            and sel_offset is not None
            and sel_pixel_size is not None
            and sel_rotation is not None
        ):
            moving_layer_uuid = selected_layer.uuid
            layer_delta = _compute_transform_delta(
                selected_layer, sel_offset, sel_pixel_size, sel_rotation
            )

        blocks_by_layer: dict[str | None, list[tuple[int, ColorBlock]]] = {}
        if plan is not None:
            for block_idx, block in enumerate(plan.blocks):
                blocks_by_layer.setdefault(block.layer_uuid, []).append((block_idx, block))

        remaining = stitch_limit
        drawn_block_indices: set[int] = set()
        reticle_info: tuple[tuple[float, float], QColor, str | None] | None = None
        show_jumps = bool(self._show_jump_stitches)
        dpr = _painter_device_pixel_ratio(painter)

        for layer in self._state.layers:
            if not layer.visible or layer.opacity <= 0.0:
                continue

            delta_for_layer = layer_delta if layer.uuid == moving_layer_uuid else None
            effective_partition_uuid = (
                layer.selected_partition_uuid
                if (
                    show_selected_partition
                    and selected_layer is not None
                    and layer.uuid == selected_layer.uuid
                )
                else None
            )
            indexed_blocks = blocks_by_layer.get(layer.uuid, [])
            layer_blocks = [blk for _, blk in indexed_blocks]
            layer_total = sum(blk.needle_stitch_count for blk in layer_blocks)

            if remaining is not None and remaining <= 0:
                if self._show_pixel_underlay_in_stitch_view:
                    painter.save()
                    painter.setOpacity(layer.opacity)
                    if delta_for_layer is not None:
                        painter.setTransform(delta_for_layer, True)
                    _paint_layer_pixel_underlay(painter, layer)
                    painter.restore()
                continue

            if remaining is None or remaining >= layer_total:
                if plan is not None:
                    entry = self._get_or_build_tier2_entry(
                        layer=layer,
                        plan=plan,
                        layer_blocks=layer_blocks,
                        view_mode=view_mode,
                        bg_color=bg_color,
                        scale=scale,
                        selected_partition_uuid=effective_partition_uuid,
                        dpr=dpr,
                    )
                    if entry is not None:
                        painter.save()
                        painter.setOpacity(layer.opacity)
                        if delta_for_layer is not None:
                            painter.setTransform(delta_for_layer, True)
                        painter.drawImage(entry.bounds_mm, entry.stitch_image)
                        if (
                            show_jumps
                            and entry.jump_image is not None
                            and (remaining is None or remaining > 0)
                        ):
                            painter.drawImage(entry.bounds_mm, entry.jump_image)
                        painter.restore()
                    elif layer_total > 0:
                        self._paint_partial_layer_blocks(
                            painter=painter,
                            layer=layer,
                            indexed_blocks=indexed_blocks,
                            max_stitches=layer_total,
                            view_mode=view_mode,
                            bg_color=bg_color,
                            scale=scale,
                            selected_partition_uuid=effective_partition_uuid,
                            layer_delta=delta_for_layer,
                            show_jumps=show_jumps,
                        )
                    elif self._show_pixel_underlay_in_stitch_view:
                        painter.save()
                        painter.setOpacity(layer.opacity)
                        if delta_for_layer is not None:
                            painter.setTransform(delta_for_layer, True)
                        _paint_layer_pixel_underlay(painter, layer)
                        painter.restore()

                for idx, blk in indexed_blocks:
                    if blk.needle_stitch_count > 0:
                        drawn_block_indices.add(idx)
                if remaining is not None:
                    remaining -= layer_total
                    if indexed_blocks:
                        last_blk = indexed_blocks[-1][1]
                        _, last_pt = _block_endpoints(last_blk)
                        if last_pt is not None:
                            reticle_info = (last_pt, QColor(last_blk.color_hex), layer.uuid)
                continue

            # Partial slice through the active layer
            cut_pt, cut_color, partial_indices = self._paint_partial_layer_blocks(
                painter=painter,
                layer=layer,
                indexed_blocks=indexed_blocks,
                max_stitches=remaining,
                view_mode=view_mode,
                bg_color=bg_color,
                scale=scale,
                selected_partition_uuid=effective_partition_uuid,
                layer_delta=delta_for_layer,
                show_jumps=show_jumps,
            )
            drawn_block_indices.update(partial_indices)
            remaining = 0
            if cut_pt is not None and cut_color is not None:
                reticle_info = (cut_pt, cut_color, layer.uuid)

        if plan is not None and show_jumps and (stitch_limit is None or stitch_limit > 0):
            self._draw_interblock_jumps(
                painter=painter,
                plan=plan,
                drawn_block_indices=drawn_block_indices,
                moving_layer_uuid=moving_layer_uuid,
                layer_delta=layer_delta,
                scale=scale,
            )

        if (
            show_reticle
            and stitch_limit is not None
            and stitch_limit > 0
            and reticle_info is not None
        ):
            pt_mm, reticle_color, reticle_layer_uuid = reticle_info
            if reticle_layer_uuid == moving_layer_uuid and layer_delta is not None:
                mapped = layer_delta.map(QPointF(pt_mm[0], pt_mm[1]))
                pt_mm = (mapped.x(), mapped.y())
            _draw_needle_reticle(painter, pt_mm, reticle_color, bg_color, scale)

        if (
            show_handles
            and selected_layer is not None
            and selected_layer.visible
            and sel_offset is not None
            and sel_pixel_size is not None
            and sel_rotation is not None
        ):
            self._draw_layer_handles(painter, sel_offset, sel_pixel_size, sel_rotation)

    def _draw_interblock_jumps(
        self,
        painter: QPainter,
        plan: StitchPlan,
        drawn_block_indices: set[int],
        moving_layer_uuid: str | None,
        layer_delta: QTransform | None,
        scale: float,
    ) -> None:
        """Render dashed jump lines between consecutive ColorBlocks with live drag deltas."""
        jump_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for idx in range(1, len(plan.blocks)):
            if (idx - 1) not in drawn_block_indices or idx not in drawn_block_indices:
                continue
            prev_blk = plan.blocks[idx - 1]
            curr_blk = plan.blocks[idx]
            _, prev_end = _block_endpoints(prev_blk)
            curr_start, _ = _block_endpoints(curr_blk)
            if prev_end is None or curr_start is None:
                continue

            non_empty_runs = [run for run in curr_blk.runs if run.stitches]
            if not non_empty_runs:
                continue
            first_run = non_empty_runs[0]
            raw_dist = math.hypot(curr_start[0] - prev_end[0], curr_start[1] - prev_end[1])

            p1 = QPointF(prev_end[0], prev_end[1])
            p2 = QPointF(curr_start[0], curr_start[1])
            if prev_blk.layer_uuid == moving_layer_uuid and layer_delta is not None:
                p1 = layer_delta.map(p1)
            if curr_blk.layer_uuid == moving_layer_uuid and layer_delta is not None:
                p2 = layer_delta.map(p2)

            # Detect jumps across both static plan gaps and live-transformed endpoints
            # so dragging a layer reveals cross-layer jump lines immediately.
            live_dist = math.hypot(p2.x() - p1.x(), p2.y() - p1.y())
            has_jump = (
                first_run.trim_before
                or first_run.stitches[0].command == StitchCommand.JUMP
                or prev_blk.layer_uuid != curr_blk.layer_uuid
                or raw_dist > 0.35
                or live_dist > 0.35
            )
            if has_jump:
                jump_segments.append(((p1.x(), p1.y()), (p2.x(), p2.y())))

        if jump_segments:
            painter.save()
            _draw_dashed_jumps(painter, jump_segments, scale)
            painter.restore()

    #
    # Slots
    #
    @Slot(str)
    def _on_partition_background_color_changed(self, color: str):
        """
        Slot for when the partition background color preference changes.

        Args:
            color: The new color as a hex string.
        """
        if self._state is not None:
            return
        self._cached_partition_background_color = QColor(color)
        self.update()

    @Slot(str)
    def _on_canvas_color_background_changed(self, color: str):
        """
        Slot for when the canvas background color preference changes.

        Args:
            color: The new color as a hex string.
        """
        if self._state is not None:
            return
        self._cached_canvas_background_color = QColor(color)
        self.update()

    @Slot(bool)
    def _on_grid_visible_changed(self, visible: bool):
        """Slot for when the grid visibility preference changes."""
        self._cached_grid_visible = visible
        self.update()

    @Slot(float)
    def _on_grid_size_changed(self, size: float):
        """Slot for when the grid size preference changes."""
        self._cached_grid_size = size
        self.update()

    @Slot(str)
    def _on_hoop_color_changed(self, color: str):
        """
        Slot for when the hoop color preference changes.

        Args:
            color: The new color as a hex string.
        """
        if self._state is not None:
            return
        self._cached_hoop_color = QColor(color)
        self.update()

    @Slot(str)
    def _on_handle_color_changed(self, color: str):
        """
        Slot for when the canvas handle color preference changes.

        Args:
            color: The new color as a hex string.
        """
        self._cached_handle_color = QColor(color)
        self.update()

    @Slot(bool)
    def _on_hoop_visible_changed(self, visible: bool):
        """
        Slot for when the hoop visibility preference changes.

        Args:
            visible: True if the hoop should be visible, False otherwise.
        """
        if self._state is not None:
            return
        self._cached_hoop_visible = visible
        self.update()

    @Slot(tuple)
    def _on_hoop_size_changed(self, size: tuple[float, float]):
        """
        Slot for when the hoop size preference changes.

        Args:
            size: A tuple containing the new width and height of the hoop.
        """
        if self._state is not None:
            return
        self._cached_hoop_size = size
        self.recalculate_fixed_size()
        self.update()

    def _connect_state_signals(self, state: State | None) -> None:
        if state is None:
            return
        state.state_property_changed.connect(self._on_state_property_changed)
        state.layer_added.connect(self._on_state_layers_mutated)
        state.layer_removed.connect(self._on_state_layers_mutated)
        state.layer_property_changed.connect(self._on_state_layers_mutated)
        state.layer_pixels_changed.connect(self._on_state_layers_mutated)
        state.layer_embroidery_params_changed.connect(self._on_state_layers_mutated)
        state.partition_route_updated.connect(self._on_state_layers_mutated)
        state.layer_partitions_changed.connect(self._on_state_layers_mutated)
        state.layers_reordered.connect(self._on_state_layers_mutated)

    def _disconnect_state_signals(self, state: State | None) -> None:
        if state is None:
            return
        signal_slots = (
            (state.state_property_changed, self._on_state_property_changed),
            (state.layer_added, self._on_state_layers_mutated),
            (state.layer_removed, self._on_state_layers_mutated),
            (state.layer_property_changed, self._on_state_layers_mutated),
            (state.layer_pixels_changed, self._on_state_layers_mutated),
            (state.layer_embroidery_params_changed, self._on_state_layers_mutated),
            (state.partition_route_updated, self._on_state_layers_mutated),
            (state.layer_partitions_changed, self._on_state_layers_mutated),
            (state.layers_reordered, self._on_state_layers_mutated),
        )
        for sig, slot in signal_slots:
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    @Slot(object, object)
    def _on_state_property_changed(self, flags: StatePropertyFlags, _props: object) -> None:
        self.on_preferences_updated()
        if flags & (StatePropertyFlags.HOOP_SIZE | StatePropertyFlags.ZOOM_FACTOR):
            self.recalculate_fixed_size()
        self.update()

    @Slot()
    def _on_state_layers_mutated(self, *_args: object) -> None:
        if self._view_mode != ViewMode.PIXEL:
            self.update()

    @Slot(object)
    def _on_stitch_plan_updated(self, _plan: StitchPlan) -> None:
        if self._view_mode != ViewMode.PIXEL:
            self.update()

    #
    # Pyside6 events
    #
    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        """
        Handles the paint event.

        Args:
            event: The paint event.
        """
        if not self._state:
            return
        self._paint_to_qimage(
            self,
            True,
            True,
            self._cached_hoop_visible,
            show_handles=True,
            show_reticle=True,
        )

    @override
    def keyPressEvent(self, event: QKeyEvent):
        """
        Handles key press events.

        Args:
            event: The key event.
        """
        if not self._state:
            event.ignore()
            return

        key = event.key()
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_in()
            event.accept()
        elif key == Qt.Key.Key_Minus:
            self.zoom_out()
            event.accept()
        elif key == Qt.Key.Key_H:
            layer = self._state.selected_layer
            if layer:
                new_image, new_partitions = layer.flipped_image_and_partitions(True, False)
                self._state.update_layer_image_and_partitions(layer, new_image, new_partitions)
            event.accept()
        elif key == Qt.Key.Key_V:
            layer = self._state.selected_layer
            if layer:
                new_image, new_partitions = layer.flipped_image_and_partitions(False, True)
                self._state.update_layer_image_and_partitions(layer, new_image, new_partitions)
            event.accept()
        elif key == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self._space_held = True
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
        else:
            super().keyPressEvent(event)

    @override
    def keyReleaseEvent(self, event: QKeyEvent):
        """
        Handles key release events.
        """
        if not self._state:
            event.ignore()
            return

        if event.key() == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self._space_held = False
                self.unsetCursor()
            event.accept()
        else:
            super().keyReleaseEvent(event)

    @override
    def focusOutEvent(self, event):
        """Resets the spacebar panning state when focus is lost."""
        self._space_held = False
        self.unsetCursor()
        super().focusOutEvent(event)

    @override
    def wheelEvent(self, event: QWheelEvent):
        """
        Handles wheel events for zooming.

        Args:
            event: The wheel event.
        """
        if not self._state:
            event.ignore()
            return

        # Use Ctrl+Wheel to zoom, otherwise allow normal scrolling
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            angle = event.angleDelta().y()
            if angle > 0:
                self.zoom_in()
            elif angle < 0:
                self.zoom_out()
            event.accept()
        else:
            # Pass to parent (QScrollArea) for scrolling
            super().wheelEvent(event)

    def _get_layer_handles(self, layer: Layer) -> dict[HandleType, QPointF]:
        """Calculates the positions of the handles in canvas coordinates."""
        scale = self._state.zoom_factor * DEFAULT_SCALE_FACTOR
        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)

        transform = _center_rotation_transform(rect.center(), layer.rotation)

        handles = {
            Canvas.HandleType.TOP_LEFT: transform.map(rect.topLeft()),
            Canvas.HandleType.TOP_RIGHT: transform.map(rect.topRight()),
            Canvas.HandleType.BOTTOM_LEFT: transform.map(rect.bottomLeft()),
            Canvas.HandleType.BOTTOM_RIGHT: transform.map(rect.bottomRight()),
        }

        # Rotation handle: extend from top-center
        rotation_extension_canvas = 20 / scale
        local_rot_point = QPointF(rect.center().x(), rect.top() - rotation_extension_canvas)
        handles[Canvas.HandleType.ROTATION] = transform.map(local_rot_point)

        return handles

    def _draw_layer_handles(
        self, painter: QPainter, position: QPointF, pixel_size: QSizeF, rotation: float
    ):
        """Draws the bounding box and interactive handles for the selected layer."""
        scale = self._state.zoom_factor * DEFAULT_SCALE_FACTOR
        handle_size_canvas = 8 / scale

        layer = self._state.selected_layer
        if not layer:
            return

        orig_w = layer.image.width() * pixel_size.width()
        orig_h = layer.image.height() * pixel_size.height()
        rect = QRectF(position.x(), position.y(), orig_w, orig_h)

        transform = _center_rotation_transform(rect.center(), rotation)

        pts = [
            transform.map(rect.topLeft()),
            transform.map(rect.topRight()),
            transform.map(rect.bottomRight()),
            transform.map(rect.bottomLeft()),
        ]

        painter.save()

        # Draw bounding box
        painter.setPen(QPen(self._cached_handle_color, 1 / scale, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(pts)

        # Draw rotation line
        top_center = (pts[0] + pts[1]) / 2
        rotation_extension_canvas = 20 / scale
        local_rot_point = QPointF(rect.center().x(), rect.top() - rotation_extension_canvas)
        rot_point = transform.map(local_rot_point)
        painter.drawLine(top_center, rot_point)

        # Draw scale handles (squares)
        painter.setPen(QPen(self._cached_handle_color, 1 / scale, Qt.PenStyle.SolidLine))
        painter.setBrush(self._cached_handle_color)
        for pt in pts:
            painter.drawRect(
                QRectF(
                    pt.x() - handle_size_canvas / 2,
                    pt.y() - handle_size_canvas / 2,
                    handle_size_canvas,
                    handle_size_canvas,
                )
            )

        # Draw rotation handle (circle)
        painter.drawEllipse(rot_point, handle_size_canvas / 2, handle_size_canvas / 2)

        painter.restore()

    def _get_layer_at_position(self, pos: QPointF) -> Layer | None:
        """
        Finds the visible layer at the given canvas widget position.

        Args:
            pos: The position in widget coordinates (e.g. event.position()).

        Returns:
            The topmost Layer at that position, or None.
        """
        if not self._state or not self._state.layers:
            return None

        scale = self._state.zoom_factor * DEFAULT_SCALE_FACTOR
        point = QPointF(pos.x() / scale, pos.y() / scale)

        for layer in reversed(self._state.layers):
            if not layer.visible or layer.opacity == 0:
                continue
            if layer.is_point_inside(point):
                return layer
        return None

    def _snap_point(self, pt: QPointF, exclude_layer: Layer | None = None) -> QPointF:
        """Snaps a single point to the grid, hoop boundaries, or other layers."""
        scale = (
            self._state.zoom_factor * DEFAULT_SCALE_FACTOR if self._state else DEFAULT_SCALE_FACTOR
        )
        threshold_mm = 8 / scale

        snap_grid = get_global_preferences().get_snap_to_grid()
        snap_hoop = get_global_preferences().get_snap_to_hoop()
        snap_layers = get_global_preferences().get_snap_to_layers()

        best_dx = None
        best_dy = None
        snap_x_val = None
        snap_y_val = None

        def update_dx(delta, target_val):
            nonlocal best_dx, snap_x_val
            if abs(delta) <= threshold_mm and (best_dx is None or abs(delta) < abs(best_dx)):
                best_dx = delta
                snap_x_val = target_val

        def update_dy(delta, target_val):
            nonlocal best_dy, snap_y_val
            if abs(delta) <= threshold_mm and (best_dy is None or abs(delta) < abs(best_dy)):
                best_dy = delta
                snap_y_val = target_val

        if snap_grid:
            grid_size = get_global_preferences().get_grid_size_mm()
            near_x = round(pt.x() / grid_size) * grid_size
            update_dx(near_x - pt.x(), near_x)
            near_y = round(pt.y() / grid_size) * grid_size
            update_dy(near_y - pt.y(), near_y)

        if snap_hoop:
            hoop_w = self._cached_hoop_size[0] * INCHES_TO_MM
            hoop_h = self._cached_hoop_size[1] * INCHES_TO_MM
            update_dx(0 - pt.x(), 0.0)
            update_dx(hoop_w - pt.x(), hoop_w)
            update_dy(0 - pt.y(), 0.0)
            update_dy(hoop_h - pt.y(), hoop_h)

        if snap_layers and self._state:
            for other in self._state.layers:
                if other.visible and (exclude_layer is None or other.uuid != exclude_layer.uuid):
                    other_handles = self._get_layer_handles(other)
                    for opt in [
                        other_handles[Canvas.HandleType.TOP_LEFT],
                        other_handles[Canvas.HandleType.TOP_RIGHT],
                        other_handles[Canvas.HandleType.BOTTOM_RIGHT],
                        other_handles[Canvas.HandleType.BOTTOM_LEFT],
                    ]:
                        update_dx(opt.x() - pt.x(), opt.x())
                        update_dy(opt.y() - pt.y(), opt.y())

        snapped = QPointF(pt)
        if best_dx is not None:
            snapped.setX(pt.x() + best_dx)
            self._snap_guide_x = snap_x_val
        if best_dy is not None:
            snapped.setY(pt.y() + best_dy)
            self._snap_guide_y = snap_y_val

        return snapped

    def _snap_position(self, layer: Layer, candidate_pos: QPointF) -> QPointF:
        """Snaps a layer's candidate position (evaluating corners and center)."""
        if not self._state:
            return candidate_pos

        scale = self._state.zoom_factor * DEFAULT_SCALE_FACTOR
        threshold_mm = 8 / scale

        snap_grid = get_global_preferences().get_snap_to_grid()
        snap_hoop = get_global_preferences().get_snap_to_hoop()
        snap_layers = get_global_preferences().get_snap_to_layers()

        if not (snap_grid or snap_hoop or snap_layers):
            return candidate_pos

        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        rect_local = QRectF(0, 0, orig_w, orig_h)

        center_local = rect_local.center()
        transform = _center_rotation_transform(center_local, layer.rotation)

        local_pts = [
            transform.map(rect_local.topLeft()),
            transform.map(rect_local.topRight()),
            transform.map(rect_local.bottomRight()),
            transform.map(rect_local.bottomLeft()),
            center_local,
        ]

        candidate_pts = [candidate_pos + p for p in local_pts]

        best_dx = None
        best_dy = None
        snap_x_val = None
        snap_y_val = None

        def update_dx(delta, target_val):
            nonlocal best_dx, snap_x_val
            if abs(delta) <= threshold_mm and (best_dx is None or abs(delta) < abs(best_dx)):
                best_dx = delta
                snap_x_val = target_val

        def update_dy(delta, target_val):
            nonlocal best_dy, snap_y_val
            if abs(delta) <= threshold_mm and (best_dy is None or abs(delta) < abs(best_dy)):
                best_dy = delta
                snap_y_val = target_val

        if snap_grid:
            grid_size = get_global_preferences().get_grid_size_mm()
            for pt in candidate_pts:
                near_x = round(pt.x() / grid_size) * grid_size
                update_dx(near_x - pt.x(), near_x)
                near_y = round(pt.y() / grid_size) * grid_size
                update_dy(near_y - pt.y(), near_y)

        if snap_hoop:
            hoop_w = self._cached_hoop_size[0] * INCHES_TO_MM
            hoop_h = self._cached_hoop_size[1] * INCHES_TO_MM

            for pt in candidate_pts[:4]:
                update_dx(0 - pt.x(), 0.0)
                update_dx(hoop_w - pt.x(), hoop_w)
                update_dy(0 - pt.y(), 0.0)
                update_dy(hoop_h - pt.y(), hoop_h)

            center_pt = candidate_pts[4]
            update_dx(hoop_w / 2 - center_pt.x(), hoop_w / 2)
            update_dy(hoop_h / 2 - center_pt.y(), hoop_h / 2)

        if snap_layers:
            for other in self._state.layers:
                if other.uuid == layer.uuid or not other.visible:
                    continue
                other_handles = self._get_layer_handles(other)
                other_pts = [
                    other_handles[Canvas.HandleType.TOP_LEFT],
                    other_handles[Canvas.HandleType.TOP_RIGHT],
                    other_handles[Canvas.HandleType.BOTTOM_RIGHT],
                    other_handles[Canvas.HandleType.BOTTOM_LEFT],
                ]
                other_orig_w = other.image.width() * other.pixel_size.width()
                other_orig_h = other.image.height() * other.pixel_size.height()
                other_rect = QRectF(
                    other.position.x(), other.position.y(), other_orig_w, other_orig_h
                )
                other_pts.append(other_rect.center())

                for pt in candidate_pts[:4]:
                    for opt in other_pts[:4]:
                        update_dx(opt.x() - pt.x(), opt.x())
                        update_dy(opt.y() - pt.y(), opt.y())

                update_dx(other_pts[4].x() - candidate_pts[4].x(), other_pts[4].x())
                update_dy(other_pts[4].y() - candidate_pts[4].y(), other_pts[4].y())

        snapped_pos = QPointF(candidate_pos)
        if best_dx is not None:
            snapped_pos.setX(candidate_pos.x() + best_dx)
            self._snap_guide_x = snap_x_val
        if best_dy is not None:
            snapped_pos.setY(candidate_pos.y() + best_dy)
            self._snap_guide_y = snap_y_val

        return snapped_pos

    @override
    def mousePressEvent(self, event: QMouseEvent):
        """
        Handles mouse press events for panning, layer selection, and handle interaction.

        Args:
            event: The mouse event.
        """
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_last_pos = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton and getattr(self, "_space_held", False):
            self._pan_last_pos = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if not self._state or not self._state.layers:
            event.ignore()
            return
        if self._mode != Canvas.Mode.MOVE:
            event.ignore()
            return
        if event.button() != Qt.LeftButton:
            event.ignore()
            return

        scale = self._state.zoom_factor * DEFAULT_SCALE_FACTOR
        pos_canvas = event.position() / scale

        # Check handles of selected layer first
        selected_layer = self._state.selected_layer
        if selected_layer:
            handles = self._get_layer_handles(selected_layer)
            for handle_type, pt in handles.items():
                dist = (pt - pos_canvas).manhattanLength() * scale  # distance in pixels
                if dist < 8:  # 8 pixels tolerance
                    event.accept()
                    self._active_handle = handle_type
                    self._mouse_start_coords = event.position()
                    if handle_type == Canvas.HandleType.ROTATION:
                        self._mode_status = Canvas.ModeStatus.ROTATING
                        self._start_rotation = selected_layer.rotation
                    else:
                        self._mode_status = Canvas.ModeStatus.SCALING
                        self._start_pixel_size = selected_layer.pixel_size
                        self._start_position = selected_layer.position
                        # Determine anchor (opposite corner)
                        anchor_map = {
                            Canvas.HandleType.TOP_LEFT: Canvas.HandleType.BOTTOM_RIGHT,
                            Canvas.HandleType.TOP_RIGHT: Canvas.HandleType.BOTTOM_LEFT,
                            Canvas.HandleType.BOTTOM_LEFT: Canvas.HandleType.TOP_RIGHT,
                            Canvas.HandleType.BOTTOM_RIGHT: Canvas.HandleType.TOP_LEFT,
                        }
                        self._scale_anchor_type = anchor_map[handle_type]
                        self._global_anchor = handles[self._scale_anchor_type]
                    return

        # If no handle hit, check if we hit any layer
        layer = self._get_layer_at_position(event.position())
        if layer:
            event.accept()
            self._mouse_start_coords = event.position()
            self._mode_status = Canvas.ModeStatus.MOVING
            if layer.uuid != self._state.selected_layer_uuid:
                self.layer_selection_changed.emit(layer.uuid)
            self.update()

    @override
    def mouseMoveEvent(self, event: QMouseEvent):
        """
        Handles mouse move events for panning, moving, scaling, and rotating layers.

        Args:
            event: The mouse event.
        """
        if self._state:
            scale = self._state.zoom_factor * DEFAULT_SCALE_FACTOR
            pos_canvas = event.position() / scale
            x_mm = pos_canvas.x()
            y_mm = pos_canvas.y()

            col, row = None, None
            selected_layer = self._state.selected_layer
            if selected_layer:
                orig_w = selected_layer.image.width() * selected_layer.pixel_size.width()
                orig_h = selected_layer.image.height() * selected_layer.pixel_size.height()
                rect = QRectF(
                    selected_layer.position.x(), selected_layer.position.y(), orig_w, orig_h
                )

                transform = _center_rotation_transform(rect.center(), selected_layer.rotation)

                inverse_transform, invertible = transform.inverted()
                if invertible:
                    local_pos = inverse_transform.map(pos_canvas)
                    rel_x = local_pos.x() - selected_layer.position.x()
                    rel_y = local_pos.y() - selected_layer.position.y()
                    if 0 <= rel_x < orig_w and 0 <= rel_y < orig_h:
                        col = int(rel_x / selected_layer.pixel_size.width())
                        row = int(rel_y / selected_layer.pixel_size.height())

            self.cursor_position_changed.emit(x_mm, y_mm, col, row)

        is_panning = (event.buttons() & Qt.MouseButton.MiddleButton) or (
            (event.buttons() & Qt.MouseButton.LeftButton) and getattr(self, "_space_held", False)
        )
        if is_panning and self._pan_last_pos is not None:
            # Find the parent QScrollArea to control its scrollbars
            scroll_area = self
            while scroll_area and not isinstance(scroll_area, QScrollArea):
                scroll_area = scroll_area.parent()

            if scroll_area:
                delta = event.position() - self._pan_last_pos
                h_bar = scroll_area.horizontalScrollBar()
                v_bar = scroll_area.verticalScrollBar()
                h_bar.setValue(h_bar.value() - delta.x())
                v_bar.setValue(v_bar.value() - delta.y())
                self._pan_last_pos = event.position()
                event.accept()
                return

        if not self._state or not self._state.layers:
            event.ignore()
            return
        if self._mode != Canvas.Mode.MOVE:
            event.ignore()
            return

        scale = self._state.zoom_factor * DEFAULT_SCALE_FACTOR

        if self._mode_status == Canvas.ModeStatus.MOVING:
            event.accept()
            layer = self._state.selected_layer
            if not layer:
                return
            delta = event.position() - self._mouse_start_coords
            candidate_pos = layer.position + QPointF(delta.x() / scale, delta.y() / scale)

            self._snap_guide_x = None
            self._snap_guide_y = None

            snapped_pos = self._snap_position(layer, candidate_pos)
            self._mouse_delta = snapped_pos - layer.position
            self.update()

        elif self._mode_status == Canvas.ModeStatus.ROTATING:
            event.accept()
            layer = self._state.selected_layer
            if not layer:
                return

            # Calculate center in canvas coordinates
            orig_w = layer.image.width() * layer.pixel_size.width()
            orig_h = layer.image.height() * layer.pixel_size.height()
            rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)
            center = rect.center()

            start_pos_canvas = self._mouse_start_coords / scale
            curr_pos_canvas = event.position() / scale

            v_start = start_pos_canvas - center
            v_curr = curr_pos_canvas - center

            import math

            angle_start = math.atan2(v_start.y(), v_start.x()) * 180 / math.pi
            angle_curr = math.atan2(v_curr.y(), v_curr.x()) * 180 / math.pi

            delta_angle = angle_curr - angle_start
            new_rotation = self._start_rotation + delta_angle

            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                # Snap to 15 degrees
                new_rotation = round(new_rotation / 15) * 15

            self._rotation_preview = new_rotation - layer.rotation
            self.update()

        elif self._mode_status == Canvas.ModeStatus.SCALING:
            event.accept()
            layer = self._state.selected_layer
            if not layer:
                return

            orig_w = layer.image.width() * layer.pixel_size.width()
            orig_h = layer.image.height() * layer.pixel_size.height()
            rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)

            transform = QTransform()
            transform.translate(rect.center().x(), rect.center().y())
            transform.rotate(layer.rotation)
            transform.translate(-rect.center().x(), -rect.center().y())

            inverse_transform, invertible = transform.inverted()
            if not invertible:
                return

            curr_pos_canvas = event.position() / scale

            self._snap_guide_x = None
            self._snap_guide_y = None

            snapped_curr = self._snap_point(curr_pos_canvas, exclude_layer=layer)
            local_mouse = inverse_transform.map(snapped_curr)
            local_anchor = inverse_transform.map(self._global_anchor)

            # New local width and height
            new_w = abs(local_mouse.x() - local_anchor.x())
            new_h = abs(local_mouse.y() - local_anchor.y())

            # Prevent zero size
            new_w = max(1.0, new_w)
            new_h = max(1.0, new_h)

            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                # Lock aspect ratio
                orig_ratio = orig_w / orig_h
                if new_w / new_h > orig_ratio:
                    new_w = new_h * orig_ratio
                else:
                    new_h = new_w / orig_ratio

            # Scale preview multipliers
            self._scale_preview = QSizeF(new_w / orig_w, new_h / orig_h)

            # Calculate new position to keep anchor fixed
            new_center_local = QPointF(new_w / 2, new_h / 2)

            local_anchor_relative = QPointF(0, 0)
            if self._scale_anchor_type == Canvas.HandleType.BOTTOM_RIGHT:
                local_anchor_relative = QPointF(new_w, new_h)
            elif self._scale_anchor_type == Canvas.HandleType.BOTTOM_LEFT:
                local_anchor_relative = QPointF(0, new_h)
            elif self._scale_anchor_type == Canvas.HandleType.TOP_RIGHT:
                local_anchor_relative = QPointF(new_w, 0)
            elif self._scale_anchor_type == Canvas.HandleType.TOP_LEFT:
                local_anchor_relative = QPointF(0, 0)

            v_anchor_local_new = local_anchor_relative - new_center_local

            rot_transform = QTransform().rotate(layer.rotation)
            v_anchor_global_new = rot_transform.map(v_anchor_local_new)

            new_position = self._global_anchor - v_anchor_global_new - new_center_local
            self._position_preview_delta = new_position - layer.position

            self.update()

    @override
    def mouseReleaseEvent(self, event: QMouseEvent):
        """
        Handles mouse release events to finalize transformations (move, scale, rotate).

        Args:
            event: The mouse event.
        """
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton
            and self._pan_last_pos is not None
            and getattr(self, "_space_held", False)
        ):
            self._pan_last_pos = None
            if getattr(self, "_space_held", False):
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.unsetCursor()
            event.accept()
            return

        if not self._state or not self._state.layers:
            event.ignore()
            return
        if self._mode != Canvas.Mode.MOVE:
            event.ignore()
            return
        if self._mode_status == Canvas.ModeStatus.IDLE:
            event.ignore()
            return
        if event.button() != Qt.LeftButton:
            event.ignore()
            return
        event.accept()

        layer = self._state.selected_layer
        if not layer:
            self._mode_status = Canvas.ModeStatus.IDLE
            return

        if self._mode_status == Canvas.ModeStatus.MOVING:
            self._mode_status = Canvas.ModeStatus.IDLE
            new_pos = layer.position + self._mouse_delta
            self._mouse_delta = QPointF(0.0, 0.0)
            self.position_changed.emit(new_pos)

        elif self._mode_status == Canvas.ModeStatus.ROTATING:
            self._mode_status = Canvas.ModeStatus.IDLE
            new_rotation = int(layer.rotation + self._rotation_preview) % 360
            if new_rotation < 0:
                new_rotation += 360

            self._rotation_preview = 0.0

            props = copy.deepcopy(layer.properties)
            props.rotation = new_rotation
            self._state.set_layer_properties(layer, props)

        elif self._mode_status == Canvas.ModeStatus.SCALING:
            self._mode_status = Canvas.ModeStatus.IDLE

            new_pixel_size = (
                layer.pixel_size.width() * self._scale_preview.width(),
                layer.pixel_size.height() * self._scale_preview.height(),
            )
            new_position = layer.position + self._position_preview_delta

            self._scale_preview = QSizeF(1.0, 1.0)
            self._position_preview_delta = QPointF(0.0, 0.0)

            props = copy.deepcopy(layer.properties)
            props.pixel_size = new_pixel_size
            props.position = (new_position.x(), new_position.y())
            self._state.set_layer_properties(layer, props)

        self._active_handle = Canvas.HandleType.NONE
        self._mouse_start_coords = QPointF(0.0, 0.0)
        self._mouse_delta = QPointF(0.0, 0.0)
        self._snap_guide_x = None
        self._snap_guide_y = None
        self.update()

    @override
    def mouseDoubleClickEvent(self, event: QMouseEvent):
        """
        Handles mouse double-click events to select and interact with layers.

        Args:
            event: The mouse event.
        """
        layer = self._get_layer_at_position(event.position())
        if layer:
            self.layer_double_clicked.emit(layer.uuid)
            event.accept()
        else:
            event.ignore()

    @override
    def leaveEvent(self, event):
        """Clears the cursor position display when the mouse leaves the canvas."""
        self.cursor_position_changed.emit(None, None, None, None)
        super().leaveEvent(event)

    @override
    def sizeHint(self) -> QSize:
        """
        Provides a recommended size for the widget.

        Returns:
            The recommended size.
        """
        raw_hw = float(self._cached_hoop_size[0]) if self._cached_hoop_size else 7.0
        raw_hh = float(self._cached_hoop_size[1]) if self._cached_hoop_size else 5.0
        hoop_w_in = raw_hw if math.isfinite(raw_hw) and raw_hw > 0.0 else 7.0
        hoop_h_in = raw_hh if math.isfinite(raw_hh) and raw_hh > 0.0 else 5.0
        max_w = hoop_w_in * INCHES_TO_MM
        max_h = hoop_h_in * INCHES_TO_MM
        if self._state is None:
            return QSize(
                max(1, min(65536, round(max_w * DEFAULT_SCALE_FACTOR))),
                max(1, min(65536, round(max_h * DEFAULT_SCALE_FACTOR))),
            )

        for layer in self._state.layers:
            pw = float(layer.pixel_size.width())
            ph = float(layer.pixel_size.height())
            rot = float(layer.rotation)
            px = float(layer.position.x())
            py = float(layer.position.y())
            if not all(math.isfinite(val) for val in (pw, ph, rot, px, py)):
                continue
            if pw <= 0.0 or ph <= 0.0:
                continue
            orig_w = layer.image.width() * pw
            orig_h = layer.image.height() * ph
            rot_w, rot_h = image_utils.rotated_rectangle_dimensions(orig_w, orig_h, rot)

            # Compensates anchor point issues.
            # Rotation is done from center, but position is from top-left
            diff_w = (orig_w - rot_w) / 2
            diff_h = (orig_h - rot_h) / 2

            w = px - diff_w + rot_w
            h = py - diff_h + rot_h
            if math.isfinite(w):
                max_w = max(max_w, w)
            if math.isfinite(h):
                max_h = max(max_h, h)

        raw_zoom = float(self._state.zoom_factor)
        zoom = raw_zoom if math.isfinite(raw_zoom) and raw_zoom > 0.0 else 1.0
        margin = 5
        return QSize(
            max(1, min(65536, round((max_w + margin) * zoom * DEFAULT_SCALE_FACTOR))),
            max(1, min(65536, round((max_h + margin) * zoom * DEFAULT_SCALE_FACTOR))),
        )

    #
    # Public
    #
    def on_preferences_updated(self):
        """Updates the preference cache."""
        prefs = get_global_preferences()
        self._cached_handle_color = QColor(prefs.get_canvas_handle_color_name())

        if self._state:
            self._cached_hoop_size = self._state.hoop_size
            self._cached_hoop_visible = self._state.hoop_visible
            self._cached_hoop_color = QColor(self._state.hoop_color)
            self._cached_canvas_background_color = QColor(self._state.canvas_background_color)
            self._cached_partition_background_color = QColor(self._state.partition_background_color)
        else:
            self._cached_hoop_visible = prefs.get_hoop_visible()
            self._cached_hoop_size = prefs.get_hoop_size()
            self._cached_hoop_color = QColor(prefs.get_hoop_color_name())
            self._cached_canvas_background_color = QColor(prefs.get_canvas_background_color_name())
            self._cached_partition_background_color = QColor(
                prefs.get_partition_background_color_name()
            )

    def recalculate_fixed_size(self):
        """Recalculates the fixed size of the canvas."""
        self.updateGeometry()
        new_size = self.sizeHint()
        self.setFixedSize(new_size)
        self.update()

    def render_to_qimage(self) -> QImage | None:
        """
        Renders the canvas to a QImage honoring the active ViewMode without selection handles.

        Returns:
            The rendered QImage, or None if the state is not available.
        """
        if self._state is None:
            return None
        if self._view_mode != ViewMode.PIXEL:
            self._stitch_cache.ensure_up_to_date(self._state)
        qimage = QImage(self.sizeHint(), QImage.Format.Format_ARGB32_Premultiplied)
        if qimage.isNull():
            return None
        self._paint_to_qimage(
            qimage,
            True,
            False,
            False,
            show_handles=False,
            show_reticle=False,
        )
        return qimage

    def render_stitch_preview_qimage(
        self,
        view_mode: ViewMode | int,
        max_stitches: int | None = None,
        show_hoop: bool = False,
    ) -> QImage | None:
        """Render a stateless preview image for ``view_mode`` without mutating ``Canvas``.

        Args:
            view_mode: Target rendering mode (``PIXEL``, ``REALISTIC_STITCH``, or ``TECHNICAL_STITCH``).
            max_stitches: Optional stitch cutoff count for partial playback preview.
            show_hoop: Whether to include the embroidery hoop boundary overlay.

        Returns:
            Rendered ``QImage``, or ``None`` when no project state is attached.
        """
        if self._state is None:
            return None
        target_mode = ViewMode(view_mode)
        if target_mode != ViewMode.PIXEL:
            self._stitch_cache.ensure_up_to_date(self._state)

        hint = self.sizeHint()
        max_dim = max(hint.width(), hint.height())
        if max_dim > MAX_PREVIEW_IMAGE_DIM:
            downscale = MAX_PREVIEW_IMAGE_DIM / float(max_dim)
            target_size = QSize(
                max(1, round(hint.width() * downscale)),
                max(1, round(hint.height() * downscale)),
            )
        else:
            downscale = 1.0
            target_size = hint

        qimage = QImage(target_size, QImage.Format.Format_ARGB32_Premultiplied)
        if qimage.isNull():
            return None
        self._paint_to_qimage(
            qimage,
            True,
            False,
            show_hoop,
            show_handles=False,
            view_mode_override=target_mode,
            stitch_limit_override=max_stitches,
            show_reticle=False,
            render_scale_factor=downscale,
        )
        return qimage

    @property
    def mode(self) -> Mode:
        """The current operating mode of the canvas."""
        return self._mode

    @mode.setter
    def mode(self, value: Mode) -> None:
        self._mode = value

    @property
    def view_mode(self) -> ViewMode:
        """The active pixel/stitch rendering mode."""
        return self._view_mode

    @view_mode.setter
    def view_mode(self, value: ViewMode | int) -> None:
        coerced = ViewMode(value)
        if coerced is self._view_mode and type(self._view_mode) is ViewMode:
            return
        self._view_mode = coerced
        self.view_mode_changed.emit(coerced)
        self.update()

    @property
    def show_jump_stitches(self) -> bool:
        """Whether intra-block and cross-block dashed jump overlays are drawn."""
        return self._show_jump_stitches

    @show_jump_stitches.setter
    def show_jump_stitches(self, value: bool) -> None:
        flag = bool(value)
        if flag == self._show_jump_stitches:
            return
        self._show_jump_stitches = flag
        self.update()

    @property
    def show_pixel_underlay_in_stitch_view(self) -> bool:
        """Whether a 15% opacity pixel-art underlay shows beneath stitches."""
        return self._show_pixel_underlay_in_stitch_view

    @show_pixel_underlay_in_stitch_view.setter
    def show_pixel_underlay_in_stitch_view(self, value: bool) -> None:
        flag = bool(value)
        if flag == self._show_pixel_underlay_in_stitch_view:
            return
        self._show_pixel_underlay_in_stitch_view = flag
        self.update()

    @property
    def stitch_limit(self) -> int | None:
        """Optional upper limit on drawn stitches for live playback simulation."""
        return self._stitch_limit

    @stitch_limit.setter
    def stitch_limit(self, value: int | None) -> None:
        coerced = None if value is None else max(0, int(value))
        if coerced == self._stitch_limit:
            return
        self._stitch_limit = coerced
        self.update()

    @property
    def stitch_cache(self) -> StitchPlanCache:
        """The two-tier StitchPlanCache backing this Canvas."""
        return self._stitch_cache

    @property
    def state(self) -> State:
        """The application state."""
        return self._state

    @state.setter
    def state(self, value: State) -> None:
        self._disconnect_state_signals(self._state)
        self._state = value
        self._stitch_cache.bind_state(value)
        self._connect_state_signals(value)
        self.on_preferences_updated()
        self.recalculate_fixed_size()
