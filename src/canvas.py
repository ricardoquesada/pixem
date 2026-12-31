# Pixem
# Copyright 2024 Ricardo Quesada
"""The main canvas viewport widget for the application."""

from __future__ import annotations

import contextlib
import logging
import math
import weakref
from collections.abc import Mapping
from enum import IntEnum, auto
from types import MappingProxyType
from typing import override

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, QSizeF, Qt, QTimer, Signal, Slot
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
    QWheelEvent,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

import image_utils
import stitch_rendering
from canvas_stitch_renderer import (
    MAX_TIER2_TILE_DIM,
    CanvasStitchRenderer,
    PartialLayerPlaybackBuffer,
    compute_layer_world_bounds,
    compute_transform_delta,
    draw_needle_reticle,
    needle_position_at_limit,
    paint_layer_pixel_underlay,
    painter_device_pixel_ratio,
    snap_bounds_to_scale,
)
from canvas_transform_controller import (
    DEFAULT_SCALE_FACTOR,
    SCALE_ANCHOR_MAP,
    CanvasTransformController,
    HandleType,
    ModeStatus,
    SnapTracker,
    center_rotation_transform,
    format_transform_hud_text,
)
from embroidery import (
    DesignIssue,
    IssueSeverity,
    StitchPlan,
    ThreadDensityGrid,
    compute_basting_box_rect_mm,
)
from issues_ui import IssueSpotlightBanner
from layer import INCHES_TO_MM, Layer
from preferences import Preferences, get_global_preferences
from shape import Path, Rect
from state import State
from state_properties import StatePropertyFlags
from stitch_cache import StitchPlanCache
from stitch_inspector import StitchInspectionResult, inspect_stitch_at
from viewport_zoom import WHEEL_PAN_PX_PER_STEP as _WHEEL_PAN_PX_PER_STEP
from viewport_zoom import ViewportZoomController, wheel_event_pan_delta

# Re-export extracted stitch shader and helper symbols for Canvas callers and tests.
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
WHEEL_PAN_PX_PER_STEP = _WHEEL_PAN_PX_PER_STEP

_PartialLayerPlaybackBuffer = PartialLayerPlaybackBuffer
_SnapTracker = SnapTracker
_center_rotation_transform = center_rotation_transform
_compute_layer_world_bounds = compute_layer_world_bounds
_compute_transform_delta = compute_transform_delta
_draw_needle_reticle = draw_needle_reticle
_format_transform_hud_text = format_transform_hud_text
_needle_position_at_limit = needle_position_at_limit
_paint_layer_pixel_underlay = paint_layer_pixel_underlay
_painter_device_pixel_ratio = painter_device_pixel_ratio
_snap_bounds_to_scale = snap_bounds_to_scale

logger = logging.getLogger(__name__)

MAX_PREVIEW_IMAGE_DIM = 4096
MIN_ZOOM_FACTOR = 0.1
MAX_ZOOM_FACTOR = 12.0
MAX_FIT_ZOOM_FACTOR = 4.0
ZOOM_STEP_FACTOR = 1.25
INTERACTIVE_ZOOM_SETTLE_MS = 120
MAX_PAN_MM = 10000.0
FIT_VIEWPORT_MARGIN_PX = 48.0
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
_UNSET = object()


def _format_dimension(value: float) -> str:
    """Formats a hoop dimension compactly without trailing decimal zeros."""
    rounded = round(value)
    if abs(value - rounded) < 1e-6:
        return str(rounded)
    return f"{value:.1f}".rstrip("0").rstrip(".")


class Canvas(QWidget):
    """Main drawing area of Pixem rendering layers, grid, hoop, and interactive transforms."""

    ViewMode = ViewMode
    HandleType = HandleType
    ModeStatus = ModeStatus

    position_changed = Signal(QPointF)
    layer_selection_changed = Signal(str)
    layer_double_clicked = Signal(str)
    cursor_position_changed = Signal(object, object, object, object)
    view_mode_changed = Signal(object)
    stitch_hovered = Signal(object)
    canvas_context_menu_requested = Signal(object, object)
    viewport_changed = Signal(float, float, float)
    locked_layer_action_blocked = Signal(object)
    spotlight_fix_requested = Signal(object)
    spotlight_changed = Signal(object, int)

    class Mode(IntEnum):
        """The operating mode of the canvas."""

        MOVE = auto()

    _SCALE_ANCHOR_MAP: Mapping[HandleType, HandleType] = SCALE_ANCHOR_MAP

    def __init__(
        self,
        state: State | None,
        stitch_cache: StitchPlanCache | None = None,
    ):
        """Initializes the canvas with an optional project ``State`` and ``StitchPlanCache``."""
        super().__init__()
        self._state = state
        self._view_mode = ViewMode.PIXEL
        self._show_jump_stitches = True
        self._show_pixel_underlay_in_stitch_view = False
        self._show_density_map = False
        self._stitch_limit: int | None = None
        self._quick_peek_pixel_active = False
        self._follow_needle = False
        self._last_hovered_stitch: StitchInspectionResult | None = None
        self._prefs_ref: weakref.ref[Preferences] | None = None
        self._density_spans_cache_key: tuple[int, float, float] | None = None
        self._density_spans_cache: list[tuple[QRectF, QColor]] = []
        self._spotlight_issue: DesignIssue | None = None
        self._spotlight_spot_index: int = 0

        self._spotlight_banner = IssueSpotlightBanner(self)
        self._spotlight_banner.prev_requested.connect(self._on_spotlight_prev)
        self._spotlight_banner.next_requested.connect(self._on_spotlight_next)
        self._spotlight_banner.fix_requested.connect(self.spotlight_fix_requested.emit)
        self._spotlight_banner.close_requested.connect(self.clear_issue_spotlight)

        self._stitch_cache: StitchPlanCache = (
            stitch_cache if stitch_cache is not None else StitchPlanCache(state, parent=self)
        )
        if stitch_cache is not None and state is not None:
            self._stitch_cache.bind_state(state)
        self._stitch_cache.plan_updated.connect(self._on_stitch_plan_updated)

        self._stitch_renderer = CanvasStitchRenderer(
            self._stitch_cache,
            max_tile_dim_getter=lambda: MAX_TIER2_TILE_DIM,
        )
        self._transform = CanvasTransformController(prefs_getter=lambda: get_global_preferences())

        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        preferences = get_global_preferences()
        self._init_cached_appearance(preferences)
        self._view_center_mm = self._hoop_center_mm()
        self._pan_last_pos: QPointF | None = None
        self._space_held = False

        self._cached_grid_visible = preferences.get_grid_visible()
        self._cached_grid_size = preferences.get_grid_size_mm()
        self._mode = Canvas.Mode.MOVE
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

    @property
    def _mode_status(self) -> ModeStatus:
        return self._transform.mode_status

    @_mode_status.setter
    def _mode_status(self, value: ModeStatus) -> None:
        self._transform.mode_status = value

    @property
    def _partial_playback_buffers(self) -> dict[str, PartialLayerPlaybackBuffer]:
        return self._stitch_renderer.partial_playback_buffers

    @property
    def _snap_guide_x(self) -> float | None:
        return self._transform.snap_guide_x

    @_snap_guide_x.setter
    def _snap_guide_x(self, value: float | None) -> None:
        self._transform.snap_guide_x = value

    @property
    def _snap_guide_y(self) -> float | None:
        return self._transform.snap_guide_y

    @_snap_guide_y.setter
    def _snap_guide_y(self, value: float | None) -> None:
        self._transform.snap_guide_y = value

    @property
    def _hud_cursor_px(self) -> QPointF | None:
        return self._transform.hud_cursor_px

    @_hud_cursor_px.setter
    def _hud_cursor_px(self, value: QPointF | None) -> None:
        self._transform.hud_cursor_px = value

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

    def _preference_signal_bindings(
        self, preferences: Preferences
    ) -> tuple[tuple[object, object], ...]:
        return (
            (
                preferences.partition_background_color_changed,
                self._on_partition_background_color_changed,
            ),
            (preferences.canvas_background_color_changed, self._on_canvas_color_background_changed),
            (preferences.canvas_hoop_color_changed, self._on_hoop_color_changed),
            (preferences.canvas_handle_color_changed, self._on_handle_color_changed),
            (preferences.hoop_visible_changed, self._on_hoop_visible_changed),
            (preferences.hoop_size_changed, self._on_hoop_size_changed),
            (preferences.grid_visible_changed, self._on_grid_visible_changed),
            (preferences.grid_size_changed, self._on_grid_size_changed),
        )

    def _connect_preference_signals(self, preferences: Preferences) -> None:
        self._prefs_ref = weakref.ref(preferences)
        for sig, slot in self._preference_signal_bindings(preferences):
            sig.connect(slot)

    def cleanup(self) -> None:
        """Disconnects state and global preference signals when closing a document tab."""
        self._zoom_settle_timer.stop()
        self._disconnect_state_signals(self._state)
        prefs = self._prefs_ref() if self._prefs_ref is not None else None
        self._prefs_ref = None
        if prefs is not None:
            for sig, slot in self._preference_signal_bindings(prefs):
                with contextlib.suppress(RuntimeError, TypeError):
                    sig.disconnect(slot)
        self._invalidate_playback_caches()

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
        self._position_spotlight_banner()
        self._emit_viewport_changed()

    @property
    def show_density_map(self) -> bool:
        """Whether the thread density heatmap overlay is active."""
        return self._show_density_map

    @show_density_map.setter
    def show_density_map(self, value: bool) -> None:
        flag = bool(value)
        if flag == self._show_density_map:
            return
        self._show_density_map = flag
        self.update()

    @property
    def spotlight_issue(self) -> DesignIssue | None:
        """Currently spotlighted pre-flight ``DesignIssue``, or None."""
        return self._spotlight_issue

    @property
    def spotlight_spot_index(self) -> int:
        """Active spot index within ``spotlight_issue.spots``."""
        return self._spotlight_spot_index

    def focus_world_point(
        self,
        x_mm: float,
        y_mm: float,
        *,
        min_zoom: float | None = None,
    ) -> None:
        """Centers the viewport on ``(x_mm, y_mm)``, optionally zooming in to ``min_zoom``."""
        if self._state is None:
            return
        self._gesture_pinch_active = False
        self._is_interactive_zooming = False
        self._zoom_settle_timer.stop()
        self._view_center_mm = QPointF(
            max(-MAX_PAN_MM, min(MAX_PAN_MM, float(x_mm))),
            max(-MAX_PAN_MM, min(MAX_PAN_MM, float(y_mm))),
        )
        if min_zoom is not None and self._state.zoom_factor < min_zoom:
            clamped = max(MIN_ZOOM_FACTOR, min(MAX_ZOOM_FACTOR, float(min_zoom)))
            self._apply_state_zoom(clamped)
        self._emit_viewport_changed()
        self.update()

    def focus_world_rect(
        self,
        bounds_mm: tuple[float, float, float, float],
        *,
        min_span_mm: float = 10.0,
        pad_factor: float = 1.8,
    ) -> None:
        """Centers and zooms the viewport to frame ``bounds_mm`` with surrounding context."""
        if self._state is None:
            return
        min_x, min_y, max_x, max_y = bounds_mm
        cx = 0.5 * (min_x + max_x)
        cy = 0.5 * (min_y + max_y)
        span_w = max(min_span_mm, (max_x - min_x) * pad_factor)
        span_h = max(min_span_mm, (max_y - min_y) * pad_factor)

        vw = max(120.0, float(self.width()) - FIT_VIEWPORT_MARGIN_PX)
        vh = max(120.0, float(self.height()) - FIT_VIEWPORT_MARGIN_PX)
        target_zoom = min(
            vw / (span_w * DEFAULT_SCALE_FACTOR),
            vh / (span_h * DEFAULT_SCALE_FACTOR),
        )
        clamped_zoom = max(MIN_ZOOM_FACTOR, min(MAX_ZOOM_FACTOR, target_zoom))

        self._gesture_pinch_active = False
        self._is_interactive_zooming = False
        self._zoom_settle_timer.stop()
        self._view_center_mm = QPointF(
            max(-MAX_PAN_MM, min(MAX_PAN_MM, cx)),
            max(-MAX_PAN_MM, min(MAX_PAN_MM, cy)),
        )
        self._apply_state_zoom(clamped_zoom)
        self._emit_viewport_changed()
        self.update()

    def set_issue_spotlight(self, issue: DesignIssue | None, spot_index: int = 0) -> None:
        """Highlights ``issue`` at ``spot_index`` on the canvas and zooms to it."""
        if issue is None or not issue.spots:
            self.clear_issue_spotlight()
            return
        clamped_idx = max(0, min(int(spot_index), len(issue.spots) - 1))
        self._spotlight_issue = issue
        self._spotlight_spot_index = clamped_idx
        spot = issue.spots[clamped_idx]
        self.focus_world_rect(spot.bounds_mm)
        self._spotlight_banner.set_spotlight(issue, clamped_idx)
        self._position_spotlight_banner()
        self.spotlight_changed.emit(issue, clamped_idx)
        self.update()

    def clear_issue_spotlight(self) -> None:
        """Dismisses any active pre-flight issue spotlight overlay."""
        if self._spotlight_issue is None and not self._spotlight_banner.isVisible():
            return
        self._spotlight_issue = None
        self._spotlight_spot_index = 0
        self._spotlight_banner.set_spotlight(None, 0)
        self.spotlight_changed.emit(None, 0)
        self.update()

    def _on_spotlight_prev(self) -> None:
        if self._spotlight_issue is None or not self._spotlight_issue.spots:
            return
        total = len(self._spotlight_issue.spots)
        self.set_issue_spotlight(self._spotlight_issue, (self._spotlight_spot_index - 1) % total)

    def _on_spotlight_next(self) -> None:
        if self._spotlight_issue is None or not self._spotlight_issue.spots:
            return
        total = len(self._spotlight_issue.spots)
        self.set_issue_spotlight(self._spotlight_issue, (self._spotlight_spot_index + 1) % total)

    def _position_spotlight_banner(self) -> None:
        if not self._spotlight_banner.isVisible():
            return
        self._spotlight_banner.adjustSize()
        banner_w = self._spotlight_banner.width()
        x = max(8, (self.width() - banner_w) // 2)
        self._spotlight_banner.move(x, 10)
        self._spotlight_banner.raise_()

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
        """Sets the canvas zoom factor, anchored at ``anchor_viewport_pos``."""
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
        """Toggles between fit-to-viewport zoom and close-up inspection zoom."""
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
        painter.setPen(QPen(QColor(200, 200, 200, 100), 0))

        hoop_w = self._cached_hoop_size[0] * INCHES_TO_MM
        hoop_h = self._cached_hoop_size[1] * INCHES_TO_MM
        grid_size = self._cached_grid_size
        if grid_size <= 0.0:
            painter.restore()
            return

        x = 0.0
        while x <= hoop_w:
            painter.drawLine(QPointF(x, 0.0), QPointF(x, hoop_h))
            x += grid_size

        y = 0.0
        while y <= hoop_h:
            painter.drawLine(QPointF(0.0, y), QPointF(hoop_w, y))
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

        if self._transform.snap_guide_x is not None:
            painter.drawLine(
                QPointF(self._transform.snap_guide_x, -margin),
                QPointF(self._transform.snap_guide_x, hoop_h + margin),
            )
        if self._transform.snap_guide_y is not None:
            painter.drawLine(
                QPointF(-margin, self._transform.snap_guide_y),
                QPointF(hoop_w + margin, self._transform.snap_guide_y),
            )
        painter.restore()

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
        if self._state is None:
            return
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
                    QRectF(0.0, 0.0, logical_size.width(), logical_size.height()), bg_color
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
        sel_offset, sel_pixel_size, sel_rotation = self._transform.compute_selected_layer_preview(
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
            self._stitch_renderer.paint_stitch_view_layers(
                painter=painter,
                state=self._state,
                view_mode=active_view_mode,
                bg_color=bg_color,
                scale=scale,
                selected_layer=selected_layer,
                sel_offset=sel_offset,
                sel_pixel_size=sel_pixel_size,
                sel_rotation=sel_rotation,
                is_transform_active=(self._mode_status != Canvas.ModeStatus.IDLE),
                show_selected_partition=show_selected_partition,
                show_jumps=bool(self._show_jump_stitches),
                show_pixel_underlay=bool(self._show_pixel_underlay_in_stitch_view),
                is_interactive_zooming=self._is_interactive_zooming,
                stitch_limit=active_stitch_limit,
                show_reticle=show_reticle,
                allow_async=(show_handles and show_reticle and view_mode_override is None),
            )
            if (
                show_handles
                and selected_layer is not None
                and selected_layer.visible
                and sel_offset is not None
                and sel_pixel_size is not None
                and sel_rotation is not None
            ):
                self._draw_layer_handles(painter, sel_offset, sel_pixel_size, sel_rotation)

        if show_hoop:
            self._draw_hoop(painter)

        if self._show_density_map:
            self._draw_density_map(painter, scale)

        if not isinstance(image, QImage) and show_handles and self._spotlight_issue is not None:
            self._draw_issue_spotlight(painter, scale)

        if self._transform.snap_guide_x is not None or self._transform.snap_guide_y is not None:
            self._draw_snap_guides(painter, scale)

        if not isinstance(image, QImage) and show_handles:
            hud_text = _format_transform_hud_text(
                self._mode_status, selected_layer, sel_offset, sel_pixel_size, sel_rotation
            )
            if hud_text is not None and self._transform.hud_cursor_px is not None:
                self._draw_transform_hud(painter, hud_text, self._transform.hud_cursor_px)

        painter.end()

    def _build_density_spans(
        self, density: ThreadDensityGrid, thick_mm: float, piled_mm: float
    ) -> list[tuple[QRectF, QColor]]:
        """Builds and caches merged horizontal heatmap spans for ``density``."""
        cache_key = (id(density), thick_mm, piled_mm)
        if self._density_spans_cache_key == cache_key:
            return self._density_spans_cache

        cell_mm = density.cell_mm
        span_range = max(1e-6, piled_mm - thick_mm)
        spans: list[tuple[QRectF, QColor]] = []

        last_gy: int | None = None
        last_gx: int | None = None
        last_rect: QRectF | None = None
        last_rgba: tuple[int, int, int, int] | None = None

        for gx, gy, val in density.cells_over(thick_mm):
            t = max(0.0, min(1.0, (val - thick_mm) / span_range))
            # Quantize to 16 ramp steps so adjacent equal-tone cells merge cleanly.
            qt = round(t * 15.0) / 15.0
            rgba = (255, int(210.0 * (1.0 - qt)) + 20, 20, int(90.0 + 95.0 * qt))
            if (
                last_rect is not None
                and last_gy == gy
                and last_gx is not None
                and gx == last_gx + 1
                and last_rgba == rgba
            ):
                last_rect.setWidth(last_rect.width() + cell_mm)
                last_gx = gx
            else:
                if last_rect is not None and last_rgba is not None:
                    spans.append((last_rect, QColor(*last_rgba)))
                last_rect = QRectF(gx * cell_mm, gy * cell_mm, cell_mm, cell_mm)
                last_gy = gy
                last_gx = gx
                last_rgba = rgba

        if last_rect is not None and last_rgba is not None:
            spans.append((last_rect, QColor(*last_rgba)))

        self._density_spans_cache_key = cache_key
        self._density_spans_cache = spans
        return spans

    def _draw_density_map(self, painter: QPainter, scale: float) -> None:
        """Draws the yellow-to-red thread density heatmap and peak callout badge."""
        if self._state is None:
            return
        self._stitch_cache.request_plan(self._state, allow_async=False)
        report = self._stitch_cache.preflight_report
        density = report.density
        if density.sample_count <= 0:
            return

        spans = self._build_density_spans(
            density, report.limits.thick_density_mm, report.limits.piled_density_mm
        )
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        for rect, color in spans:
            painter.fillRect(rect, color)

        if density.peak_pos_mm is not None and density.peak_mm_per_mm2 > 0.0:
            px_mm, py_mm = density.peak_pos_mm
            screen_pt = painter.worldTransform().map(QPointF(px_mm, py_mm))
            painter.resetTransform()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            radius = max(6.0, min(16.0, scale * 0.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(0, 0, 0, 230), 3.5))
            painter.drawEllipse(screen_pt, radius, radius)
            painter.setPen(QPen(QColor(255, 255, 255, 245), 1.8))
            painter.drawEllipse(screen_pt, radius, radius)

            label = f"Peak: {density.peak_mm_per_mm2:.1f} mm/mm²"
            font = QFont(painter.font())
            font.setPointSize(9)
            font.setBold(True)
            painter.setFont(font)
            metrics = QFontMetricsF(font)
            pill_w = metrics.horizontalAdvance(label) + 12.0
            pill_h = metrics.height() + 6.0
            lx = min(max(6.0, screen_pt.x() + radius + 6.0), max(6.0, self.width() - pill_w - 6.0))
            ly = min(max(6.0, screen_pt.y() - pill_h * 0.5), max(6.0, self.height() - pill_h - 6.0))
            pill_rect = QRectF(lx, ly, pill_w, pill_h)
            painter.setPen(QPen(QColor(255, 255, 255, 90), 1.0))
            painter.setBrush(QBrush(QColor(20, 20, 24, 220)))
            painter.drawRoundedRect(pill_rect, 4.0, 4.0)
            painter.setPen(QColor(255, 255, 255))
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()

    def _draw_issue_spotlight(self, painter: QPainter, scale: float) -> None:
        """Draws a dimmed scrim with a bright cutout around the active issue spot."""
        issue = self._spotlight_issue
        if issue is None or not issue.spots:
            return
        idx = max(0, min(self._spotlight_spot_index, len(issue.spots) - 1))
        spot = issue.spots[idx]
        min_x, min_y, max_x, max_y = spot.bounds_mm

        pad_mm = max(2.0, 14.0 / max(scale, 0.1))
        spot_world = QRectF(
            min_x - pad_mm,
            min_y - pad_mm,
            max(0.1, max_x - min_x) + 2.0 * pad_mm,
            max(0.1, max_y - min_y) + 2.0 * pad_mm,
        )

        painter.save()
        tl_px = painter.worldTransform().map(spot_world.topLeft())
        br_px = painter.worldTransform().map(spot_world.bottomRight())
        spot_px = QRectF(tl_px, br_px).normalized()

        painter.resetTransform()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        scrim_path = QPainterPath()
        scrim_path.setFillRule(Qt.FillRule.OddEvenFill)
        scrim_path.addRect(QRectF(0.0, 0.0, float(self.width()), float(self.height())))
        scrim_path.addRoundedRect(spot_px, 6.0, 6.0)
        painter.fillPath(scrim_path, QColor(0, 0, 0, 115))

        if issue.severity == IssueSeverity.ERROR:
            ring_color = QColor("#e74c3c")
        elif issue.severity == IssueSeverity.WARNING:
            ring_color = QColor("#f39c12")
        else:
            ring_color = QColor("#3498db")

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(0, 0, 0, 210), 4.0))
        painter.drawRoundedRect(spot_px, 6.0, 6.0)
        painter.setPen(QPen(ring_color, 2.2))
        painter.drawRoundedRect(spot_px, 6.0, 6.0)
        painter.restore()

    def _draw_basting_box_preview(self, painter: QPainter) -> None:
        """Draws a dashed basting-box perimeter preview in Pixel View."""
        if self._state is None or not self._state.basting_box_enabled:
            return
        min_x = math.inf
        min_y = math.inf
        max_x = -math.inf
        max_y = -math.inf
        has_visible = False
        for layer in self._state.layers:
            if not layer.visible or layer.opacity <= 0.0:
                continue
            orig_w = layer.image.width() * layer.pixel_size.width()
            orig_h = layer.image.height() * layer.pixel_size.height()
            if orig_w <= 0.0 or orig_h <= 0.0:
                continue
            rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)
            tr = _center_rotation_transform(rect.center(), layer.rotation)
            for corner in (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()):
                pt = tr.map(corner)
                has_visible = True
                min_x = min(min_x, pt.x())
                min_y = min(min_y, pt.y())
                max_x = max(max_x, pt.x())
                max_y = max(max_y, pt.y())
        if not has_visible:
            return
        hoop_mm = self._hoop_dimensions_mm()
        basting_rect = compute_basting_box_rect_mm(
            (min_x, min_y, max_x, max_y),
            hoop_mm,
            self._state.basting_box_margin_mm,
        )
        if basting_rect is None:
            return
        x0, y0, x1, y1 = basting_rect
        painter.save()
        pen = QPen(QColor(self._state.basting_box_color), 0.0, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        pen.setWidthF(1.5)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(x0, y0, x1 - x0, y1 - y0))
        painter.restore()

    def _draw_transform_hud(self, painter: QPainter, text: str, cursor_px: QPointF) -> None:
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
        if self._state is None:
            return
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

            scaled_x = layer.image.width() * pixel_size.width()
            scaled_y = layer.image.height() * pixel_size.height()
            if scaled_x > 0.0 and scaled_y > 0.0:
                painter.save()
                painter.setOpacity(layer.opacity)
                painter.translate(scaled_x / 2 + offset.x(), scaled_y / 2 + offset.y())
                painter.rotate(rotation)
                painter.translate(-(scaled_x / 2 + offset.x()), -(scaled_y / 2 + offset.y()))
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                painter.drawImage(QRectF(offset.x(), offset.y(), scaled_x, scaled_y), layer.image)
                painter.restore()

            if show_handles and selected_layer and layer.uuid == selected_layer.uuid:
                self._draw_layer_handles(painter, offset, pixel_size, rotation)

        if self._state.basting_box_enabled:
            self._draw_basting_box_preview(painter)

        layer = self._state.selected_layer
        if (
            layer is not None
            and layer.selected_partition_uuid is not None
            and layer.visible
            and self._mode_status == Canvas.ModeStatus.IDLE
            and show_selected_partition
        ):
            self._draw_selected_partition_overlay(painter, layer)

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
        allow_async: bool = True,
    ) -> None:
        """Backward-compatible helper forwarding stitch-view painting to renderer."""
        if self._state is None:
            return
        del show_handles  # Canvas handles are drawn by _paint_to_qimage after stitch layers.
        self._stitch_renderer.paint_stitch_view_layers(
            painter=painter,
            state=self._state,
            view_mode=view_mode,
            bg_color=bg_color,
            scale=scale,
            selected_layer=selected_layer,
            sel_offset=sel_offset,
            sel_pixel_size=sel_pixel_size,
            sel_rotation=sel_rotation,
            is_transform_active=(self._mode_status != Canvas.ModeStatus.IDLE),
            show_selected_partition=show_selected_partition,
            show_jumps=bool(self._show_jump_stitches),
            show_pixel_underlay=bool(self._show_pixel_underlay_in_stitch_view),
            is_interactive_zooming=self._is_interactive_zooming,
            stitch_limit=stitch_limit,
            show_reticle=show_reticle,
            allow_async=allow_async,
        )

    def _invalidate_playback_caches(self) -> None:
        self._stitch_renderer.invalidate_playback_caches()

    def _get_layer_handles(self, layer: Layer) -> dict[HandleType, QPointF]:
        assert self._state is not None
        return CanvasTransformController.get_layer_handles(self._state, layer)

    def _draw_layer_handles(
        self, painter: QPainter, position: QPointF, pixel_size: QSizeF, rotation: float
    ) -> None:
        if self._state is None:
            return
        selected = self._state.selected_layer
        if selected is not None and selected.locked:
            orig_w = selected.image.width() * pixel_size.width()
            orig_h = selected.image.height() * pixel_size.height()
            if orig_w <= 0.0 or orig_h <= 0.0:
                return
            rect = QRectF(position.x(), position.y(), orig_w, orig_h)
            painter.save()
            painter.translate(rect.center())
            painter.rotate(rotation)
            painter.translate(-rect.center())
            pen = QPen(QColor(145, 145, 155, 220), 0.0, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            pen.setWidthF(1.5)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect)
            painter.restore()
            return
        CanvasTransformController.draw_layer_handles(
            painter, self._state, self._cached_handle_color, position, pixel_size, rotation
        )

    def _snap_point(self, pt: QPointF, exclude_layer: Layer | None = None) -> QPointF:
        return self._transform.snap_point(
            self._state, self._cached_hoop_size, pt, exclude_layer=exclude_layer
        )

    def _snap_position(self, layer: Layer, candidate_pos: QPointF) -> QPointF:
        return self._transform.snap_position(
            self._state, self._cached_hoop_size, layer, candidate_pos
        )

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
        mods = event.modifiers()
        plain_key = not bool(
            mods
            & (
                Qt.KeyboardModifier.ShiftModifier
                | Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.AltModifier
                | Qt.KeyboardModifier.MetaModifier
            )
        )
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_in()
            event.accept()
        elif key == Qt.Key.Key_Minus:
            self.zoom_out()
            event.accept()
        elif key == Qt.Key.Key_H and plain_key:
            layer = self._state.selected_layer
            if layer:
                if layer.locked:
                    self.locked_layer_action_blocked.emit(layer)
                else:
                    new_image, new_partitions = layer.flipped_image_and_partitions(True, False)
                    self._state.update_layer_image_and_partitions(layer, new_image, new_partitions)
            event.accept()
        elif key == Qt.Key.Key_V and plain_key:
            layer = self._state.selected_layer
            if layer:
                if layer.locked:
                    self.locked_layer_action_blocked.emit(layer)
                else:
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
            if self._spotlight_issue is not None:
                self.clear_issue_spotlight()
                event.accept()
            elif self.cancel_active_interaction():
                event.accept()
            else:
                super().keyPressEvent(event)
        elif (
            key in _NUDGE_KEY_DELTAS
            and not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier))
            and self._state.selected_layer is not None
        ):
            layer = self._state.selected_layer
            if layer.locked:
                self.locked_layer_action_blocked.emit(layer)
            else:
                step = (
                    NUDGE_SHIFT_STEP_MM
                    if mods & Qt.KeyboardModifier.ShiftModifier
                    else NUDGE_STEP_MM
                )
                sign_x, sign_y = _NUDGE_KEY_DELTAS[key]
                self._state.nudge_layer_position(layer, sign_x * step, sign_y * step)
            event.accept()
        elif (
            key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)
            and self._mode_status == Canvas.ModeStatus.IDLE
            and plain_key
            and self._state.selected_layer is not None
        ):
            layer = self._state.selected_layer
            if layer.locked:
                self.locked_layer_action_blocked.emit(layer)
            else:
                self._state.delete_layer(layer)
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
                if self._pan_last_pos is None:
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
        sel_offset, sel_pixel_size, sel_rotation = self._transform.compute_selected_layer_preview(
            selected_layer
        )
        return _format_transform_hud_text(
            self._mode_status, selected_layer, sel_offset, sel_pixel_size, sel_rotation
        )

    @override
    def focusOutEvent(self, event: QFocusEvent) -> None:
        self._space_held = False
        self._pan_last_pos = None
        self._transform.hud_cursor_px = None
        if not self.cancel_active_interaction():
            self.unsetCursor()
        if self._quick_peek_pixel_active:
            self._quick_peek_pixel_active = False
            self.update()
        super().focusOutEvent(event)

    def cancel_active_interaction(self) -> bool:
        """Aborts an in-progress move, scale, or rotation drag without committing."""
        if not self._transform.cancel_active_interaction():
            return False
        if not self._space_held:
            self.unsetCursor()
        self.update()
        return True

    def _update_hover_cursor(self, pos: QPointF) -> None:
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
        selected_layer = self._state.selected_layer
        if selected_layer is not None and selected_layer.visible and not selected_layer.locked:
            handle = CanvasTransformController.handle_at_canvas_pos(
                self._state, self.screen_to_world(pos), scale
            )
            if handle != Canvas.HandleType.NONE:
                self.setCursor(
                    CanvasTransformController.cursor_for_handle(handle, selected_layer.rotation)
                )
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
        pan_delta = wheel_event_pan_delta(event)
        if pan_delta is not None:
            dx, dy = pan_delta
            if dx != 0.0 or dy != 0.0:
                self.pan_by_pixels(dx, dy)
                self._emit_cursor_position(event.position())
            event.accept()
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            event.ignore()
            return
        super().wheelEvent(event)

    def _get_layer_at_position(self, pos: QPointF) -> Layer | None:
        if not self._state or not self._state.layers:
            return None
        point = self.screen_to_world(pos)
        for layer in reversed(self._state.layers):
            if not layer.visible or layer.opacity == 0 or layer.locked:
                continue
            if layer.is_point_inside(point):
                return layer
        return None

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and self._space_held
        ):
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
        if selected_layer is not None and selected_layer.visible and not selected_layer.locked:
            handles = self._get_layer_handles(selected_layer)
            handle_type = CanvasTransformController.handle_at_canvas_pos(
                self._state, pos_canvas, scale, handles=handles
            )
            if handle_type != Canvas.HandleType.NONE:
                event.accept()
                self._transform.mouse_start_world = pos_canvas
                self._transform.hud_cursor_px = event.position()
                if handle_type == Canvas.HandleType.ROTATION:
                    self._transform.mode_status = Canvas.ModeStatus.ROTATING
                    self._transform.start_rotation = float(selected_layer.rotation)
                else:
                    self._transform.mode_status = Canvas.ModeStatus.SCALING
                    self._transform.scale_anchor_type = self._SCALE_ANCHOR_MAP[handle_type]
                    self._transform.global_anchor = handles[self._transform.scale_anchor_type]
                self.update()
                return

        layer = self._get_layer_at_position(event.position())
        if layer:
            event.accept()
            self._transform.mouse_start_world = pos_canvas
            self._transform.hud_cursor_px = event.position()
            self._transform.mode_status = Canvas.ModeStatus.MOVING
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
        if self._pan_last_pos is None:
            return False
        if not (event.buttons() & (Qt.MouseButton.MiddleButton | Qt.MouseButton.LeftButton)):
            return False
        delta = event.position() - self._pan_last_pos
        self._pan_last_pos = event.position()
        self.pan_by_pixels(delta.x(), delta.y())
        event.accept()
        return True

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._emit_cursor_position(event.position())
        if self._handle_pan_move(event):
            return

        if not self._state or not self._state.layers or self._mode != Canvas.Mode.MOVE:
            event.ignore()
            return

        layer = self._state.selected_layer
        status = self._mode_status
        if status == Canvas.ModeStatus.MOVING:
            event.accept()
            if not layer:
                return
            self._transform.hud_cursor_px = event.position()
            delta_mm = self.screen_to_world(event.position()) - self._transform.mouse_start_world
            candidate_pos = layer.position + delta_mm
            self._transform.snap_guide_x = None
            self._transform.snap_guide_y = None
            snapped_pos = self._snap_position(layer, candidate_pos)
            self._transform.mouse_delta = snapped_pos - layer.position
            self.update()
        elif status == Canvas.ModeStatus.ROTATING:
            event.accept()
            if layer:
                self._transform.hud_cursor_px = event.position()
                self._transform.handle_drag_rotate(
                    layer, self.screen_to_world(event.position()), event.modifiers()
                )
                self.update()
        elif status == Canvas.ModeStatus.SCALING:
            event.accept()
            if layer:
                self._transform.hud_cursor_px = event.position()
                self._transform.handle_drag_scale(
                    self._state,
                    self._cached_hoop_size,
                    layer,
                    self.screen_to_world(event.position()),
                    event.modifiers(),
                )
                self.update()
        else:
            self._update_hover_cursor(event.position())

    @override
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and self._pan_last_pos is not None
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
            self._transform.reset_idle()
            return

        moved_pos = self._transform.commit_release(self._state, layer)
        if moved_pos is not None:
            self.position_changed.emit(moved_pos)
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
        hoop_w_in, hoop_h_in = self._hoop_dimensions_in()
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

            diff_w = (orig_w - rot_w) / 2.0
            diff_h = (orig_h - rot_h) / 2.0
            w = px + diff_w + rot_w
            h = py + diff_h + rot_h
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
        """Renders the canvas to a ``QImage`` honoring ``ViewMode``, or None if detached."""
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
        """Renders a stateless preview ``QImage`` for ``view_mode``, or None if detached."""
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
        """Pans the viewport if needed so the active simulator needle stays visible."""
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
        """Gently pans the viewport so ``(x_mm, y_mm)`` stays inside the deadzone."""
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
        """Optional upper limit on drawn stitches, or None to draw all stitches."""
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
        """The two-tier ``StitchPlanCache`` backing this ``Canvas``."""
        return self._stitch_cache

    @property
    def state(self) -> State | None:
        """The active application document state, or None when detached."""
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
