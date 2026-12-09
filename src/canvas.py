# Pixem
# Copyright 2024 Ricardo Quesada
"""The main canvas widget for the application."""

import contextlib
import copy
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum, auto
from types import MappingProxyType
from typing import override

from PySide6.QtCore import QEvent, QLineF, QPointF, QRectF, QSize, QSizeF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import (
    QBrush,
    QColor,
    QContextMenuEvent,
    QFocusEvent,
    QFont,
    QFontMetricsF,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPaintDevice,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
    QResizeEvent,
    QTransform,
    QWheelEvent,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

import image_utils
import stitch_rendering
from embroidery import ColorBlock, StitchCommand, StitchPlan
from layer import Layer
from preferences import Preferences, get_global_preferences
from shape import Path, Rect
from state import State
from state_properties import StatePropertyFlags
from stitch_cache import StitchPlanCache, Tier2CacheKey, Tier2Entry
from stitch_inspector import StitchInspectionResult, inspect_stitch_at
from viewport_zoom import ViewportZoomController

# Re-export extracted stitch shader symbols and private aliases for Canvas callers and tests.
HIGH_ZOOM_DOT_SCALE_THRESHOLD = stitch_rendering.HIGH_ZOOM_DOT_SCALE_THRESHOLD
THREAD_WIDTH_MM = stitch_rendering.THREAD_WIDTH_MM
THREE_PASS_MIN_WIDTH_PX = stitch_rendering.THREE_PASS_MIN_WIDTH_PX
WCAG_TECHNICAL_MIN_RATIO = stitch_rendering.WCAG_TECHNICAL_MIN_RATIO
ViewMode = stitch_rendering.ViewMode
contrasting_thread_color = stitch_rendering.contrasting_thread_color
relative_luminance = stitch_rendering.relative_luminance
wcag_contrast_ratio = stitch_rendering.wcag_contrast_ratio
_PrimitiveBucket = stitch_rendering.PrimitiveBucket
_block_endpoints = stitch_rendering.block_endpoints
_build_block_playback_steps = stitch_rendering.build_block_playback_steps
_build_realistic_thread_lines = stitch_rendering.build_realistic_thread_lines
_draw_dashed_jumps = stitch_rendering.draw_dashed_jumps
_draw_primitive_bucket = stitch_rendering.draw_primitive_bucket
_draw_realistic_segments = stitch_rendering.draw_realistic_segments
_draw_realistic_single_pass = stitch_rendering.draw_realistic_single_pass
_draw_technical_segments = stitch_rendering.draw_technical_segments
_extract_block_buckets = stitch_rendering.extract_block_buckets
_extract_steps_slice_buckets = stitch_rendering.extract_steps_slice_buckets
_mix_color = stitch_rendering.mix_color
StitchPlaybackStep = stitch_rendering.StitchPlaybackStep

logger = logging.getLogger(__name__)

DEFAULT_SCALE_FACTOR = 5.0
INCHES_TO_MM = 25.4
DIMMED_PARTITION_OPACITY = 0.35
UNDERLAY_OPACITY = 0.15
MAX_PREVIEW_IMAGE_DIM = 4096
MAX_TIER2_TILE_DIM = 8192
MIN_ZOOM_FACTOR = 0.1
MAX_ZOOM_FACTOR = 12.0
MAX_FIT_ZOOM_FACTOR = 4.0
ZOOM_STEP_FACTOR = 1.25
INTERACTIVE_ZOOM_SETTLE_MS = 120
WHEEL_PAN_PX_PER_STEP = 48.0
MAX_PAN_MM = 10000.0
FIT_VIEWPORT_MARGIN_PX = 48.0
HANDLE_HIT_RADIUS_PX = 8.0
NUDGE_STEP_MM = 0.5
NUDGE_SHIFT_STEP_MM = 5.0
_NUDGE_KEY_DELTAS = MappingProxyType(
    {
        Qt.Key.Key_Left: (-1.0, 0.0),
        Qt.Key.Key_Right: (1.0, 0.0),
        Qt.Key.Key_Up: (0.0, -1.0),
        Qt.Key.Key_Down: (0.0, 1.0),
    }
)
_PIXEL_ASPECT_RATIOS: Mapping[str, float] = MappingProxyType(
    {
        "Square": 1.0,
        "VGA / NTSC": 1.2,
        "PAL-N": 0.83,
    }
)
_UNSET = object()


def _format_dimension(value: float) -> str:
    """Formats a hoop dimension compactly without trailing decimal zeros."""
    rounded = round(value)
    if abs(value - rounded) < 1e-6:
        return str(rounded)
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _format_transform_hud_text(
    mode_status: "Canvas.ModeStatus",
    layer: Layer | None,
    sel_offset: QPointF | None,
    sel_pixel_size: QSizeF | None,
    sel_rotation: float | None,
) -> str | None:
    """Formats the live numeric HUD readout for an active canvas transform.

    Args:
        mode_status: Current ``Canvas.ModeStatus`` interaction mode.
        layer: Selected ``Layer`` being transformed, or None.
        sel_offset: Preview top-left world position in mm, or None.
        sel_pixel_size: Preview pixel size in mm/px, or None.
        sel_rotation: Preview rotation in degrees, or None.

    Returns:
        Formatted HUD text for ``MOVING``, ``SCALING``, or ``ROTATING``,
        or None when idle or inputs are missing.
    """
    if layer is None:
        return None
    if mode_status == Canvas.ModeStatus.MOVING:
        if sel_offset is None:
            return None
        return f"X: {sel_offset.x():.1f}, Y: {sel_offset.y():.1f} mm"
    if mode_status == Canvas.ModeStatus.SCALING:
        if sel_pixel_size is None:
            return None
        w = layer.image.width() * sel_pixel_size.width()
        h = layer.image.height() * sel_pixel_size.height()
        return (
            f"{w:.1f} × {h:.1f} mm  "
            f"({sel_pixel_size.width():.2f}×{sel_pixel_size.height():.2f} mm/px)"
        )
    if mode_status == Canvas.ModeStatus.ROTATING:
        if sel_rotation is None:
            return None
        return f"{round(sel_rotation) % 360}°"
    return None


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
    """Allocates a transparent premultiplied tile and world-mapped QPainter, or None if invalid."""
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


def _acquire_transparent_tile_image(
    existing: QImage | None,
    img_w: int,
    img_h: int,
    dpr: float,
) -> QImage | None:
    """Reuses ``existing`` by clearing it if geometry matches, or allocates a fresh tile."""
    if img_w <= 0 or img_h <= 0 or max(img_w, img_h) > MAX_TIER2_TILE_DIM:
        return None
    if (
        existing is not None
        and not existing.isNull()
        and existing.width() == img_w
        and existing.height() == img_h
        and abs(float(existing.devicePixelRatioF()) - dpr) < 1e-4
    ):
        existing.fill(Qt.GlobalColor.transparent)
        return existing
    img = QImage(img_w, img_h, QImage.Format.Format_ARGB32_Premultiplied)
    if img.isNull():
        return None
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.GlobalColor.transparent)
    return img


def _open_tile_world_painter(img: QImage, scale: float, bounds_mm: QRectF) -> QPainter:
    """Opens an anti-aliased world-mm QPainter over a snapped tile image."""
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)
    painter.translate(-bounds_mm.x(), -bounds_mm.y())
    return painter


@dataclass(slots=True)
class _PartialLayerPlaybackBuffer:
    """Reusable append-only raster cache for partial Stitch Simulator playback."""

    key: tuple
    img_w: int
    img_h: int
    dpr: float
    bounds_mm: QRectF
    primary_image: QImage
    dimmed_image: QImage | None = None
    primary_jump_image: QImage | None = None
    dimmed_jump_image: QImage | None = None
    composite_image: QImage | None = None
    rendered_count: int = 0
    drawn_indices: set[int] = None  # type: ignore[assignment]
    reticle_pt: tuple[float, float] | None = None
    reticle_color: QColor | None = None

    def __post_init__(self) -> None:
        if self.drawn_indices is None:
            self.drawn_indices = set()


def _needle_position_at_limit(
    plan: StitchPlan,
    state: State,
    stitch_limit: int,
) -> tuple[float, float] | None:
    """Return world ``(x_mm, y_mm)`` of the active needle at ``stitch_limit``.

    Skips whole layers and ``ColorBlock``s in O(1) using cached
    ``needle_stitch_count`` before scanning inside the single active block.

    Returns:
        World ``(x_mm, y_mm)`` of the active needle, or None when
        ``stitch_limit <= 0`` or fewer visible stitches exist.
    """
    if stitch_limit <= 0:
        return None
    blocks_by_layer: dict[str | None, list[ColorBlock]] = {}
    for block in plan.blocks:
        blocks_by_layer.setdefault(block.layer_uuid, []).append(block)

    remaining = stitch_limit
    for layer in state.layers:
        if not layer.visible or layer.opacity <= 0.0:
            continue
        for block in blocks_by_layer.get(layer.uuid, ()):
            blk_count = block.needle_stitch_count
            if blk_count <= 0:
                continue
            if remaining > blk_count:
                remaining -= blk_count
                continue
            for run in block.runs:
                for stitch in run.stitches:
                    if stitch.command != StitchCommand.STITCH:
                        continue
                    remaining -= 1
                    if remaining == 0:
                        return (stitch.x_mm, stitch.y_mm)
    return None


def _painter_device_pixel_ratio(painter: QPainter) -> float:
    """Return the active finite device pixel ratio >= 1.0 for ``painter``."""
    device = painter.device()
    if device is None:
        return 1.0
    dpr = float(device.devicePixelRatioF())
    if not math.isfinite(dpr) or dpr < 1.0:
        return 1.0
    return dpr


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
    """Computes world-mm bounding box `(min_x, min_y, max_x, max_y)`, or None when empty."""
    min_x = math.inf
    min_y = math.inf
    max_x = -math.inf
    max_y = -math.inf
    has_bounds = False
    for block in blocks:
        blk_bounds = block.bounds_mm
        if blk_bounds is None:
            continue
        has_bounds = True
        bx0, by0, bx1, by1 = blk_bounds
        min_x = min(min_x, bx0)
        min_y = min(min_y, by0)
        max_x = max(max_x, bx1)
        max_y = max(max_y, by1)

    if include_underlay:
        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)
        tr = _center_rotation_transform(rect.center(), layer.rotation)
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()):
            mapped = tr.map(corner)
            has_bounds = True
            mx, my = mapped.x(), mapped.y()
            min_x = min(min_x, mx)
            min_y = min(min_y, my)
            max_x = max(max_x, mx)
            max_y = max(max_y, my)

    if not has_bounds:
        return None
    return (min_x, min_y, max_x, max_y)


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


@dataclass
class _SnapTracker:
    """Tracks the closest horizontal and vertical snap deltas within a threshold.

    Attributes:
        threshold_mm: Maximum snap distance in world millimeters.
        best_dx: Smallest X snap delta seen so far, or `None`.
        best_dy: Smallest Y snap delta seen so far, or `None`.
        guide_x: Target X guide line coordinate matching `best_dx`, or `None`.
        guide_y: Target Y guide line coordinate matching `best_dy`, or `None`.
    """

    threshold_mm: float
    best_dx: float | None = None
    best_dy: float | None = None
    guide_x: float | None = None
    guide_y: float | None = None

    def update_x(self, delta: float, target_val: float) -> None:
        """Records `delta` and guide `target_val` if closer than any prior X snap."""
        if abs(delta) <= self.threshold_mm and (
            self.best_dx is None or abs(delta) < abs(self.best_dx)
        ):
            self.best_dx = delta
            self.guide_x = target_val

    def update_y(self, delta: float, target_val: float) -> None:
        """Records `delta` and guide `target_val` if closer than any prior Y snap."""
        if abs(delta) <= self.threshold_mm and (
            self.best_dy is None or abs(delta) < abs(self.best_dy)
        ):
            self.best_dy = delta
            self.guide_y = target_val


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
    """The main drawing area of the Pixem application.

    It's responsible for rendering the image layers, handling user input for
    navigation (panning, zooming), and layer manipulation (moving, selecting).
    """

    ViewMode = ViewMode

    position_changed = Signal(QPointF)
    layer_selection_changed = Signal(str)
    layer_double_clicked = Signal(str)
    cursor_position_changed = Signal(object, object, object, object)
    view_mode_changed = Signal(object)
    stitch_hovered = Signal(object)
    canvas_context_menu_requested = Signal(object, object)
    viewport_changed = Signal(float, float, float)

    class Mode(IntEnum):
        """The operating mode of the canvas."""

        MOVE = auto()
        DRAWING = auto()

    class HandleType(IntEnum):
        """Interactive selection handle identifiers around a layer."""

        NONE = 0
        TOP_LEFT = 1
        TOP_RIGHT = 2
        BOTTOM_LEFT = 3
        BOTTOM_RIGHT = 4
        ROTATION = 5

    _SCALE_ANCHOR_MAP: Mapping[HandleType, HandleType] = MappingProxyType(
        {
            HandleType.TOP_LEFT: HandleType.BOTTOM_RIGHT,
            HandleType.TOP_RIGHT: HandleType.BOTTOM_LEFT,
            HandleType.BOTTOM_LEFT: HandleType.TOP_RIGHT,
            HandleType.BOTTOM_RIGHT: HandleType.TOP_LEFT,
        }
    )

    class ModeStatus(IntEnum):
        """Current interactive manipulation state of the canvas."""

        IDLE = auto()
        MOVING = auto()
        SCALING = auto()
        ROTATING = auto()

    def __init__(
        self,
        state: State | None,
        stitch_cache: StitchPlanCache | None = None,
    ):
        """Initializes the instance.

        Args:
            state: Application state holding layers and project properties, or `None` when
                no document is loaded.
            stitch_cache: Optional shared `StitchPlanCache` instance; a canvas-owned cache
                is created if `None`.
        """
        super().__init__()
        self._state = state
        self._view_mode = ViewMode.PIXEL
        self._show_jump_stitches = True
        self._show_pixel_underlay_in_stitch_view = False
        self._stitch_limit: int | None = None
        self._quick_peek_pixel_active = False
        self._follow_needle = False
        self._last_hovered_stitch: StitchInspectionResult | None = None
        self._playback_steps_plan_id: int | None = None
        self._playback_steps_cache: dict[tuple[int, str | None], tuple[StitchPlaybackStep, ...]] = (
            {}
        )
        self._partial_playback_buffers: dict[str, _PartialLayerPlaybackBuffer] = {}

        self._stitch_cache: StitchPlanCache = (
            stitch_cache if stitch_cache is not None else StitchPlanCache(state, parent=self)
        )
        if stitch_cache is not None and state is not None:
            self._stitch_cache.bind_state(state)
        self._stitch_cache.plan_updated.connect(self._on_stitch_plan_updated)

        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        preferences = get_global_preferences()
        self._init_cached_appearance(preferences)
        self._view_center_mm = self._hoop_center_mm()
        self._mouse_start_coords = QPointF(0.0, 0.0)
        self._mouse_start_world = QPointF(0.0, 0.0)
        self._mouse_delta = QPointF(0.0, 0.0)
        self._scale_preview = QSizeF(1.0, 1.0)
        self._position_preview_delta = QPointF(0.0, 0.0)
        self._rotation_preview = 0.0
        self._active_handle = Canvas.HandleType.NONE
        self._pan_last_pos: QPointF | None = None
        self._space_held = False
        self._start_rotation = 0.0
        self._start_pixel_size = QSizeF(1.0, 1.0)
        self._start_position = QPointF(0.0, 0.0)
        self._scale_anchor_type = Canvas.HandleType.NONE
        self._global_anchor = QPointF(0.0, 0.0)
        self._scale_unlocked_aspect = False
        self._hud_cursor_px: QPointF | None = None

        self._cached_grid_visible = preferences.get_grid_visible()
        self._cached_grid_size = preferences.get_grid_size_mm()
        self._snap_guide_x: float | None = None
        self._snap_guide_y: float | None = None

        self._mode = Canvas.Mode.MOVE
        self._mode_status = Canvas.ModeStatus.IDLE
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._is_interactive_zooming = False
        self._gesture_pinch_active = False
        self._zoom_settle_timer = QTimer(self)
        self._zoom_settle_timer.setSingleShot(True)
        self._zoom_settle_timer.setInterval(INTERACTIVE_ZOOM_SETTLE_MS)
        self._zoom_settle_timer.timeout.connect(self._on_zoom_settle_timeout)

        self._zoom_controller = ViewportZoomController(parent=self)
        self._zoom_controller.set_viewport(self)
        self._zoom_controller.zoom_by.connect(self._on_zoom_by)
        self._zoom_controller.pan_by.connect(self._on_pan_by)
        self._zoom_controller.gesture_started.connect(self._on_zoom_gesture_begin)
        self._zoom_controller.gesture_ended.connect(self._on_zoom_gesture_end)
        self._zoom_controller.smart_zoom_requested.connect(self.smart_zoom)
        self._zoom_controller.attach(self)

        self._connect_state_signals(self._state)
        self._connect_preference_signals(preferences)
        self.recalculate_fixed_size()

    def _init_cached_appearance(self, preferences: Preferences) -> None:
        self._cached_handle_color = QColor(preferences.get_canvas_handle_color_name())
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
            return
        self._cached_hoop_size = self._state.hoop_size
        self._cached_hoop_color = QColor(self._state.hoop_color)
        self._cached_hoop_visible = self._state.hoop_visible
        self._cached_partition_background_color = QColor(self._state.partition_background_color)
        self._cached_canvas_background_color = QColor(self._state.canvas_background_color)

    def _connect_preference_signals(self, preferences: Preferences) -> None:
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

    def _hoop_dimensions_in(self) -> tuple[float, float]:
        raw_hw = float(self._cached_hoop_size[0]) if self._cached_hoop_size else 7.0
        raw_hh = float(self._cached_hoop_size[1]) if self._cached_hoop_size else 5.0
        hoop_w_in = raw_hw if math.isfinite(raw_hw) and raw_hw > 0.0 else 7.0
        hoop_h_in = raw_hh if math.isfinite(raw_hh) and raw_hh > 0.0 else 5.0
        return hoop_w_in, hoop_h_in

    def _hoop_dimensions_mm(self) -> tuple[float, float]:
        hoop_w_in, hoop_h_in = self._hoop_dimensions_in()
        return hoop_w_in * INCHES_TO_MM, hoop_h_in * INCHES_TO_MM

    def _hoop_center_mm(self) -> QPointF:
        hoop_w_mm, hoop_h_mm = self._hoop_dimensions_mm()
        return QPointF(hoop_w_mm * 0.5, hoop_h_mm * 0.5)

    def _effective_scale(self) -> float:
        raw_zoom = float(self._state.zoom_factor) if self._state is not None else 1.0
        zoom = raw_zoom if math.isfinite(raw_zoom) and raw_zoom > 0.0 else 1.0
        return zoom * DEFAULT_SCALE_FACTOR

    def _viewport_origin_px(self) -> QPointF:
        scale = self._effective_scale()
        return QPointF(
            self.width() * 0.5 - self._view_center_mm.x() * scale,
            self.height() * 0.5 - self._view_center_mm.y() * scale,
        )

    def world_to_screen(self, point_mm: QPointF) -> QPointF:
        """Maps world millimeter coordinates to widget pixel coordinates."""
        scale = self._effective_scale()
        vp_center = QPointF(self.width() * 0.5, self.height() * 0.5)
        return vp_center + (point_mm - self._view_center_mm) * scale

    def screen_to_world(self, pos_px: QPointF) -> QPointF:
        """Maps widget pixel coordinates to world millimeter coordinates."""
        scale = self._effective_scale()
        vp_center = QPointF(self.width() * 0.5, self.height() * 0.5)
        return self._view_center_mm + (pos_px - vp_center) / scale

    def viewport_offsets_px(self) -> tuple[float, float, float]:
        """Returns ``(offset_x_px, offset_y_px, scale_px_per_mm)`` for ruler sync."""
        origin = self._viewport_origin_px()
        return (-origin.x(), -origin.y(), self._effective_scale())

    def _emit_viewport_changed(self) -> None:
        self.viewport_changed.emit(*self.viewport_offsets_px())

    @property
    def view_center_mm(self) -> QPointF:
        """World millimeter coordinate currently centered in the viewport."""
        return QPointF(self._view_center_mm)

    def set_view_center_mm(self, center_mm: QPointF) -> None:
        """Sets the world millimeter coordinate centered in the viewport, clamped to pan bounds."""
        cx = float(center_mm.x())
        cy = float(center_mm.y())
        if not (math.isfinite(cx) and math.isfinite(cy)):
            return
        clamped = QPointF(
            max(-MAX_PAN_MM, min(MAX_PAN_MM, cx)),
            max(-MAX_PAN_MM, min(MAX_PAN_MM, cy)),
        )
        if clamped == self._view_center_mm:
            return
        self._view_center_mm = clamped
        self._emit_viewport_changed()
        self.update()

    def pan_by_pixels(self, dx_px: float, dy_px: float) -> None:
        """Pans the canvas content by ``(dx_px, dy_px)`` screen pixels."""
        dx = float(dx_px)
        dy = float(dy_px)
        if not (math.isfinite(dx) and math.isfinite(dy)) or (dx == 0.0 and dy == 0.0):
            return
        scale = self._effective_scale()
        self.set_view_center_mm(
            QPointF(
                self._view_center_mm.x() - dx / scale,
                self._view_center_mm.y() - dy / scale,
            )
        )

    def center_on_hoop(self) -> None:
        """Centers the viewport camera on the center of the embroidery hoop."""
        self.set_view_center_mm(self._hoop_center_mm())

    @Slot(float, float)
    def _on_pan_by(self, dx_px: float, dy_px: float) -> None:
        self.pan_by_pixels(dx_px, dy_px)

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._emit_viewport_changed()

    def _apply_state_zoom(self, zoom: float) -> None:
        if not self._state:
            return
        self._state.zoom_factor = zoom

    @Slot()
    def _on_zoom_gesture_begin(self) -> None:
        self._gesture_pinch_active = True
        self._is_interactive_zooming = True
        self._zoom_settle_timer.stop()

    @Slot()
    def _on_zoom_gesture_end(self) -> None:
        self._gesture_pinch_active = False
        if self._is_interactive_zooming:
            self._is_interactive_zooming = False
            self._zoom_settle_timer.stop()
            self.update()

    @Slot()
    def _on_zoom_settle_timeout(self) -> None:
        if self._gesture_pinch_active:
            return
        if self._is_interactive_zooming:
            self._is_interactive_zooming = False
            self.update()

    @Slot(float, object, bool)
    def _on_zoom_by(
        self,
        multiplier: float,
        anchor_viewport_pos: QPointF | None,
        interactive: bool,
    ) -> None:
        if not self._state:
            return
        self.set_zoom_factor(
            self._state.zoom_factor * multiplier,
            anchor_viewport_pos,
            interactive=interactive,
        )

    def set_zoom_factor(
        self,
        target_zoom: float,
        anchor_viewport_pos: QPointF | None = None,
        *,
        interactive: bool = False,
    ) -> None:
        """Set the canvas zoom factor, anchored at ``anchor_viewport_pos``.

        Args:
            target_zoom: Desired zoom multiplier (clamped to ``[0.1, 12.0]``).
            anchor_viewport_pos: Anchor point in canvas viewport coordinates,
                or ``None`` to anchor around the viewport center.
            interactive: True during continuous pinch or wheel input to enable
                two-phase Tier-2 stitch tile scaling until input settles.
        """
        if not self._state or not math.isfinite(target_zoom):
            return

        new_zoom = max(MIN_ZOOM_FACTOR, min(MAX_ZOOM_FACTOR, float(target_zoom)))
        old_zoom = float(self._state.zoom_factor)
        if abs(new_zoom - old_zoom) < 1e-6:
            return

        if interactive:
            self._is_interactive_zooming = True
            if not self._gesture_pinch_active:
                self._zoom_settle_timer.start()
        else:
            self._gesture_pinch_active = False
            self._is_interactive_zooming = False
            self._zoom_settle_timer.stop()

        anchor_px = (
            QPointF(anchor_viewport_pos)
            if anchor_viewport_pos is not None
            else QPointF(self.width() * 0.5, self.height() * 0.5)
        )
        world_before = self.screen_to_world(anchor_px)
        self._apply_state_zoom(new_zoom)
        world_after = self.screen_to_world(anchor_px)
        delta_mm = world_before - world_after
        if abs(delta_mm.x()) > 1e-12 or abs(delta_mm.y()) > 1e-12:
            self._view_center_mm = QPointF(
                max(-MAX_PAN_MM, min(MAX_PAN_MM, self._view_center_mm.x() + delta_mm.x())),
                max(-MAX_PAN_MM, min(MAX_PAN_MM, self._view_center_mm.y() + delta_mm.y())),
            )
        self._emit_viewport_changed()
        self.update()

    def zoom_in(self) -> None:
        """Increases the canvas zoom factor by 25%, clamped at 12.0x."""
        if self._state:
            self.set_zoom_factor(self._state.zoom_factor * ZOOM_STEP_FACTOR)

    def zoom_out(self) -> None:
        """Decreases the canvas zoom factor by 20%, clamped at 0.1x."""
        if self._state:
            self.set_zoom_factor(self._state.zoom_factor / ZOOM_STEP_FACTOR)

    def zoom_reset(self) -> None:
        """Resets the canvas zoom factor to 1.0."""
        if self._state:
            self.set_zoom_factor(1.0)

    def _compute_fit_view(self) -> tuple[float, QPointF] | None:
        if not self._state:
            return None

        vw = self.width()
        vh = self.height()
        if vw <= 0 or vh <= 0:
            return None

        hoop_w_mm, hoop_h_mm = self._hoop_dimensions_mm()
        min_x = 0.0
        min_y = 0.0
        max_x = hoop_w_mm
        max_y = hoop_h_mm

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
            diff_w = (orig_w - rot_w) * 0.5
            diff_h = (orig_h - rot_h) * 0.5
            lx0 = px + diff_w
            ly0 = py + diff_h
            min_x = min(min_x, lx0)
            min_y = min(min_y, ly0)
            max_x = max(max_x, lx0 + rot_w)
            max_y = max(max_y, ly0 + rot_h)

        center_mm = QPointF((min_x + max_x) * 0.5, (min_y + max_y) * 0.5)
        target_w = max(10.0, float(vw) - FIT_VIEWPORT_MARGIN_PX)
        target_h = max(10.0, float(vh) - FIT_VIEWPORT_MARGIN_PX)
        world_w = max(1.0, max_x - min_x)
        world_h = max(1.0, max_y - min_y)

        target_zoom = min(
            target_w / (world_w * DEFAULT_SCALE_FACTOR),
            target_h / (world_h * DEFAULT_SCALE_FACTOR),
        )
        fit_zoom = max(MIN_ZOOM_FACTOR, min(MAX_FIT_ZOOM_FACTOR, target_zoom))
        return fit_zoom, center_mm

    def zoom_fit(self) -> None:
        """Fits and centers the hoop and layers in the viewport."""
        fit_view = self._compute_fit_view()
        if fit_view is None or self._state is None:
            return
        fit_zoom, center_mm = fit_view
        self._gesture_pinch_active = False
        self._is_interactive_zooming = False
        self._zoom_settle_timer.stop()
        self._view_center_mm = center_mm
        self._apply_state_zoom(fit_zoom)
        self._emit_viewport_changed()
        self.update()

    @Slot(object)
    def smart_zoom(self, anchor_viewport_pos: QPointF | None = None) -> None:
        """Toggle between fit-to-viewport zoom and close-up inspection zoom."""
        fit_view = self._compute_fit_view()
        if fit_view is None or not self._state:
            return
        fit_zoom, _center_mm = fit_view
        current = float(self._state.zoom_factor)
        if abs(current - fit_zoom) <= 0.05 * fit_zoom:
            target = min(MAX_ZOOM_FACTOR, max(1.0, fit_zoom * 2.0))
            self.set_zoom_factor(target, anchor_viewport_pos, interactive=False)
        else:
            self.zoom_fit()

    def _draw_grid(self, painter: QPainter) -> None:
        painter.save()
        painter.setPen(QPen(QColor(200, 200, 200, 100), 0))  # 0 width = 1px cosmetic pen

        hoop_w = self._cached_hoop_size[0] * INCHES_TO_MM
        hoop_h = self._cached_hoop_size[1] * INCHES_TO_MM
        grid_size = self._cached_grid_size

        x = 0.0
        while x <= hoop_w:
            painter.drawLine(QPointF(x, 0), QPointF(x, hoop_h))
            x += grid_size

        y = 0.0
        while y <= hoop_h:
            painter.drawLine(QPointF(0, y), QPointF(hoop_w, y))
            y += grid_size
        painter.restore()

    def _draw_hoop(self, painter: QPainter) -> None:
        hoop_w = self._cached_hoop_size[0] * INCHES_TO_MM
        hoop_h = self._cached_hoop_size[1] * INCHES_TO_MM
        painter.save()
        painter.setPen(QPen(self._cached_hoop_color, 1, Qt.PenStyle.DashDotDotLine))
        path = QPainterPath()
        path.moveTo(0.0, 0.0)
        path.lineTo(0.0, hoop_h)
        path.lineTo(hoop_w, hoop_h)
        path.lineTo(hoop_w, 0.0)
        path.lineTo(0.0, 0.0)
        painter.drawPath(path)
        painter.restore()

    def _draw_snap_guides(self, painter: QPainter, scale: float) -> None:
        painter.save()
        painter.setPen(QPen(QColor(255, 69, 0, 180), 1.5 / scale, Qt.PenStyle.DashLine))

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

    def _compute_selected_layer_preview(
        self, selected_layer: Layer | None
    ) -> tuple[QPointF | None, QSizeF | None, float | None]:
        if selected_layer is None:
            return None, None, None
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
        return sel_offset, sel_pixel_size, sel_rotation

    def _draw_workspace_artboard(
        self,
        painter: QPainter,
        origin_px: QPointF,
        scale: float,
        bg_color: QColor,
        show_background_color: bool,
        show_hoop: bool,
    ) -> None:
        is_dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        desk_color = QColor(26, 26, 28) if is_dark else QColor(216, 218, 222)
        painter.fillRect(QRectF(0.0, 0.0, float(self.width()), float(self.height())), desk_color)

        hoop_w_in, hoop_h_in = self._hoop_dimensions_in()
        hoop_w_mm = hoop_w_in * INCHES_TO_MM
        hoop_h_mm = hoop_h_in * INCHES_TO_MM
        hoop_rect_px = QRectF(origin_px.x(), origin_px.y(), hoop_w_mm * scale, hoop_h_mm * scale)

        shadow_alpha_base = 55 if is_dark else 26
        for spread, y_off, alpha in (
            (8.0, 6.0, shadow_alpha_base // 3),
            (4.0, 3.0, shadow_alpha_base // 2),
            (1.5, 1.5, shadow_alpha_base),
        ):
            painter.fillRect(
                hoop_rect_px.adjusted(-spread, -spread + y_off, spread, spread + y_off),
                QColor(0, 0, 0, alpha),
            )

        if show_background_color:
            painter.fillRect(hoop_rect_px, bg_color)

        border_color = QColor(255, 255, 255, 34) if is_dark else QColor(0, 0, 0, 48)
        painter.save()
        painter.setPen(QPen(border_color, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(hoop_rect_px)

        if show_hoop:
            label = (
                f"{_format_dimension(hoop_w_in)}×{_format_dimension(hoop_h_in)} in "
                f"({_format_dimension(hoop_w_mm)} × {_format_dimension(hoop_h_mm)} mm)"
            )
            label_color = QColor(180, 180, 185) if is_dark else QColor(90, 95, 105)
            font = painter.font()
            font.setPointSize(9)
            painter.setFont(font)
            painter.setPen(label_color)
            painter.drawText(QPointF(hoop_rect_px.left(), hoop_rect_px.top() - 6.0), label)

        painter.restore()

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
        """Renders the canvas to a QPaintDevice.

        Args:
            image: Target QPaintDevice (`Canvas` widget or offscreen `QImage`).
            show_background_color: Whether to fill the background before drawing layers.
            show_selected_partition: Whether to highlight the selected partition.
            show_hoop: Whether to render the hoop boundary outline.
            show_handles: Whether to render interactive layer selection handles.
            view_mode_override: Optional stateless override for `ViewMode`.
            stitch_limit_override: Optional stateless override for `stitch_limit`.
            show_reticle: Whether to render the needle reticle during partial playback.
            render_scale_factor: Downscale multiplier applied when exporting preview thumbnails.
        """
        active_view_mode = (
            self._view_mode if view_mode_override is None else ViewMode(view_mode_override)
        )
        if view_mode_override is None and self._quick_peek_pixel_active:
            active_view_mode = ViewMode.PIXEL
        active_stitch_limit = (
            self._stitch_limit if stitch_limit_override is _UNSET else stitch_limit_override
        )
        if active_stitch_limit is not None:
            active_stitch_limit = max(0, int(active_stitch_limit))

        bg_color = self._cached_canvas_background_color
        scale = self._state.zoom_factor * DEFAULT_SCALE_FACTOR * render_scale_factor
        painter = QPainter(image)
        if isinstance(image, QImage):
            if show_background_color:
                logical_size = image.deviceIndependentSize()
                painter.fillRect(
                    QRectF(0, 0, logical_size.width(), logical_size.height()), bg_color
                )
            painter.scale(scale, scale)
        else:
            origin_px = self._viewport_origin_px()
            self._draw_workspace_artboard(
                painter,
                origin_px,
                scale,
                bg_color,
                show_background_color,
                show_hoop,
            )
            painter.translate(origin_px.x(), origin_px.y())
            painter.scale(scale, scale)

        if self._cached_grid_visible:
            self._draw_grid(painter)

        selected_layer = self._state.selected_layer
        sel_offset, sel_pixel_size, sel_rotation = self._compute_selected_layer_preview(
            selected_layer
        )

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

        if show_hoop:
            self._draw_hoop(painter)

        if self._snap_guide_x is not None or self._snap_guide_y is not None:
            self._draw_snap_guides(painter, scale)

        if not isinstance(image, QImage) and show_handles:
            hud_text = _format_transform_hud_text(
                self._mode_status, selected_layer, sel_offset, sel_pixel_size, sel_rotation
            )
            if hud_text is not None and self._hud_cursor_px is not None:
                self._draw_transform_hud(painter, hud_text, self._hud_cursor_px)

        painter.end()

    def _draw_transform_hud(self, painter: QPainter, text: str, cursor_px: QPointF) -> None:
        """Draws a floating translucent HUD pill near ``cursor_px`` in screen coords."""
        painter.save()
        painter.resetTransform()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        font = QFont(painter.font())
        font.setPointSize(9)
        font.setBold(False)
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        pad_x = 8.0
        pad_y = 4.0
        pill_w = metrics.horizontalAdvance(text) + 2.0 * pad_x
        pill_h = metrics.height() + 2.0 * pad_y

        margin = 6.0
        max_x = max(margin, float(self.width()) - pill_w - margin)
        max_y = max(margin, float(self.height()) - pill_h - margin)
        pill_x = max(margin, min(cursor_px.x() + 16.0, max_x))
        pill_y = max(margin, min(cursor_px.y() + 16.0, max_y))
        pill_rect = QRectF(pill_x, pill_y, pill_w, pill_h)

        painter.setPen(QPen(QColor(255, 255, 255, 70), 1.0))
        painter.setBrush(QBrush(QColor(24, 24, 28, 220)))
        painter.drawRoundedRect(pill_rect, 5.0, 5.0)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    def _draw_selected_partition_overlay(self, painter: QPainter, layer: Layer) -> None:
        offset = layer.position
        painter.save()
        scaled_x = layer.image.width() * layer.pixel_size.width()
        scaled_y = layer.image.height() * layer.pixel_size.height()
        painter.translate(scaled_x / 2 + offset.x(), scaled_y / 2 + offset.y())
        painter.rotate(layer.rotation)
        painter.translate(-(scaled_x / 2 + offset.x()), -(scaled_y / 2 + offset.y()))

        painter.setPen(QPen(Qt.GlobalColor.gray, 0.2, Qt.PenStyle.SolidLine))
        brush = painter.brush()
        brush.setColor(self._cached_partition_background_color)
        brush.setStyle(Qt.BrushStyle.SolidPattern)
        painter.setBrush(brush)

        pixel_w = layer.pixel_size.width()
        pixel_h = layer.pixel_size.height()
        partition = layer.partitions.get(layer.selected_partition_uuid)
        if partition is not None:
            for shape in partition.route:
                if isinstance(shape, Rect):
                    x, y = shape.x, shape.y
                    polygon = [
                        QPointF(offset.x() + x * pixel_w, offset.y() + y * pixel_h),
                        QPointF(offset.x() + (x + 1) * pixel_w, offset.y() + y * pixel_h),
                        QPointF(offset.x() + (x + 1) * pixel_w, offset.y() + (y + 1) * pixel_h),
                        QPointF(offset.x() + x * pixel_w, offset.y() + (y + 1) * pixel_h),
                    ]
                    # drawPolygon supports floating-point coordinates cleanly.
                    painter.drawPolygon(polygon)
                elif isinstance(shape, Path) and shape.path:
                    q_points = [
                        QPointF(offset.x() + p.x * pixel_w, offset.y() + p.y * pixel_h)
                        for p in shape.path
                    ]
                    painter.save()
                    painter.setPen(
                        QPen(
                            self._cached_partition_background_color,
                            0.3,
                            Qt.PenStyle.DashLine,
                        )
                    )
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawPolyline(q_points)
                    painter.restore()
        else:
            logger.warning(
                "paintEvent: key %s not found in layer %s",
                layer.selected_partition_uuid,
                layer.uuid,
            )
        painter.restore()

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
        """Renders pixel-art layer bitmaps, handles, and partition highlight overlay."""
        for layer in self._state.layers:
            if (
                selected_layer
                and layer.uuid == selected_layer.uuid
                and sel_offset is not None
                and sel_pixel_size is not None
                and sel_rotation is not None
            ):
                offset = sel_offset
                pixel_size = sel_pixel_size
                rotation = sel_rotation
            else:
                offset = layer.position
                pixel_size = layer.pixel_size
                rotation = layer.rotation

            if not layer.visible:
                continue

            painter.save()
            painter.setOpacity(layer.opacity)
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
            painter.translate(-(scaled_x / 2 + offset.x()), -(scaled_y / 2 + offset.y()))
            painter.drawImage(offset, transformed_image)
            painter.restore()

            if show_handles and selected_layer and layer.uuid == selected_layer.uuid:
                self._draw_layer_handles(painter, offset, pixel_size, rotation)

        layer = self._state.selected_layer
        if (
            layer is not None
            and layer.selected_partition_uuid is not None
            and layer.visible
            and self._mode_status == Canvas.ModeStatus.IDLE
            and show_selected_partition
        ):
            self._draw_selected_partition_overlay(painter, layer)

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
        """Fetches or rasterizes the Tier-2 cache tile for a single layer.

        Returns:
            Cached or newly rasterized ``Tier2Entry``, or None when the layer
            has no drawable stitch bounds or rasterization is skipped.
        """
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
        bounds_mm, img_w, img_h = _snap_bounds_to_scale(
            raw_bounds[0], raw_bounds[1], raw_bounds[2], raw_bounds[3], scale * dpr, pad_mm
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
        tiles = self._render_tier2_tiles(
            layer=layer,
            block_buckets=block_buckets,
            bounds_mm=bounds_mm,
            img_w=img_w,
            img_h=img_h,
            dpr=dpr,
            scale=scale,
            view_mode=view_mode,
            bg_color=bg_color,
            show_underlay=show_underlay,
            selected_partition_uuid=selected_partition_uuid,
        )
        if tiles is None:
            return None
        stitch_image, jump_image = tiles
        entry = Tier2Entry(
            stitch_image=stitch_image,
            jump_image=jump_image,
            bounds_mm=bounds_mm,
        )
        self._stitch_cache.put_tier2(cache_key, entry)
        return entry

    def _render_tier2_tiles(
        self,
        layer: Layer,
        block_buckets: list[tuple[ColorBlock, _PrimitiveBucket, _PrimitiveBucket]],
        bounds_mm: QRectF,
        img_w: int,
        img_h: int,
        dpr: float,
        scale: float,
        view_mode: ViewMode,
        bg_color: QColor,
        show_underlay: bool,
        selected_partition_uuid: str | None,
    ) -> tuple[QImage, QImage | None] | None:
        has_any_jumps = any(
            pri.intra_jumps
            or pri.intra_trim_jumps
            or (selected_partition_uuid is not None and (dim.intra_jumps or dim.intra_trim_jumps))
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
            _draw_primitive_bucket(
                stitch_painter, primary, QColor(block.color_hex), bg_color, view_mode, scale
            )
            if jump_painter is not None:
                _draw_dashed_jumps(jump_painter, primary.intra_trim_jumps, scale, trimless=False)
                _draw_dashed_jumps(jump_painter, primary.intra_jumps, scale, trimless=True)

        stitch_painter.end()
        if jump_painter is not None:
            jump_painter.end()
        return stitch_image, jump_image

    def _paint_dimmed_pass(
        self,
        target_painter: QPainter,
        opacity: float,
        img_w: int,
        img_h: int,
        dpr: float,
        scale: float,
        bounds_mm: QRectF | None,
        draw_fn: object,
    ) -> None:
        # Draw dimmed geometry at full opacity into a scratch buffer first so
        # overlapping thread passes blend uniformly without seam darkening.
        scratch_tile = (
            _make_tile_image_and_painter(img_w, img_h, dpr, scale, bounds_mm)
            if bounds_mm is not None and img_w > 0 and img_h > 0
            else None
        )
        if scratch_tile is not None and bounds_mm is not None:
            scratch_img, scratch_painter = scratch_tile
            draw_fn(scratch_painter)
            scratch_painter.end()
            target_painter.save()
            target_painter.setOpacity(opacity)
            target_painter.drawImage(bounds_mm, scratch_img)
            target_painter.restore()
            return

        target_painter.save()
        target_painter.setOpacity(opacity)
        draw_fn(target_painter)
        target_painter.restore()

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
        """Composites dimmed non-selected partition stitches without seam darkening."""
        has_dimmed_stitches = any(
            dimmed.segments or dimmed.dot_points or dimmed.start_points or dimmed.trim_points
            for _blk, _pri, dimmed in block_buckets
        )
        if has_dimmed_stitches:

            def draw_dimmed_stitches(p: QPainter) -> None:
                for block, _pri, dimmed in block_buckets:
                    _draw_primitive_bucket(
                        p, dimmed, QColor(block.color_hex), bg_color, view_mode, scale
                    )

            self._paint_dimmed_pass(
                stitch_painter,
                DIMMED_PARTITION_OPACITY,
                img_w,
                img_h,
                dpr,
                scale,
                bounds_mm,
                draw_dimmed_stitches,
            )

        has_dimmed_jumps = any(
            dimmed.intra_jumps or dimmed.intra_trim_jumps for _blk, _pri, dimmed in block_buckets
        )
        if has_dimmed_jumps and jump_painter is not None:

            def draw_dimmed_jumps(p: QPainter) -> None:
                for _block, _pri, dimmed in block_buckets:
                    _draw_dashed_jumps(p, dimmed.intra_trim_jumps, scale, trimless=False)
                    _draw_dashed_jumps(p, dimmed.intra_jumps, scale, trimless=True)

            self._paint_dimmed_pass(
                jump_painter,
                DIMMED_PARTITION_OPACITY,
                img_w,
                img_h,
                dpr,
                scale,
                bounds_mm,
                draw_dimmed_jumps,
            )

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
                d.segments
                or d.dot_points
                or d.start_points
                or d.trim_points
                or d.intra_jumps
                or d.intra_trim_jumps
                for _b, _p, d in sliced_buckets
            )
            if has_dimmed:
                raw_bounds = _compute_layer_world_bounds(
                    layer, [blk for _, blk in indexed_blocks], False
                )
                bounds_mm: QRectF | None = None
                img_w = 0
                img_h = 0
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

                def draw_partial_dimmed(p: QPainter) -> None:
                    for block, _pri, dimmed in sliced_buckets:
                        _draw_primitive_bucket(
                            p, dimmed, QColor(block.color_hex), bg_color, view_mode, scale
                        )
                        if show_jumps:
                            _draw_dashed_jumps(p, dimmed.intra_trim_jumps, scale, trimless=False)
                            _draw_dashed_jumps(p, dimmed.intra_jumps, scale, trimless=True)

                self._paint_dimmed_pass(
                    target_painter,
                    base_opacity * DIMMED_PARTITION_OPACITY,
                    img_w,
                    img_h,
                    dpr,
                    scale,
                    bounds_mm,
                    draw_partial_dimmed,
                )

        for block, primary, _dimmed in sliced_buckets:
            _draw_primitive_bucket(
                target_painter, primary, QColor(block.color_hex), bg_color, view_mode, scale
            )
            if show_jumps:
                _draw_dashed_jumps(target_painter, primary.intra_trim_jumps, scale, trimless=False)
                _draw_dashed_jumps(target_painter, primary.intra_jumps, scale, trimless=True)

    def _invalidate_playback_caches(self) -> None:
        self._partial_playback_buffers.clear()
        self._playback_steps_cache.clear()
        self._playback_steps_plan_id = None

    def _get_block_playback_steps(
        self,
        plan: StitchPlan | None,
        block_idx: int,
        block: ColorBlock,
        selected_partition_uuid: str | None,
    ) -> tuple[StitchPlaybackStep, ...]:
        plan_id = id(plan) if plan is not None else 0
        if plan_id != self._playback_steps_plan_id:
            self._playback_steps_cache.clear()
            self._playback_steps_plan_id = plan_id
        cache_key = (block_idx, selected_partition_uuid)
        steps = self._playback_steps_cache.get(cache_key)
        if steps is None:
            steps = _build_block_playback_steps(block, selected_partition_uuid)
            self._playback_steps_cache[cache_key] = steps
        return steps

    def _collect_slice_buckets(
        self,
        plan: StitchPlan | None,
        indexed_blocks: list[tuple[int, ColorBlock]],
        start_stitch: int,
        end_stitch: int,
        selected_partition_uuid: str | None,
    ) -> tuple[
        list[tuple[ColorBlock, _PrimitiveBucket, _PrimitiveBucket]],
        set[int],
        tuple[float, float] | None,
        QColor | None,
    ]:
        """Collects buckets across global stitch span ``[start_stitch, end_stitch)`` in O(delta)."""
        if end_stitch <= start_stitch:
            return [], set(), None, None

        cursor = 0
        drawn_indices: set[int] = set()
        reticle_pt: tuple[float, float] | None = None
        reticle_color: QColor | None = None
        sliced_buckets: list[tuple[ColorBlock, _PrimitiveBucket, _PrimitiveBucket]] = []

        for block_idx, block in indexed_blocks:
            blk_count = block.needle_stitch_count
            if blk_count <= 0:
                continue
            blk_end = cursor + blk_count
            if blk_end <= start_stitch:
                cursor = blk_end
                continue
            if cursor >= end_stitch:
                break

            local_start = max(0, start_stitch - cursor)
            local_end = min(blk_count, end_stitch - cursor)
            steps = self._get_block_playback_steps(plan, block_idx, block, selected_partition_uuid)
            primary, dimmed, last_pt = _extract_steps_slice_buckets(steps, local_start, local_end)
            if local_end > local_start:
                drawn_indices.add(block_idx)
                sliced_buckets.append((block, primary, dimmed))
                if last_pt is not None:
                    reticle_pt = last_pt
                    reticle_color = QColor(block.color_hex)
            cursor = blk_end

        return sliced_buckets, drawn_indices, reticle_pt, reticle_color

    def _paint_bucket_deltas_to_buffer(
        self,
        buf: _PartialLayerPlaybackBuffer,
        sliced_buckets: list[tuple[ColorBlock, _PrimitiveBucket, _PrimitiveBucket]],
        view_mode: ViewMode,
        bg_color: QColor,
        scale: float,
    ) -> None:
        """Appends sliced primary/dimmed stitch and jump primitives onto ``buf``."""
        if not sliced_buckets:
            return

        has_primary_stitches = any(
            pri.segments or pri.dot_points or pri.start_points or pri.trim_points
            for _b, pri, _d in sliced_buckets
        )
        if has_primary_stitches:
            p = _open_tile_world_painter(buf.primary_image, scale, buf.bounds_mm)
            for block, pri, _dim in sliced_buckets:
                if pri.segments or pri.dot_points or pri.start_points or pri.trim_points:
                    _draw_primitive_bucket(
                        p, pri, QColor(block.color_hex), bg_color, view_mode, scale
                    )
            p.end()

        has_dimmed_stitches = any(
            dim.segments or dim.dot_points or dim.start_points or dim.trim_points
            for _b, _p, dim in sliced_buckets
        )
        if has_dimmed_stitches:
            if buf.dimmed_image is None:
                buf.dimmed_image = _acquire_transparent_tile_image(
                    None, buf.img_w, buf.img_h, buf.dpr
                )
            if buf.dimmed_image is not None:
                p = _open_tile_world_painter(buf.dimmed_image, scale, buf.bounds_mm)
                for block, _pri, dim in sliced_buckets:
                    if dim.segments or dim.dot_points or dim.start_points or dim.trim_points:
                        _draw_primitive_bucket(
                            p, dim, QColor(block.color_hex), bg_color, view_mode, scale
                        )
                p.end()

        has_pri_jumps = any(
            pri.intra_jumps or pri.intra_trim_jumps for _b, pri, _d in sliced_buckets
        )
        if has_pri_jumps:
            if buf.primary_jump_image is None:
                buf.primary_jump_image = _acquire_transparent_tile_image(
                    None, buf.img_w, buf.img_h, buf.dpr
                )
            if buf.primary_jump_image is not None:
                p = _open_tile_world_painter(buf.primary_jump_image, scale, buf.bounds_mm)
                for _block, pri, _dim in sliced_buckets:
                    _draw_dashed_jumps(p, pri.intra_trim_jumps, scale, trimless=False)
                    _draw_dashed_jumps(p, pri.intra_jumps, scale, trimless=True)
                p.end()

        has_dim_jumps = any(
            dim.intra_jumps or dim.intra_trim_jumps for _b, _p, dim in sliced_buckets
        )
        if has_dim_jumps:
            if buf.dimmed_jump_image is None:
                buf.dimmed_jump_image = _acquire_transparent_tile_image(
                    None, buf.img_w, buf.img_h, buf.dpr
                )
            if buf.dimmed_jump_image is not None:
                p = _open_tile_world_painter(buf.dimmed_jump_image, scale, buf.bounds_mm)
                for _block, _pri, dim in sliced_buckets:
                    _draw_dashed_jumps(p, dim.intra_trim_jumps, scale, trimless=False)
                    _draw_dashed_jumps(p, dim.intra_jumps, scale, trimless=True)
                p.end()

    def _blit_playback_buffer(
        self,
        painter: QPainter,
        layer: Layer,
        buf: _PartialLayerPlaybackBuffer,
        layer_delta: QTransform | None,
        show_jumps: bool,
        show_underlay: bool,
        scale: float,
    ) -> None:
        """Composites cached partial playback buffers with exact opacity and underlay parity."""
        if layer.opacity < 1.0 - 1e-6:
            composite = _acquire_transparent_tile_image(
                buf.composite_image, buf.img_w, buf.img_h, buf.dpr
            )
            if composite is not None:
                buf.composite_image = composite
                cp = _open_tile_world_painter(composite, scale, buf.bounds_mm)
                if show_underlay:
                    _paint_layer_pixel_underlay(cp, layer)
                if buf.dimmed_image is not None:
                    cp.setOpacity(DIMMED_PARTITION_OPACITY)
                    cp.drawImage(buf.bounds_mm, buf.dimmed_image)
                    cp.setOpacity(1.0)
                cp.drawImage(buf.bounds_mm, buf.primary_image)
                if show_jumps:
                    if buf.dimmed_jump_image is not None:
                        cp.setOpacity(DIMMED_PARTITION_OPACITY)
                        cp.drawImage(buf.bounds_mm, buf.dimmed_jump_image)
                        cp.setOpacity(1.0)
                    if buf.primary_jump_image is not None:
                        cp.drawImage(buf.bounds_mm, buf.primary_jump_image)
                cp.end()
                painter.save()
                painter.setOpacity(layer.opacity)
                if layer_delta is not None:
                    painter.setTransform(layer_delta, True)
                painter.drawImage(buf.bounds_mm, composite)
                painter.restore()
                return

        painter.save()
        painter.setOpacity(layer.opacity)
        if layer_delta is not None:
            painter.setTransform(layer_delta, True)
        if show_underlay:
            _paint_layer_pixel_underlay(painter, layer)
        if buf.dimmed_image is not None:
            painter.save()
            painter.setOpacity(layer.opacity * DIMMED_PARTITION_OPACITY)
            painter.drawImage(buf.bounds_mm, buf.dimmed_image)
            painter.restore()
        painter.drawImage(buf.bounds_mm, buf.primary_image)
        if show_jumps:
            if buf.dimmed_jump_image is not None:
                painter.save()
                painter.setOpacity(layer.opacity * DIMMED_PARTITION_OPACITY)
                painter.drawImage(buf.bounds_mm, buf.dimmed_jump_image)
                painter.restore()
            if buf.primary_jump_image is not None:
                painter.drawImage(buf.bounds_mm, buf.primary_jump_image)
        painter.restore()

    def _paint_partial_layer_blocks(
        self,
        painter: QPainter,
        layer: Layer,
        plan: StitchPlan | None,
        indexed_blocks: list[tuple[int, ColorBlock]],
        max_stitches: int,
        view_mode: ViewMode,
        bg_color: QColor,
        scale: float,
        selected_partition_uuid: str | None,
        layer_delta: QTransform | None,
        show_jumps: bool,
    ) -> tuple[tuple[float, float] | None, QColor | None, set[int]]:
        """Renders a partially stitched layer up to `max_stitches` using an incremental buffer.

        Returns:
            Tuple ``(reticle_pt, reticle_color, drawn_indices)`` where the
            first two items are None if no stitches are drawn.
        """
        show_underlay = bool(self._show_pixel_underlay_in_stitch_view)
        raw_bounds = _compute_layer_world_bounds(
            layer, [blk for _, blk in indexed_blocks], show_underlay
        )
        dpr = _painter_device_pixel_ratio(painter)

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
            if max(img_w, img_h) <= MAX_TIER2_TILE_DIM:
                block_hash = self._stitch_cache.get_layer_block_hash(layer, plan, False)
                buf_key = (
                    id(plan) if plan is not None else 0,
                    layer.uuid,
                    int(view_mode),
                    bg_color.name(),
                    round(scale, 6),
                    round(dpr, 4),
                    selected_partition_uuid,
                    block_hash,
                    img_w,
                    img_h,
                    (bounds_mm.x(), bounds_mm.y(), bounds_mm.width(), bounds_mm.height()),
                )
                existing = self._partial_playback_buffers.get(layer.uuid)
                if (
                    existing is not None
                    and existing.key == buf_key
                    and max_stitches >= existing.rendered_count
                ):
                    buf = existing
                    start_stitch = existing.rendered_count
                else:
                    old_pri = existing.primary_image if existing is not None else None
                    pri_img = _acquire_transparent_tile_image(old_pri, img_w, img_h, dpr)
                    if pri_img is not None:
                        old_dim = existing.dimmed_image if existing is not None else None
                        old_pj = existing.primary_jump_image if existing is not None else None
                        old_dj = existing.dimmed_jump_image if existing is not None else None
                        old_comp = existing.composite_image if existing is not None else None
                        buf = _PartialLayerPlaybackBuffer(
                            key=buf_key,
                            img_w=img_w,
                            img_h=img_h,
                            dpr=dpr,
                            bounds_mm=bounds_mm,
                            primary_image=pri_img,
                            dimmed_image=(
                                _acquire_transparent_tile_image(old_dim, img_w, img_h, dpr)
                                if old_dim is not None
                                else None
                            ),
                            primary_jump_image=(
                                _acquire_transparent_tile_image(old_pj, img_w, img_h, dpr)
                                if old_pj is not None
                                else None
                            ),
                            dimmed_jump_image=(
                                _acquire_transparent_tile_image(old_dj, img_w, img_h, dpr)
                                if old_dj is not None
                                else None
                            ),
                            composite_image=old_comp,
                        )
                        self._partial_playback_buffers[layer.uuid] = buf
                        start_stitch = 0
                    else:
                        buf = None  # type: ignore[assignment]
                        start_stitch = 0

                if buf is not None:
                    if max_stitches > start_stitch:
                        delta_buckets, delta_indices, delta_pt, delta_color = (
                            self._collect_slice_buckets(
                                plan,
                                indexed_blocks,
                                start_stitch,
                                max_stitches,
                                selected_partition_uuid,
                            )
                        )
                        self._paint_bucket_deltas_to_buffer(
                            buf, delta_buckets, view_mode, bg_color, scale
                        )
                        buf.rendered_count = max_stitches
                        buf.drawn_indices.update(delta_indices)
                        if delta_pt is not None and delta_color is not None:
                            buf.reticle_pt = delta_pt
                            buf.reticle_color = delta_color

                    self._blit_playback_buffer(
                        painter,
                        layer,
                        buf,
                        layer_delta,
                        show_jumps,
                        show_underlay,
                        scale,
                    )
                    return buf.reticle_pt, buf.reticle_color, set(buf.drawn_indices)

        # Direct fallback when tile exceeds MAX_TIER2_TILE_DIM or layer bounds are empty.
        sliced_buckets, drawn_indices, reticle_pt, reticle_color = self._collect_slice_buckets(
            plan, indexed_blocks, 0, max_stitches, selected_partition_uuid
        )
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

    def _paint_underlay_with_transform(
        self,
        painter: QPainter,
        layer: Layer,
        delta_for_layer: QTransform | None,
    ) -> None:
        painter.save()
        painter.setOpacity(layer.opacity)
        if delta_for_layer is not None:
            painter.setTransform(delta_for_layer, True)
        _paint_layer_pixel_underlay(painter, layer)
        painter.restore()

    def _paint_full_layer_stitches(
        self,
        painter: QPainter,
        layer: Layer,
        plan: StitchPlan | None,
        indexed_blocks: list[tuple[int, ColorBlock]],
        layer_blocks: list[ColorBlock],
        layer_total: int,
        view_mode: ViewMode,
        bg_color: QColor,
        scale: float,
        dpr: float,
        effective_partition_uuid: str | None,
        delta_for_layer: QTransform | None,
        show_jumps: bool,
        remaining: int | None,
        allow_async: bool = True,
    ) -> None:
        if plan is not None:
            entry: Tier2Entry | None = None
            using_nearest_preview = False
            if allow_async and self._is_interactive_zooming:
                zoom = float(self._state.zoom_factor)
                show_underlay = bool(self._show_pixel_underlay_in_stitch_view)
                block_hash = self._stitch_cache.get_layer_block_hash(layer, plan, show_underlay)
                exact_key = Tier2CacheKey(
                    layer.uuid,
                    int(view_mode),
                    bg_color.name(),
                    round(zoom, 6),
                    round(scale, 6),
                    round(dpr, 4),
                    show_underlay,
                    effective_partition_uuid,
                    block_hash,
                )
                entry = self._stitch_cache.get_tier2(exact_key)
                if entry is None:
                    entry = self._stitch_cache.find_nearest_tier2(
                        layer_uuid=layer.uuid,
                        view_mode=int(view_mode),
                        bg_color=bg_color.name(),
                        dpr=dpr,
                        show_underlay=show_underlay,
                        selected_partition_uuid=effective_partition_uuid,
                        block_hash=block_hash,
                        target_zoom=zoom,
                    )
                    using_nearest_preview = entry is not None

            if entry is None:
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
                if using_nearest_preview:
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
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
                return
            if layer_total > 0:
                self._paint_partial_layer_blocks(
                    painter=painter,
                    layer=layer,
                    plan=plan,
                    indexed_blocks=indexed_blocks,
                    max_stitches=layer_total,
                    view_mode=view_mode,
                    bg_color=bg_color,
                    scale=scale,
                    selected_partition_uuid=effective_partition_uuid,
                    layer_delta=delta_for_layer,
                    show_jumps=show_jumps,
                )
                return
            if self._show_pixel_underlay_in_stitch_view:
                self._paint_underlay_with_transform(painter, layer, delta_for_layer)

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
        """Paints stitch-simulation layers via the two-tier cache and delta transforms."""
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
            if (
                show_selected_partition
                and selected_layer is not None
                and layer.uuid == selected_layer.uuid
            ):
                effective_partition_uuid = layer.selected_partition_uuid
            else:
                effective_partition_uuid = None
            indexed_blocks = blocks_by_layer.get(layer.uuid, [])
            layer_blocks = [blk for _, blk in indexed_blocks]
            layer_total = sum(blk.needle_stitch_count for blk in layer_blocks)

            if remaining is not None and remaining <= 0:
                if self._show_pixel_underlay_in_stitch_view:
                    self._paint_underlay_with_transform(painter, layer, delta_for_layer)
                continue

            if remaining is None or remaining >= layer_total:
                self._paint_full_layer_stitches(
                    painter=painter,
                    layer=layer,
                    plan=plan,
                    indexed_blocks=indexed_blocks,
                    layer_blocks=layer_blocks,
                    layer_total=layer_total,
                    view_mode=view_mode,
                    bg_color=bg_color,
                    scale=scale,
                    dpr=dpr,
                    effective_partition_uuid=effective_partition_uuid,
                    delta_for_layer=delta_for_layer,
                    show_jumps=show_jumps,
                    remaining=remaining,
                    allow_async=allow_async,
                )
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

            cut_pt, cut_color, partial_indices = self._paint_partial_layer_blocks(
                painter=painter,
                layer=layer,
                plan=plan,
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
        trim_jump_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
        trimless_jump_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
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
                is_trimless = (
                    prev_blk.color_hex.lower() == curr_blk.color_hex.lower()
                    and not first_run.trim_before
                    and first_run.stitches[0].command == StitchCommand.JUMP
                    and live_dist <= min(prev_blk.jump_threshold_mm, curr_blk.jump_threshold_mm)
                )
                seg = ((p1.x(), p1.y()), (p2.x(), p2.y()))
                if is_trimless:
                    trimless_jump_segments.append(seg)
                else:
                    trim_jump_segments.append(seg)

        if trim_jump_segments or trimless_jump_segments:
            painter.save()
            if trim_jump_segments:
                _draw_dashed_jumps(painter, trim_jump_segments, scale, trimless=False)
            if trimless_jump_segments:
                _draw_dashed_jumps(painter, trimless_jump_segments, scale, trimless=True)
            painter.restore()

    #
    # Slots
    #
    @Slot(str)
    def _on_partition_background_color_changed(self, color: str) -> None:
        if self._state is not None:
            return
        self._cached_partition_background_color = QColor(color)
        self.update()

    @Slot(str)
    def _on_canvas_color_background_changed(self, color: str) -> None:
        if self._state is not None:
            return
        self._cached_canvas_background_color = QColor(color)
        self.update()

    @Slot(bool)
    def _on_grid_visible_changed(self, visible: bool) -> None:
        self._cached_grid_visible = visible
        self.update()

    @Slot(float)
    def _on_grid_size_changed(self, size: float) -> None:
        self._cached_grid_size = size
        self.update()

    @Slot(str)
    def _on_hoop_color_changed(self, color: str) -> None:
        if self._state is not None:
            return
        self._cached_hoop_color = QColor(color)
        self.update()

    @Slot(str)
    def _on_handle_color_changed(self, color: str) -> None:
        self._cached_handle_color = QColor(color)
        self.update()

    @Slot(bool)
    def _on_hoop_visible_changed(self, visible: bool) -> None:
        if self._state is not None:
            return
        self._cached_hoop_visible = visible
        self.update()

    @Slot(tuple)
    def _on_hoop_size_changed(self, size: tuple[float, float]) -> None:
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
            # Old state C++ signals may already be disconnected or destroyed on rebind.
            with contextlib.suppress(RuntimeError, TypeError):
                sig.disconnect(slot)

    @Slot(object, object)
    def _on_state_property_changed(self, flags: StatePropertyFlags, _props: object) -> None:
        self.on_preferences_updated()
        if flags & (StatePropertyFlags.HOOP_SIZE | StatePropertyFlags.ZOOM_FACTOR):
            self.recalculate_fixed_size()
        self.update()

    @Slot()
    def _on_state_layers_mutated(self, *_args: object) -> None:
        self._invalidate_playback_caches()
        if self._view_mode != ViewMode.PIXEL:
            self.update()

    @Slot(object)
    def _on_stitch_plan_updated(self, _plan: StitchPlan) -> None:
        self._invalidate_playback_caches()
        if self._view_mode != ViewMode.PIXEL:
            self.update()

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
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
    def keyPressEvent(self, event: QKeyEvent) -> None:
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
        elif key == Qt.Key.Key_QuoteLeft:
            if not event.isAutoRepeat() and self._view_mode != ViewMode.PIXEL:
                self._quick_peek_pixel_active = True
                self._clear_hovered_stitch()
                self.update()
            event.accept()
        elif key == Qt.Key.Key_Escape:
            if self.cancel_active_interaction():
                event.accept()
            else:
                super().keyPressEvent(event)
        elif (
            key in _NUDGE_KEY_DELTAS
            and not (
                event.modifiers()
                & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
            )
            and self._state.selected_layer is not None
        ):
            step = (
                NUDGE_SHIFT_STEP_MM
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                else NUDGE_STEP_MM
            )
            sign_x, sign_y = _NUDGE_KEY_DELTAS[key]
            self._state.nudge_layer_position(
                self._state.selected_layer, sign_x * step, sign_y * step
            )
            event.accept()
        elif (
            key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)
            and self._mode_status == Canvas.ModeStatus.IDLE
            and not (
                event.modifiers()
                & (
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.AltModifier
                    | Qt.KeyboardModifier.ShiftModifier
                )
            )
            and self._state.selected_layer is not None
        ):
            self._state.delete_layer(self._state.selected_layer)
            event.accept()
        else:
            super().keyPressEvent(event)

    @override
    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if not self._state:
            event.ignore()
            return

        if event.key() == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self._space_held = False
                self.unsetCursor()
            event.accept()
        elif event.key() == Qt.Key.Key_QuoteLeft:
            if not event.isAutoRepeat() and self._quick_peek_pixel_active:
                self._quick_peek_pixel_active = False
                self.update()
            event.accept()
        else:
            super().keyReleaseEvent(event)

    @property
    def active_transform_hud_text(self) -> str | None:
        """Live numeric HUD text during move, scale, or rotate, or None when idle."""
        if self._state is None:
            return None
        selected_layer = self._state.selected_layer
        sel_offset, sel_pixel_size, sel_rotation = self._compute_selected_layer_preview(
            selected_layer
        )
        return _format_transform_hud_text(
            self._mode_status, selected_layer, sel_offset, sel_pixel_size, sel_rotation
        )

    @override
    def focusOutEvent(self, event: QFocusEvent) -> None:
        self._space_held = False
        self._pan_last_pos = None
        self._hud_cursor_px = None
        if not self.cancel_active_interaction():
            self.unsetCursor()
        if self._quick_peek_pixel_active:
            self._quick_peek_pixel_active = False
            self.update()
        super().focusOutEvent(event)

    def cancel_active_interaction(self) -> bool:
        """Aborts an in-progress move, scale, or rotation drag without committing.

        Returns:
            ``True`` if an active drag/scale/rotate preview was canceled, ``False``
            if the canvas was already idle.
        """
        if self._mode_status == Canvas.ModeStatus.IDLE:
            return False
        self._mode_status = Canvas.ModeStatus.IDLE
        self._active_handle = Canvas.HandleType.NONE
        self._mouse_start_coords = QPointF(0.0, 0.0)
        self._mouse_start_world = QPointF(0.0, 0.0)
        self._mouse_delta = QPointF(0.0, 0.0)
        self._scale_preview = QSizeF(1.0, 1.0)
        self._position_preview_delta = QPointF(0.0, 0.0)
        self._rotation_preview = 0.0
        self._scale_unlocked_aspect = False
        self._hud_cursor_px = None
        self._snap_guide_x = None
        self._snap_guide_y = None
        if not self._space_held:
            self.unsetCursor()
        self.update()
        return True

    def _handle_at_canvas_pos(
        self,
        pos_canvas: QPointF,
        scale: float,
        handles: Mapping[HandleType, QPointF] | None = None,
    ) -> HandleType:
        """Returns the visible selected-layer handle at ``pos_canvas``, or ``NONE``."""
        if self._state is None:
            return Canvas.HandleType.NONE
        selected_layer = self._state.selected_layer
        if selected_layer is None or not selected_layer.visible:
            return Canvas.HandleType.NONE
        resolved_handles = (
            handles if handles is not None else self._get_layer_handles(selected_layer)
        )
        for handle_type, handle_pos in resolved_handles.items():
            if (handle_pos - pos_canvas).manhattanLength() * scale < HANDLE_HIT_RADIUS_PX:
                return handle_type
        return Canvas.HandleType.NONE

    def _cursor_for_handle(self, handle: HandleType, rotation_deg: float) -> Qt.CursorShape:
        """Returns the cursor shape matching ``handle`` rotated by ``rotation_deg``."""
        if handle == Canvas.HandleType.ROTATION:
            return Qt.CursorShape.PointingHandCursor
        base_angle = (
            45.0
            if handle in (Canvas.HandleType.TOP_LEFT, Canvas.HandleType.BOTTOM_RIGHT)
            else 135.0
        )
        angle = (base_angle + rotation_deg) % 180.0
        if angle < 22.5 or angle >= 157.5:
            return Qt.CursorShape.SizeHorCursor
        if angle < 67.5:
            return Qt.CursorShape.SizeFDiagCursor
        if angle < 112.5:
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.SizeBDiagCursor

    def _update_hover_cursor(self, pos: QPointF) -> None:
        """Updates the canvas cursor to match hovered handles or movable layers."""
        if (
            self._space_held
            or self._pan_last_pos is not None
            or self._mode_status != Canvas.ModeStatus.IDLE
        ):
            return
        if self._state is None or self._mode != Canvas.Mode.MOVE:
            self.unsetCursor()
            return
        scale = self._effective_scale()
        handle = self._handle_at_canvas_pos(self.screen_to_world(pos), scale)
        if handle != Canvas.HandleType.NONE and self._state.selected_layer is not None:
            self.setCursor(self._cursor_for_handle(handle, self._state.selected_layer.rotation))
            return
        if self._get_layer_at_position(pos) is not None:
            self.setCursor(Qt.CursorShape.SizeAllCursor)
            return
        self.unsetCursor()

    @override
    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._state is None:
            event.ignore()
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            event.ignore()
            return

        pixel_delta = event.pixelDelta()
        angle_delta = event.angleDelta()
        if not pixel_delta.isNull():
            self.pan_by_pixels(float(pixel_delta.x()), float(pixel_delta.y()))
            self._emit_cursor_position(event.position())
            event.accept()
            return

        if not angle_delta.isNull():
            dx = float(angle_delta.x()) / 120.0 * WHEEL_PAN_PX_PER_STEP
            dy = float(angle_delta.y()) / 120.0 * WHEEL_PAN_PX_PER_STEP
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier and dx == 0.0 and dy != 0.0:
                dx, dy = dy, 0.0
            self.pan_by_pixels(dx, dy)
            self._emit_cursor_position(event.position())
            event.accept()
            return

        if event.phase() != Qt.ScrollPhase.NoScrollPhase:
            event.accept()
            return

        super().wheelEvent(event)

    def _get_layer_handles(self, layer: Layer) -> dict[HandleType, QPointF]:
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

        rotation_extension_canvas = 20 / scale
        local_rot_point = QPointF(rect.center().x(), rect.top() - rotation_extension_canvas)
        handles[Canvas.HandleType.ROTATION] = transform.map(local_rot_point)
        return handles

    def _draw_layer_handles(
        self, painter: QPainter, position: QPointF, pixel_size: QSizeF, rotation: float
    ) -> None:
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
        painter.setPen(QPen(self._cached_handle_color, 1 / scale, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(pts)

        top_center = (pts[0] + pts[1]) / 2
        rotation_extension_canvas = 20 / scale
        local_rot_point = QPointF(rect.center().x(), rect.top() - rotation_extension_canvas)
        rot_point = transform.map(local_rot_point)
        painter.drawLine(top_center, rot_point)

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
        painter.drawEllipse(rot_point, handle_size_canvas / 2, handle_size_canvas / 2)
        painter.restore()

    def _get_layer_at_position(self, pos: QPointF) -> Layer | None:
        if not self._state or not self._state.layers:
            return None

        point = self.screen_to_world(pos)

        for layer in reversed(self._state.layers):
            if not layer.visible or layer.opacity == 0:
                continue
            if layer.is_point_inside(point):
                return layer
        return None

    def _snap_point_to_targets(
        self,
        pt: QPointF,
        tracker: _SnapTracker,
        snap_grid: bool,
        snap_hoop: bool,
        snap_layers: bool,
        exclude_layer: Layer | None,
    ) -> None:
        if snap_grid:
            grid_size = get_global_preferences().get_grid_size_mm()
            near_x = round(pt.x() / grid_size) * grid_size
            tracker.update_x(near_x - pt.x(), near_x)
            near_y = round(pt.y() / grid_size) * grid_size
            tracker.update_y(near_y - pt.y(), near_y)

        if snap_hoop:
            hoop_w = self._cached_hoop_size[0] * INCHES_TO_MM
            hoop_h = self._cached_hoop_size[1] * INCHES_TO_MM
            tracker.update_x(0.0 - pt.x(), 0.0)
            tracker.update_x(hoop_w - pt.x(), hoop_w)
            tracker.update_y(0.0 - pt.y(), 0.0)
            tracker.update_y(hoop_h - pt.y(), hoop_h)

        if snap_layers and self._state:
            for other in self._state.layers:
                if not other.visible or (
                    exclude_layer is not None and other.uuid == exclude_layer.uuid
                ):
                    continue
                other_handles = self._get_layer_handles(other)
                for handle_type in (
                    Canvas.HandleType.TOP_LEFT,
                    Canvas.HandleType.TOP_RIGHT,
                    Canvas.HandleType.BOTTOM_RIGHT,
                    Canvas.HandleType.BOTTOM_LEFT,
                ):
                    opt = other_handles[handle_type]
                    tracker.update_x(opt.x() - pt.x(), opt.x())
                    tracker.update_y(opt.y() - pt.y(), opt.y())

    def _snap_point(self, pt: QPointF, exclude_layer: Layer | None = None) -> QPointF:
        """Snaps a single point to the grid, hoop boundaries, or other layers."""
        scale = (
            self._state.zoom_factor * DEFAULT_SCALE_FACTOR if self._state else DEFAULT_SCALE_FACTOR
        )
        tracker = _SnapTracker(threshold_mm=8 / scale)
        prefs = get_global_preferences()
        self._snap_point_to_targets(
            pt=pt,
            tracker=tracker,
            snap_grid=prefs.get_snap_to_grid(),
            snap_hoop=prefs.get_snap_to_hoop(),
            snap_layers=prefs.get_snap_to_layers(),
            exclude_layer=exclude_layer,
        )

        snapped = QPointF(pt)
        if tracker.best_dx is not None:
            snapped.setX(pt.x() + tracker.best_dx)
            self._snap_guide_x = tracker.guide_x
        if tracker.best_dy is not None:
            snapped.setY(pt.y() + tracker.best_dy)
            self._snap_guide_y = tracker.guide_y
        return snapped

    def _snap_position_to_other_layers(
        self,
        layer: Layer,
        candidate_pts: list[QPointF],
        tracker: _SnapTracker,
    ) -> None:
        if not self._state:
            return
        for other in self._state.layers:
            if other.uuid == layer.uuid or not other.visible:
                continue
            other_handles = self._get_layer_handles(other)
            other_corners = (
                other_handles[Canvas.HandleType.TOP_LEFT],
                other_handles[Canvas.HandleType.TOP_RIGHT],
                other_handles[Canvas.HandleType.BOTTOM_RIGHT],
                other_handles[Canvas.HandleType.BOTTOM_LEFT],
            )
            other_orig_w = other.image.width() * other.pixel_size.width()
            other_orig_h = other.image.height() * other.pixel_size.height()
            other_center = QRectF(
                other.position.x(), other.position.y(), other_orig_w, other_orig_h
            ).center()

            for pt in candidate_pts[:4]:
                for opt in other_corners:
                    tracker.update_x(opt.x() - pt.x(), opt.x())
                    tracker.update_y(opt.y() - pt.y(), opt.y())

            tracker.update_x(other_center.x() - candidate_pts[4].x(), other_center.x())
            tracker.update_y(other_center.y() - candidate_pts[4].y(), other_center.y())

    def _snap_position(self, layer: Layer, candidate_pos: QPointF) -> QPointF:
        """Snaps a layer's candidate position by evaluating corners and center."""
        if not self._state:
            return candidate_pos

        scale = self._state.zoom_factor * DEFAULT_SCALE_FACTOR
        prefs = get_global_preferences()
        snap_grid = prefs.get_snap_to_grid()
        snap_hoop = prefs.get_snap_to_hoop()
        snap_layers = prefs.get_snap_to_layers()
        if not (snap_grid or snap_hoop or snap_layers):
            return candidate_pos

        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        rect_local = QRectF(0, 0, orig_w, orig_h)
        center_local = rect_local.center()
        transform = _center_rotation_transform(center_local, layer.rotation)

        local_pts = (
            transform.map(rect_local.topLeft()),
            transform.map(rect_local.topRight()),
            transform.map(rect_local.bottomRight()),
            transform.map(rect_local.bottomLeft()),
            center_local,
        )
        candidate_pts = [candidate_pos + p for p in local_pts]

        tracker = _SnapTracker(threshold_mm=8 / scale)
        if snap_grid:
            grid_size = prefs.get_grid_size_mm()
            for pt in candidate_pts:
                near_x = round(pt.x() / grid_size) * grid_size
                tracker.update_x(near_x - pt.x(), near_x)
                near_y = round(pt.y() / grid_size) * grid_size
                tracker.update_y(near_y - pt.y(), near_y)

        if snap_hoop:
            hoop_w = self._cached_hoop_size[0] * INCHES_TO_MM
            hoop_h = self._cached_hoop_size[1] * INCHES_TO_MM
            for pt in candidate_pts[:4]:
                tracker.update_x(0.0 - pt.x(), 0.0)
                tracker.update_x(hoop_w - pt.x(), hoop_w)
                tracker.update_y(0.0 - pt.y(), 0.0)
                tracker.update_y(hoop_h - pt.y(), hoop_h)
            center_pt = candidate_pts[4]
            tracker.update_x(hoop_w / 2 - center_pt.x(), hoop_w / 2)
            tracker.update_y(hoop_h / 2 - center_pt.y(), hoop_h / 2)

        if snap_layers:
            self._snap_position_to_other_layers(layer, candidate_pts, tracker)

        snapped_pos = QPointF(candidate_pos)
        if tracker.best_dx is not None:
            snapped_pos.setX(candidate_pos.x() + tracker.best_dx)
            self._snap_guide_x = tracker.guide_x
        if tracker.best_dy is not None:
            snapped_pos.setY(candidate_pos.y() + tracker.best_dy)
            self._snap_guide_y = tracker.guide_y
        return snapped_pos

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_last_pos = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton and self._space_held:
            self._pan_last_pos = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if not self._state or not self._state.layers:
            event.ignore()
            return
        if self._mode != Canvas.Mode.MOVE or event.button() != Qt.LeftButton:
            event.ignore()
            return

        scale = self._effective_scale()
        pos_canvas = self.screen_to_world(event.position())

        selected_layer = self._state.selected_layer
        if selected_layer is not None and selected_layer.visible:
            handles = self._get_layer_handles(selected_layer)
            handle_type = self._handle_at_canvas_pos(pos_canvas, scale, handles=handles)
            if handle_type != Canvas.HandleType.NONE:
                event.accept()
                self._active_handle = handle_type
                self._mouse_start_coords = event.position()
                self._mouse_start_world = pos_canvas
                self._hud_cursor_px = event.position()
                if handle_type == Canvas.HandleType.ROTATION:
                    self._mode_status = Canvas.ModeStatus.ROTATING
                    self._start_rotation = selected_layer.rotation
                else:
                    self._mode_status = Canvas.ModeStatus.SCALING
                    self._start_pixel_size = selected_layer.pixel_size
                    self._start_position = selected_layer.position
                    self._scale_anchor_type = self._SCALE_ANCHOR_MAP[handle_type]
                    self._global_anchor = handles[self._scale_anchor_type]
                self.update()
                return

        layer = self._get_layer_at_position(event.position())
        if layer:
            event.accept()
            self._mouse_start_coords = event.position()
            self._mouse_start_world = pos_canvas
            self._hud_cursor_px = event.position()
            self._mode_status = Canvas.ModeStatus.MOVING
            if layer.uuid != self._state.selected_layer_uuid:
                self.layer_selection_changed.emit(layer.uuid)
            self.update()

    def _clear_hovered_stitch(self) -> None:
        if self._last_hovered_stitch is not None:
            self._last_hovered_stitch = None
            self.stitch_hovered.emit(None)

    def _emit_cursor_position(self, pos: QPointF) -> None:
        if not self._state:
            return
        scale = self._effective_scale()
        pos_canvas = self.screen_to_world(pos)
        col: int | None = None
        row: int | None = None
        selected_layer = self._state.selected_layer
        if selected_layer:
            orig_w = selected_layer.image.width() * selected_layer.pixel_size.width()
            orig_h = selected_layer.image.height() * selected_layer.pixel_size.height()
            rect = QRectF(selected_layer.position.x(), selected_layer.position.y(), orig_w, orig_h)
            transform = _center_rotation_transform(rect.center(), selected_layer.rotation)
            inverse_transform, invertible = transform.inverted()
            if invertible:
                local_pos = inverse_transform.map(pos_canvas)
                rel_x = local_pos.x() - selected_layer.position.x()
                rel_y = local_pos.y() - selected_layer.position.y()
                if 0 <= rel_x < orig_w and 0 <= rel_y < orig_h:
                    col = int(rel_x / selected_layer.pixel_size.width())
                    row = int(rel_y / selected_layer.pixel_size.height())

        self.cursor_position_changed.emit(pos_canvas.x(), pos_canvas.y(), col, row)

        if (
            self._view_mode != ViewMode.PIXEL
            and not self._quick_peek_pixel_active
            and self._mode_status == Canvas.ModeStatus.IDLE
        ):
            hit = inspect_stitch_at(
                self._stitch_cache.plan,
                pos_canvas.x(),
                pos_canvas.y(),
                max(0.6, 6.0 / scale),
                max_stitches=self._stitch_limit,
            )
            if hit != self._last_hovered_stitch:
                self._last_hovered_stitch = hit
                self.stitch_hovered.emit(hit)
        else:
            self._clear_hovered_stitch()

    def _handle_pan_move(self, event: QMouseEvent) -> bool:
        is_panning = (event.buttons() & Qt.MouseButton.MiddleButton) or (
            (event.buttons() & Qt.MouseButton.LeftButton) and self._space_held
        )
        if not is_panning or self._pan_last_pos is None:
            return False
        delta = event.position() - self._pan_last_pos
        self._pan_last_pos = event.position()
        self.pan_by_pixels(delta.x(), delta.y())
        event.accept()
        return True

    def _handle_drag_rotate(self, layer: Layer, event: QMouseEvent, _scale: float) -> None:
        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        center = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h).center()

        v_start = self._mouse_start_world - center
        v_curr = self.screen_to_world(event.position()) - center
        angle_start = math.degrees(math.atan2(v_start.y(), v_start.x()))
        angle_curr = math.degrees(math.atan2(v_curr.y(), v_curr.x()))
        new_rotation = self._start_rotation + (angle_curr - angle_start)

        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            new_rotation = round(new_rotation / 15) * 15

        self._rotation_preview = new_rotation - layer.rotation
        self.update()

    def _handle_drag_scale(self, layer: Layer, event: QMouseEvent, _scale: float) -> None:
        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)
        transform = _center_rotation_transform(rect.center(), layer.rotation)
        inverse_transform, invertible = transform.inverted()
        if not invertible:
            return

        self._snap_guide_x = None
        self._snap_guide_y = None
        snapped_curr = self._snap_point(self.screen_to_world(event.position()), exclude_layer=layer)
        local_mouse = inverse_transform.map(snapped_curr)
        local_anchor = inverse_transform.map(self._global_anchor)

        new_w = max(1.0, abs(local_mouse.x() - local_anchor.x()))
        new_h = max(1.0, abs(local_mouse.y() - local_anchor.y()))
        is_freeform = layer.pixel_aspect_ratio_mode == "Freeform"
        shift_held = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        lock_aspect = (not is_freeform) if not shift_held else is_freeform
        self._scale_unlocked_aspect = not lock_aspect
        if lock_aspect and orig_h > 0 and orig_w > 0:
            orig_ratio = orig_w / orig_h
            if new_w / new_h > orig_ratio:
                new_w = new_h * orig_ratio
            else:
                new_h = new_w / orig_ratio

        self._scale_preview = QSizeF(new_w / orig_w, new_h / orig_h)
        new_center_local = QPointF(new_w / 2, new_h / 2)

        anchor_offsets = {
            Canvas.HandleType.BOTTOM_RIGHT: QPointF(new_w, new_h),
            Canvas.HandleType.BOTTOM_LEFT: QPointF(0, new_h),
            Canvas.HandleType.TOP_RIGHT: QPointF(new_w, 0),
            Canvas.HandleType.TOP_LEFT: QPointF(0, 0),
        }
        local_anchor_relative = anchor_offsets.get(self._scale_anchor_type, QPointF(0, 0))
        v_anchor_local_new = local_anchor_relative - new_center_local
        v_anchor_global_new = QTransform().rotate(layer.rotation).map(v_anchor_local_new)

        new_position = self._global_anchor - v_anchor_global_new - new_center_local
        self._position_preview_delta = new_position - layer.position
        self.update()

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._emit_cursor_position(event.position())
        if self._handle_pan_move(event):
            return

        if not self._state or not self._state.layers or self._mode != Canvas.Mode.MOVE:
            event.ignore()
            return

        scale = self._effective_scale()
        layer = self._state.selected_layer
        if self._mode_status == Canvas.ModeStatus.MOVING:
            event.accept()
            if not layer:
                return
            self._hud_cursor_px = event.position()
            delta_mm = self.screen_to_world(event.position()) - self._mouse_start_world
            candidate_pos = layer.position + delta_mm
            self._snap_guide_x = None
            self._snap_guide_y = None
            snapped_pos = self._snap_position(layer, candidate_pos)
            self._mouse_delta = snapped_pos - layer.position
            self.update()
        elif self._mode_status == Canvas.ModeStatus.ROTATING:
            event.accept()
            if layer:
                self._hud_cursor_px = event.position()
                self._handle_drag_rotate(layer, event, scale)
        elif self._mode_status == Canvas.ModeStatus.SCALING:
            event.accept()
            if layer:
                self._hud_cursor_px = event.position()
                self._handle_drag_scale(layer, event, scale)
        else:
            self._update_hover_cursor(event.position())

    @override
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton
            and self._pan_last_pos is not None
            and self._space_held
        ):
            self._pan_last_pos = None
            if self._space_held:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.unsetCursor()
            event.accept()
            return

        if (
            not self._state
            or not self._state.layers
            or self._mode != Canvas.Mode.MOVE
            or self._mode_status == Canvas.ModeStatus.IDLE
            or event.button() != Qt.LeftButton
        ):
            event.ignore()
            return
        event.accept()

        layer = self._state.selected_layer
        if not layer:
            self._mode_status = Canvas.ModeStatus.IDLE
            self._scale_unlocked_aspect = False
            self._hud_cursor_px = None
            return

        status = self._mode_status
        self._mode_status = Canvas.ModeStatus.IDLE
        if status == Canvas.ModeStatus.MOVING:
            new_pos = layer.position + self._mouse_delta
            self._mouse_delta = QPointF(0.0, 0.0)
            self.position_changed.emit(new_pos)
        elif status == Canvas.ModeStatus.ROTATING:
            new_rotation = int(layer.rotation + self._rotation_preview) % 360
            self._rotation_preview = 0.0
            props = copy.deepcopy(layer.properties)
            props.rotation = new_rotation
            self._state.set_layer_properties(layer, props)
        elif status == Canvas.ModeStatus.SCALING:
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
            if self._scale_unlocked_aspect and props.pixel_aspect_ratio_mode != "Freeform":
                expected_ratio = _PIXEL_ASPECT_RATIOS.get(props.pixel_aspect_ratio_mode, 1.0)
                if new_pixel_size[0] > 0:
                    actual_ratio = new_pixel_size[1] / new_pixel_size[0]
                    if abs(actual_ratio - expected_ratio) > 1e-3:
                        props.pixel_aspect_ratio_mode = "Freeform"
            self._state.set_layer_properties(layer, props)

        self._scale_unlocked_aspect = False
        self._hud_cursor_px = None
        self._active_handle = Canvas.HandleType.NONE
        self._mouse_start_coords = QPointF(0.0, 0.0)
        self._mouse_start_world = QPointF(0.0, 0.0)
        self._mouse_delta = QPointF(0.0, 0.0)
        self._snap_guide_x = None
        self._snap_guide_y = None
        self.update()

    @override
    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        layer = self._get_layer_at_position(event.position())
        if layer:
            self.layer_double_clicked.emit(layer.uuid)
            event.accept()
        else:
            event.ignore()

    @override
    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if not self._state:
            event.ignore()
            return
        layer = self._get_layer_at_position(QPointF(event.pos()))
        if layer is not None and layer.uuid != self._state.selected_layer_uuid:
            self.layer_selection_changed.emit(layer.uuid)
        self.canvas_context_menu_requested.emit(
            event.globalPos(), layer.uuid if layer is not None else None
        )
        event.accept()

    @override
    def leaveEvent(self, event: QEvent) -> None:
        self.cursor_position_changed.emit(None, None, None, None)
        self._clear_hovered_stitch()
        if not self._space_held and self._pan_last_pos is None:
            self.unsetCursor()
        super().leaveEvent(event)

    @override
    def sizeHint(self) -> QSize:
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

            # Compensates anchor point: rotation is around center, position is top-left.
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

    def on_preferences_updated(self) -> None:
        """Refreshes cached colors, hoop size, and visibility from state or preferences."""
        prefs = get_global_preferences()
        self._init_cached_appearance(prefs)

    def recalculate_fixed_size(self) -> None:
        """Notifies layout geometry and viewport listeners after canvas bounds or zoom change."""
        self.updateGeometry()
        self._emit_viewport_changed()
        self.update()

    def render_to_qimage(self) -> QImage | None:
        """Renders the canvas to a QImage honoring ViewMode, or None if no state is attached."""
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
        """Renders a stateless preview QImage for `view_mode`, or None if no state is attached.

        Args:
            view_mode: Target rendering mode (`PIXEL`, `REALISTIC_STITCH`, or `TECHNICAL_STITCH`).
            max_stitches: Optional stitch cutoff count for partial playback preview.
            show_hoop: Whether to include the embroidery hoop boundary overlay.

        Returns:
            Rendered `QImage`, or `None` when no project state is attached.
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
        if coerced == ViewMode.PIXEL:
            self._clear_hovered_stitch()
        self.view_mode_changed.emit(coerced)
        self.update()

    @property
    def is_quick_peeking(self) -> bool:
        """True while holding the peek key to preview Pixel View in stitch mode."""
        return self._quick_peek_pixel_active

    @property
    def follow_needle(self) -> bool:
        """Whether viewport scrollbars follow the active simulator needle."""
        return self._follow_needle

    @follow_needle.setter
    def follow_needle(self, value: bool) -> None:
        flag = bool(value)
        if flag == self._follow_needle:
            return
        self._follow_needle = flag
        if flag:
            self.follow_active_needle()

    def follow_active_needle(self) -> None:
        """Scroll viewport if needed so the active simulator needle stays visible."""
        if (
            not self._follow_needle
            or self._state is None
            or self._view_mode == ViewMode.PIXEL
            or self._stitch_limit is None
            or self._stitch_limit <= 0
        ):
            return
        plan = self._stitch_cache.plan
        if plan is None:
            return
        pt = _needle_position_at_limit(plan, self._state, self._stitch_limit)
        if pt is not None:
            self.ensure_world_point_visible(pt[0], pt[1])

    def ensure_world_point_visible(
        self, x_mm: float, y_mm: float, margin_ratio: float = 0.2
    ) -> None:
        """Gently pan viewport so ``(x_mm, y_mm)`` stays inside the deadzone."""
        if (
            self._state is None
            or self._pan_last_pos is not None
            or self._is_interactive_zooming
            or not math.isfinite(x_mm)
            or not math.isfinite(y_mm)
        ):
            return
        vw = self.width()
        vh = self.height()
        if vw <= 0 or vh <= 0:
            return

        pt_vp = self.world_to_screen(QPointF(x_mm, y_mm))
        mx = vw * margin_ratio
        my = vh * margin_ratio

        dx = 0.0
        if pt_vp.x() < mx:
            dx = pt_vp.x() - mx
        elif pt_vp.x() > vw - mx:
            dx = pt_vp.x() - (vw - mx)

        dy = 0.0
        if pt_vp.y() < my:
            dy = pt_vp.y() - my
        elif pt_vp.y() > vh - my:
            dy = pt_vp.y() - (vh - my)

        if abs(dx) >= 1.0 or abs(dy) >= 1.0:
            self.pan_by_pixels(-dx, -dy)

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
        """Optional upper limit on drawn stitches, or ``None`` to draw all stitches."""
        return self._stitch_limit

    @stitch_limit.setter
    def stitch_limit(self, value: int | None) -> None:
        coerced = None if value is None else max(0, int(value))
        if coerced == self._stitch_limit:
            return
        self._stitch_limit = coerced
        if coerced is None:
            self._invalidate_playback_caches()
        self.follow_active_needle()
        self.update()

    @property
    def stitch_cache(self) -> StitchPlanCache:
        """The two-tier StitchPlanCache backing this Canvas."""
        return self._stitch_cache

    @property
    def state(self) -> State | None:
        """The active application document state, or `None` when detached."""
        return self._state

    @state.setter
    def state(self, value: State | None) -> None:
        self._invalidate_playback_caches()
        self._disconnect_state_signals(self._state)
        self._state = value
        if value is not None:
            self._stitch_cache.bind_state(value)
        else:
            self._stitch_cache.unbind_state()
        self._connect_state_signals(value)
        self.on_preferences_updated()
        self._view_center_mm = self._hoop_center_mm()
        self.recalculate_fixed_size()
