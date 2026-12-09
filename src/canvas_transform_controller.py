# Pixem
# Copyright 2025 Ricardo Quesada
"""Layer handle hit-testing, interactive transform math, and snapping for ``Canvas``."""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import IntEnum, auto
from types import MappingProxyType

from PySide6.QtCore import QPointF, QRectF, QSizeF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QTransform

from layer import INCHES_TO_MM, PIXEL_ASPECT_RATIOS, Layer
from preferences import Preferences, get_global_preferences
from state import State

DEFAULT_SCALE_FACTOR = 5.0
HANDLE_HIT_RADIUS_PX = 8.0


class HandleType(IntEnum):
    """Interactive selection handle identifiers around a layer."""

    NONE = 0
    TOP_LEFT = 1
    TOP_RIGHT = 2
    BOTTOM_LEFT = 3
    BOTTOM_RIGHT = 4
    ROTATION = 5


class ModeStatus(IntEnum):
    """Current interactive manipulation state of the canvas."""

    IDLE = auto()
    MOVING = auto()
    SCALING = auto()
    ROTATING = auto()


SCALE_ANCHOR_MAP: Mapping[HandleType, HandleType] = MappingProxyType(
    {
        HandleType.TOP_LEFT: HandleType.BOTTOM_RIGHT,
        HandleType.TOP_RIGHT: HandleType.BOTTOM_LEFT,
        HandleType.BOTTOM_LEFT: HandleType.TOP_RIGHT,
        HandleType.BOTTOM_RIGHT: HandleType.TOP_LEFT,
    }
)


def center_rotation_transform(center: QPointF, angle_deg: float) -> QTransform:
    """Returns a ``QTransform`` rotating clockwise by ``angle_deg`` around ``center``."""
    transform = QTransform()
    transform.translate(center.x(), center.y())
    transform.rotate(angle_deg)
    transform.translate(-center.x(), -center.y())
    return transform


def format_transform_hud_text(
    mode_status: ModeStatus,
    layer: Layer | None,
    sel_offset: QPointF | None,
    sel_pixel_size: QSizeF | None,
    sel_rotation: float | None,
) -> str | None:
    """Formats the live numeric HUD readout for an active canvas transform."""
    if layer is None:
        return None
    if mode_status == ModeStatus.MOVING:
        if sel_offset is None:
            return None
        return f"X: {sel_offset.x():.1f}, Y: {sel_offset.y():.1f} mm"
    if mode_status == ModeStatus.SCALING:
        if sel_pixel_size is None:
            return None
        w = layer.image.width() * sel_pixel_size.width()
        h = layer.image.height() * sel_pixel_size.height()
        return (
            f"{w:.1f} × {h:.1f} mm  "
            f"({sel_pixel_size.width():.2f}×{sel_pixel_size.height():.2f} mm/px)"
        )
    if mode_status == ModeStatus.ROTATING:
        if sel_rotation is None:
            return None
        return f"{round(sel_rotation) % 360}°"
    return None


@dataclass
class SnapTracker:
    """Tracks the closest horizontal and vertical snap deltas within a threshold."""

    threshold_mm: float
    best_dx: float | None = None
    best_dy: float | None = None
    guide_x: float | None = None
    guide_y: float | None = None

    def update_x(self, delta: float, target_val: float) -> None:
        """Records ``delta`` and guide ``target_val`` if closer than any prior X snap."""
        if abs(delta) <= self.threshold_mm and (
            self.best_dx is None or abs(delta) < abs(self.best_dx)
        ):
            self.best_dx = delta
            self.guide_x = target_val

    def update_y(self, delta: float, target_val: float) -> None:
        """Records ``delta`` and guide ``target_val`` if closer than any prior Y snap."""
        if abs(delta) <= self.threshold_mm and (
            self.best_dy is None or abs(delta) < abs(self.best_dy)
        ):
            self.best_dy = delta
            self.guide_y = target_val


class CanvasTransformController:
    """Manages interactive layer handle selection, move/scale/rotate drags, and snapping."""

    def __init__(self, prefs_getter: Callable[[], Preferences] = get_global_preferences) -> None:
        """Initializes idle transform interaction state."""
        self._prefs_getter = prefs_getter
        self.mode_status: ModeStatus = ModeStatus.IDLE
        self.mouse_start_world = QPointF(0.0, 0.0)
        self.mouse_delta = QPointF(0.0, 0.0)
        self.scale_preview = QSizeF(1.0, 1.0)
        self.position_preview_delta = QPointF(0.0, 0.0)
        self.rotation_preview = 0.0
        self.start_rotation = 0.0
        self.scale_anchor_type: HandleType = HandleType.NONE
        self.global_anchor = QPointF(0.0, 0.0)
        self.scale_unlocked_aspect = False
        self.hud_cursor_px: QPointF | None = None
        self.snap_guide_x: float | None = None
        self.snap_guide_y: float | None = None

    def compute_selected_layer_preview(
        self, selected_layer: Layer | None
    ) -> tuple[QPointF | None, QSizeF | None, float | None]:
        """Returns ``(position, pixel_size, rotation)`` reflecting any active drag preview."""
        if selected_layer is None:
            return None, None, None
        sel_offset = selected_layer.position
        sel_pixel_size = selected_layer.pixel_size
        sel_rotation = float(selected_layer.rotation)
        if self.mode_status == ModeStatus.MOVING:
            sel_offset = selected_layer.position + self.mouse_delta
        elif self.mode_status == ModeStatus.SCALING:
            sel_offset = selected_layer.position + self.position_preview_delta
            sel_pixel_size = QSizeF(
                selected_layer.pixel_size.width() * self.scale_preview.width(),
                selected_layer.pixel_size.height() * self.scale_preview.height(),
            )
        elif self.mode_status == ModeStatus.ROTATING:
            sel_rotation = selected_layer.rotation + self.rotation_preview
        return sel_offset, sel_pixel_size, sel_rotation

    def reset_idle(self) -> None:
        """Resets live transform deltas and snap guides back to idle."""
        self.mode_status = ModeStatus.IDLE
        self.mouse_start_world = QPointF(0.0, 0.0)
        self.mouse_delta = QPointF(0.0, 0.0)
        self.scale_preview = QSizeF(1.0, 1.0)
        self.position_preview_delta = QPointF(0.0, 0.0)
        self.rotation_preview = 0.0
        self.scale_unlocked_aspect = False
        self.hud_cursor_px = None
        self.snap_guide_x = None
        self.snap_guide_y = None

    def cancel_active_interaction(self) -> bool:
        """Cancels an active drag interaction; returns True if one was active."""
        if self.mode_status == ModeStatus.IDLE:
            return False
        self.reset_idle()
        return True

    @staticmethod
    def get_layer_handles(state: State, layer: Layer) -> dict[HandleType, QPointF]:
        """Computes the 4 corner handles and rotation knob in world millimeters."""
        scale = state.zoom_factor * DEFAULT_SCALE_FACTOR
        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)
        transform = center_rotation_transform(rect.center(), layer.rotation)

        handles = {
            HandleType.TOP_LEFT: transform.map(rect.topLeft()),
            HandleType.TOP_RIGHT: transform.map(rect.topRight()),
            HandleType.BOTTOM_LEFT: transform.map(rect.bottomLeft()),
            HandleType.BOTTOM_RIGHT: transform.map(rect.bottomRight()),
        }
        rotation_extension_canvas = 20.0 / scale
        local_rot_point = QPointF(rect.center().x(), rect.top() - rotation_extension_canvas)
        handles[HandleType.ROTATION] = transform.map(local_rot_point)
        return handles

    @classmethod
    def handle_at_canvas_pos(
        cls,
        state: State | None,
        pos_canvas: QPointF,
        scale: float,
        handles: Mapping[HandleType, QPointF] | None = None,
    ) -> HandleType:
        """Returns the handle at ``pos_canvas``, or ``HandleType.NONE``."""
        if state is None:
            return HandleType.NONE
        selected_layer = state.selected_layer
        if selected_layer is None or not selected_layer.visible:
            return HandleType.NONE
        resolved = handles if handles is not None else cls.get_layer_handles(state, selected_layer)
        for handle_type, handle_pos in resolved.items():
            if (handle_pos - pos_canvas).manhattanLength() * scale < HANDLE_HIT_RADIUS_PX:
                return handle_type
        return HandleType.NONE

    @staticmethod
    def cursor_for_handle(handle: HandleType, rotation_deg: float) -> Qt.CursorShape:
        """Returns the resize/rotate cursor shape matching rotated ``handle``."""
        if handle == HandleType.ROTATION:
            return Qt.CursorShape.PointingHandCursor
        base_angle = 45.0 if handle in (HandleType.TOP_LEFT, HandleType.BOTTOM_RIGHT) else 135.0
        angle = (base_angle + rotation_deg) % 180.0
        if angle < 22.5 or angle >= 157.5:
            return Qt.CursorShape.SizeHorCursor
        if angle < 67.5:
            return Qt.CursorShape.SizeFDiagCursor
        if angle < 112.5:
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.SizeBDiagCursor

    @staticmethod
    def draw_layer_handles(
        painter: QPainter,
        state: State,
        handle_color: QColor,
        position: QPointF,
        pixel_size: QSizeF,
        rotation: float,
    ) -> None:
        """Paints the dashed selection outline, corner handles, and rotation handle."""
        scale = state.zoom_factor * DEFAULT_SCALE_FACTOR
        handle_size_canvas = 8.0 / scale
        layer = state.selected_layer
        if not layer:
            return

        orig_w = layer.image.width() * pixel_size.width()
        orig_h = layer.image.height() * pixel_size.height()
        rect = QRectF(position.x(), position.y(), orig_w, orig_h)
        transform = center_rotation_transform(rect.center(), rotation)

        pts = [
            transform.map(rect.topLeft()),
            transform.map(rect.topRight()),
            transform.map(rect.bottomRight()),
            transform.map(rect.bottomLeft()),
        ]

        painter.save()
        painter.setPen(QPen(handle_color, 1.0 / scale, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(pts)

        top_center = (pts[0] + pts[1]) / 2.0
        rotation_extension_canvas = 20.0 / scale
        local_rot_point = QPointF(rect.center().x(), rect.top() - rotation_extension_canvas)
        rot_point = transform.map(local_rot_point)
        painter.drawLine(top_center, rot_point)

        painter.setPen(QPen(handle_color, 1.0 / scale, Qt.PenStyle.SolidLine))
        painter.setBrush(handle_color)
        for pt in pts:
            painter.drawRect(
                QRectF(
                    pt.x() - handle_size_canvas / 2.0,
                    pt.y() - handle_size_canvas / 2.0,
                    handle_size_canvas,
                    handle_size_canvas,
                )
            )
        painter.drawEllipse(rot_point, handle_size_canvas / 2.0, handle_size_canvas / 2.0)
        painter.restore()

    def _snap_point_to_targets(
        self,
        state: State | None,
        hoop_size_in: tuple[float, float],
        pt: QPointF,
        tracker: SnapTracker,
        snap_grid: bool,
        snap_hoop: bool,
        snap_layers: bool,
        exclude_layer: Layer | None,
    ) -> None:
        if snap_grid:
            grid_size = self._prefs_getter().get_grid_size_mm()
            near_x = round(pt.x() / grid_size) * grid_size
            tracker.update_x(near_x - pt.x(), near_x)
            near_y = round(pt.y() / grid_size) * grid_size
            tracker.update_y(near_y - pt.y(), near_y)

        if snap_hoop:
            hoop_w = hoop_size_in[0] * INCHES_TO_MM
            hoop_h = hoop_size_in[1] * INCHES_TO_MM
            tracker.update_x(0.0 - pt.x(), 0.0)
            tracker.update_x(hoop_w - pt.x(), hoop_w)
            tracker.update_y(0.0 - pt.y(), 0.0)
            tracker.update_y(hoop_h - pt.y(), hoop_h)

        if snap_layers and state:
            for other in state.layers:
                if not other.visible or (
                    exclude_layer is not None and other.uuid == exclude_layer.uuid
                ):
                    continue
                other_handles = self.get_layer_handles(state, other)
                for handle_type in (
                    HandleType.TOP_LEFT,
                    HandleType.TOP_RIGHT,
                    HandleType.BOTTOM_RIGHT,
                    HandleType.BOTTOM_LEFT,
                ):
                    opt = other_handles[handle_type]
                    tracker.update_x(opt.x() - pt.x(), opt.x())
                    tracker.update_y(opt.y() - pt.y(), opt.y())

    def snap_point(
        self,
        state: State | None,
        hoop_size_in: tuple[float, float],
        pt: QPointF,
        exclude_layer: Layer | None = None,
    ) -> QPointF:
        """Snaps a single point to the grid, hoop boundaries, or other layers."""
        scale = state.zoom_factor * DEFAULT_SCALE_FACTOR if state else DEFAULT_SCALE_FACTOR
        tracker = SnapTracker(threshold_mm=8.0 / scale)
        prefs = self._prefs_getter()
        self._snap_point_to_targets(
            state=state,
            hoop_size_in=hoop_size_in,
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
            self.snap_guide_x = tracker.guide_x
        if tracker.best_dy is not None:
            snapped.setY(pt.y() + tracker.best_dy)
            self.snap_guide_y = tracker.guide_y
        return snapped

    def _snap_position_to_other_layers(
        self,
        state: State,
        layer: Layer,
        candidate_pts: list[QPointF],
        tracker: SnapTracker,
    ) -> None:
        for other in state.layers:
            if other.uuid == layer.uuid or not other.visible:
                continue
            other_handles = self.get_layer_handles(state, other)
            other_corners = (
                other_handles[HandleType.TOP_LEFT],
                other_handles[HandleType.TOP_RIGHT],
                other_handles[HandleType.BOTTOM_RIGHT],
                other_handles[HandleType.BOTTOM_LEFT],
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

    def snap_position(
        self,
        state: State | None,
        hoop_size_in: tuple[float, float],
        layer: Layer,
        candidate_pos: QPointF,
    ) -> QPointF:
        """Snaps a layer's candidate position by evaluating corners and center."""
        if not state:
            return candidate_pos

        scale = state.zoom_factor * DEFAULT_SCALE_FACTOR
        prefs = self._prefs_getter()
        snap_grid = prefs.get_snap_to_grid()
        snap_hoop = prefs.get_snap_to_hoop()
        snap_layers = prefs.get_snap_to_layers()
        if not (snap_grid or snap_hoop or snap_layers):
            return candidate_pos

        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        rect_local = QRectF(0.0, 0.0, orig_w, orig_h)
        center_local = rect_local.center()
        transform = center_rotation_transform(center_local, layer.rotation)

        local_pts = (
            transform.map(rect_local.topLeft()),
            transform.map(rect_local.topRight()),
            transform.map(rect_local.bottomRight()),
            transform.map(rect_local.bottomLeft()),
            center_local,
        )
        candidate_pts = [candidate_pos + p for p in local_pts]

        tracker = SnapTracker(threshold_mm=8.0 / scale)
        if snap_grid:
            grid_size = prefs.get_grid_size_mm()
            for pt in candidate_pts:
                near_x = round(pt.x() / grid_size) * grid_size
                tracker.update_x(near_x - pt.x(), near_x)
                near_y = round(pt.y() / grid_size) * grid_size
                tracker.update_y(near_y - pt.y(), near_y)

        if snap_hoop:
            hoop_w = hoop_size_in[0] * INCHES_TO_MM
            hoop_h = hoop_size_in[1] * INCHES_TO_MM
            for pt in candidate_pts[:4]:
                tracker.update_x(0.0 - pt.x(), 0.0)
                tracker.update_x(hoop_w - pt.x(), hoop_w)
                tracker.update_y(0.0 - pt.y(), 0.0)
                tracker.update_y(hoop_h - pt.y(), hoop_h)
            center_pt = candidate_pts[4]
            tracker.update_x(hoop_w / 2.0 - center_pt.x(), hoop_w / 2.0)
            tracker.update_y(hoop_h / 2.0 - center_pt.y(), hoop_h / 2.0)

        if snap_layers:
            self._snap_position_to_other_layers(state, layer, candidate_pts, tracker)

        snapped_pos = QPointF(candidate_pos)
        if tracker.best_dx is not None:
            snapped_pos.setX(candidate_pos.x() + tracker.best_dx)
            self.snap_guide_x = tracker.guide_x
        if tracker.best_dy is not None:
            snapped_pos.setY(candidate_pos.y() + tracker.best_dy)
            self.snap_guide_y = tracker.guide_y
        return snapped_pos

    def handle_drag_rotate(
        self,
        layer: Layer,
        curr_world: QPointF,
        modifiers: Qt.KeyboardModifier,
    ) -> None:
        """Updates live rotation preview delta from pointer world position."""
        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        center = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h).center()

        v_start = self.mouse_start_world - center
        v_curr = curr_world - center
        angle_start = math.degrees(math.atan2(v_start.y(), v_start.x()))
        angle_curr = math.degrees(math.atan2(v_curr.y(), v_curr.x()))
        new_rotation = self.start_rotation + (angle_curr - angle_start)

        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            new_rotation = round(new_rotation / 15.0) * 15.0

        self.rotation_preview = new_rotation - layer.rotation

    def handle_drag_scale(
        self,
        state: State | None,
        hoop_size_in: tuple[float, float],
        layer: Layer,
        curr_world: QPointF,
        modifiers: Qt.KeyboardModifier,
    ) -> None:
        """Updates live scale and anchor-preserving position delta from pointer world pos."""
        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        if orig_w <= 0.0 or orig_h <= 0.0:
            return
        rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)
        transform = center_rotation_transform(rect.center(), layer.rotation)
        inverse_transform, invertible = transform.inverted()
        if not invertible:
            return

        self.snap_guide_x = None
        self.snap_guide_y = None
        snapped_curr = self.snap_point(state, hoop_size_in, curr_world, exclude_layer=layer)
        local_mouse = inverse_transform.map(snapped_curr)
        local_anchor = inverse_transform.map(self.global_anchor)

        new_w = max(1.0, abs(local_mouse.x() - local_anchor.x()))
        new_h = max(1.0, abs(local_mouse.y() - local_anchor.y()))
        is_freeform = layer.pixel_aspect_ratio_mode == "Freeform"
        shift_held = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        lock_aspect = (not is_freeform) if not shift_held else is_freeform
        self.scale_unlocked_aspect = not lock_aspect
        if lock_aspect:
            orig_ratio = orig_w / orig_h
            if new_w / new_h > orig_ratio:
                new_w = new_h * orig_ratio
            else:
                new_h = new_w / orig_ratio

        self.scale_preview = QSizeF(new_w / orig_w, new_h / orig_h)
        new_center_local = QPointF(new_w / 2.0, new_h / 2.0)

        anchor_offsets = {
            HandleType.BOTTOM_RIGHT: QPointF(new_w, new_h),
            HandleType.BOTTOM_LEFT: QPointF(0.0, new_h),
            HandleType.TOP_RIGHT: QPointF(new_w, 0.0),
            HandleType.TOP_LEFT: QPointF(0.0, 0.0),
        }
        local_anchor_relative = anchor_offsets.get(self.scale_anchor_type, QPointF(0.0, 0.0))
        v_anchor_local_new = local_anchor_relative - new_center_local
        v_anchor_global_new = QTransform().rotate(layer.rotation).map(v_anchor_local_new)

        new_position = self.global_anchor - v_anchor_global_new - new_center_local
        self.position_preview_delta = new_position - layer.position

    def commit_release(
        self,
        state: State,
        layer: Layer,
    ) -> QPointF | None:
        """Commits active rotation/scale onto ``state`` or returns new position for MOVING."""
        status = self.mode_status
        moved_pos: QPointF | None = None
        if status == ModeStatus.MOVING:
            moved_pos = layer.position + self.mouse_delta
        elif status == ModeStatus.ROTATING:
            new_rotation = int(layer.rotation + self.rotation_preview) % 360
            props = copy.deepcopy(layer.properties)
            props.rotation = new_rotation
            state.set_layer_properties(layer, props)
        elif status == ModeStatus.SCALING:
            new_pixel_size = (
                layer.pixel_size.width() * self.scale_preview.width(),
                layer.pixel_size.height() * self.scale_preview.height(),
            )
            new_position = layer.position + self.position_preview_delta
            props = copy.deepcopy(layer.properties)
            props.pixel_size = new_pixel_size
            props.position = (new_position.x(), new_position.y())
            if self.scale_unlocked_aspect and props.pixel_aspect_ratio_mode != "Freeform":
                expected_ratio = PIXEL_ASPECT_RATIOS.get(props.pixel_aspect_ratio_mode, 1.0)
                if new_pixel_size[0] > 0.0:
                    actual_ratio = new_pixel_size[1] / new_pixel_size[0]
                    if abs(actual_ratio - expected_ratio) > 1e-3:
                        props.pixel_aspect_ratio_mode = "Freeform"
            state.set_layer_properties(layer, props)

        self.reset_idle()
        return moved_pos
