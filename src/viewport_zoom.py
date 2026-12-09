# Pixem
# Copyright 2026 - Ricardo Quesada
"""Cross-platform viewport zoom controller and cursor-anchored scroll helpers.

Provides a unified ``ViewportZoomController`` event filter supporting:
- Native trackpad pinch gestures (``NativeGesture`` on macOS / Windows).
- Qt ``PinchGesture`` fallback on platforms without native gesture streams.
- Two-finger double-tap smart zoom (``SmartZoomNativeGesture``).
- Proportional ``Ctrl+Wheel`` (and ``Cmd+Wheel`` on macOS, mapped to ``ControlModifier`` by Qt).
- Cursor-anchored scrollbar compensation for ``QScrollArea`` viewports.
"""

from __future__ import annotations

import math
import sys
import weakref
from collections.abc import Callable
from typing import override

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QNativeGestureEvent, QPainter, QPalette, QPen, QWheelEvent
from PySide6.QtWidgets import QGestureEvent, QPinchGesture, QScrollArea, QWidget

WHEEL_BASE_FACTOR = 1.25
WHEEL_STEP_UNITS = 120.0
WHEEL_PAN_PX_PER_STEP = 48.0
MAX_NATIVE_ZOOM_DELTA = 1.0
MIN_ZOOM_MULTIPLIER = 0.25
MAX_ZOOM_MULTIPLIER = 4.0


def compute_native_zoom_multiplier(delta: float) -> float:
    """Convert a ``ZoomNativeGesture`` delta into a multiplicative zoom factor.

    Qt reports native pinch deltas in logarithmic-like increments centered at 0
    (positive = zoom in, negative = zoom out). Using ``exp(delta)`` ensures
    smooth, symmetric scaling that is always strictly positive.

    Args:
        delta: Raw ``QNativeGestureEvent.value()`` increment.

    Returns:
        Multiplicative zoom factor in ``[exp(-1), exp(1)]``, or ``1.0`` if invalid.
    """
    value = float(delta)
    if not math.isfinite(value) or value == 0.0:
        return 1.0
    clamped = max(-MAX_NATIVE_ZOOM_DELTA, min(MAX_NATIVE_ZOOM_DELTA, value))
    return math.exp(clamped)


def compute_wheel_zoom_multiplier(angle_delta_y: int) -> float:
    """Convert a mouse/trackpad wheel delta into a proportional zoom multiplier.

    Standard notched mouse wheels emit ``120`` units per detent, producing an
    exact ``1.25x`` or ``1/1.25x`` step, while high-resolution touchpads emit
    smaller increments for smooth continuous scaling.

    Args:
        angle_delta_y: Vertical wheel delta (``angleDelta().y()`` or fallback).

    Returns:
        Multiplicative zoom factor clamped to ``[0.25, 4.0]``, or ``1.0`` if zero.
    """
    if angle_delta_y == 0:
        return 1.0
    raw = WHEEL_BASE_FACTOR ** (float(angle_delta_y) / WHEEL_STEP_UNITS)
    return max(MIN_ZOOM_MULTIPLIER, min(MAX_ZOOM_MULTIPLIER, raw))


def apply_anchored_scroll_zoom(
    scroll_area: QScrollArea | None,
    content_widget: QWidget,
    old_zoom: float,
    new_zoom: float,
    apply_zoom: Callable[[float], None],
    anchor_viewport_pos: QPointF | None = None,
) -> None:
    """Apply a zoom change while keeping ``anchor_viewport_pos`` pinned on screen.

    Computes the pre-zoom widget-local point under ``anchor_viewport_pos``,
    invokes ``apply_zoom(new_zoom)`` (which updates the content widget size), and
    adjusts the ``QScrollArea`` scrollbars so the same logical coordinate remains
    under the cursor or viewport center.

    Args:
        scroll_area: Enclosing ``QScrollArea``, or ``None`` if unattached.
        content_widget: Zoomed child widget inside ``scroll_area``.
        old_zoom: Previous zoom factor (must be finite and > 0).
        new_zoom: Target zoom factor (must be finite and > 0).
        apply_zoom: Callback applying ``new_zoom`` and resizing ``content_widget``.
        anchor_viewport_pos: Anchor point in ``scroll_area.viewport()`` coordinates,
            or ``None`` to anchor around the viewport center.
    """
    if (
        not math.isfinite(old_zoom)
        or not math.isfinite(new_zoom)
        or old_zoom <= 0.0
        or new_zoom <= 0.0
    ):
        return

    if scroll_area is None:
        apply_zoom(new_zoom)
        return

    viewport = scroll_area.viewport()
    if anchor_viewport_pos is not None:
        vp_pos = QPointF(anchor_viewport_pos)
    else:
        vp_pos = QPointF(viewport.width() * 0.5, viewport.height() * 0.5)

    # content_widget.pos() is relative to viewport and encodes both scroll offset
    # (-h_bar, -v_bar) and any alignment offset when content is smaller than viewport.
    widget_pos = vp_pos - QPointF(content_widget.pos())

    apply_zoom(new_zoom)

    ratio = new_zoom / old_zoom
    h_bar = scroll_area.horizontalScrollBar()
    v_bar = scroll_area.verticalScrollBar()
    h_bar.setValue(round(widget_pos.x() * ratio - vp_pos.x()))
    v_bar.setValue(round(widget_pos.y() * ratio - vp_pos.y()))


def wheel_event_pan_delta(event: QWheelEvent) -> tuple[float, float] | None:
    """Extracts ``(dx_px, dy_px)`` scroll-pan delta from a non-Ctrl wheel event.

    Supports smooth trackpad ``pixelDelta()``, discrete mouse ``angleDelta()``,
    ``Shift+Wheel`` horizontal axis swap, and trackpad scroll-phase events.
    Returns ``None`` when ``ControlModifier`` is held (reserved for zoom) or
    when the event carries no pan motion.
    """
    if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
        return None

    pixel_delta = event.pixelDelta()
    if not pixel_delta.isNull():
        return (float(pixel_delta.x()), float(pixel_delta.y()))

    angle_delta = event.angleDelta()
    if not angle_delta.isNull():
        dx = float(angle_delta.x()) / 120.0 * WHEEL_PAN_PX_PER_STEP
        dy = float(angle_delta.y()) / 120.0 * WHEEL_PAN_PX_PER_STEP
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier and dx == 0.0 and dy != 0.0:
            dx, dy = dy, 0.0
        return (dx, dy)

    if event.phase() != Qt.ScrollPhase.NoScrollPhase:
        return (0.0, 0.0)

    return None


def draw_editor_desk_backdrop(painter: QPainter, widget: QWidget, artboard_rect: QRectF) -> None:
    """Paints a Canvas-style desk backdrop and subtle border around ``artboard_rect``."""
    is_dark = widget.palette().color(QPalette.ColorRole.Window).lightness() < 128
    desk_color = QColor(26, 26, 28) if is_dark else QColor(216, 218, 222)
    painter.fillRect(QRectF(0.0, 0.0, float(widget.width()), float(widget.height())), desk_color)

    border_color = QColor(255, 255, 255, 42) if is_dark else QColor(0, 0, 0, 56)
    painter.save()
    pen = QPen(border_color, 1.0)
    pen.setCosmetic(True)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRect(artboard_rect)
    painter.restore()


class ViewportCamera2D:
    """Free 2D pan/zoom camera mapping between viewport pixels and content pixels."""

    def __init__(
        self,
        zoom: float,
        min_zoom: float,
        max_zoom: float,
        content_w: float,
        content_h: float,
    ):
        """Initializes the camera centered on ``(content_w / 2, content_h / 2)``."""
        self.min_zoom = float(min_zoom)
        self.max_zoom = float(max_zoom)
        self.zoom = max(self.min_zoom, min(self.max_zoom, float(zoom)))
        self.view_center = QPointF(float(content_w) * 0.5, float(content_h) * 0.5)

    def viewport_origin_px(self, viewport_w: float, viewport_h: float) -> QPointF:
        """Top-left screen pixel coordinate corresponding to content ``(0, 0)``."""
        return QPointF(
            viewport_w * 0.5 - self.view_center.x() * self.zoom,
            viewport_h * 0.5 - self.view_center.y() * self.zoom,
        )

    def image_to_screen(self, point_img: QPointF, viewport_w: float, viewport_h: float) -> QPointF:
        """Maps content-space ``(x, y)`` to widget pixel coordinates."""
        origin = self.viewport_origin_px(viewport_w, viewport_h)
        return QPointF(
            origin.x() + point_img.x() * self.zoom,
            origin.y() + point_img.y() * self.zoom,
        )

    def screen_to_image(self, point_px: QPointF, viewport_w: float, viewport_h: float) -> QPointF:
        """Maps widget pixel coordinates to content-space ``(x, y)``."""
        origin = self.viewport_origin_px(viewport_w, viewport_h)
        return QPointF(
            (point_px.x() - origin.x()) / self.zoom,
            (point_px.y() - origin.y()) / self.zoom,
        )

    def center_on(self, content_w: float, content_h: float) -> None:
        """Centers the camera at ``(content_w / 2, content_h / 2)``."""
        self.view_center = QPointF(float(content_w) * 0.5, float(content_h) * 0.5)

    def set_view_center(self, center: QPointF, content_w: float, content_h: float) -> bool:
        """Sets ``view_center`` clamped within generous overscroll bounds around content."""
        cx = float(center.x())
        cy = float(center.y())
        if not (math.isfinite(cx) and math.isfinite(cy)):
            return False
        margin = max(float(content_w), float(content_h), 256.0)
        clamped = QPointF(
            max(-margin, min(float(content_w) + margin, cx)),
            max(-margin, min(float(content_h) + margin, cy)),
        )
        if clamped == self.view_center:
            return False
        self.view_center = clamped
        return True

    def pan_by_pixels(self, dx_px: float, dy_px: float, content_w: float, content_h: float) -> bool:
        """Pans the content by ``(dx_px, dy_px)`` screen pixels."""
        dx = float(dx_px)
        dy = float(dy_px)
        if not (math.isfinite(dx) and math.isfinite(dy)) or (dx == 0.0 and dy == 0.0):
            return False
        return self.set_view_center(
            QPointF(
                self.view_center.x() - dx / self.zoom,
                self.view_center.y() - dy / self.zoom,
            ),
            content_w,
            content_h,
        )

    def set_zoom(
        self,
        target_zoom: float,
        viewport_w: float,
        viewport_h: float,
        content_w: float,
        content_h: float,
        anchor_screen_pos: QPointF | None = None,
    ) -> bool:
        """Applies clamped ``target_zoom`` while keeping ``anchor_screen_pos`` stationary."""
        if not math.isfinite(target_zoom):
            return False
        new_zoom = max(self.min_zoom, min(self.max_zoom, float(target_zoom)))
        if abs(new_zoom - self.zoom) < 1e-6:
            return False

        if anchor_screen_pos is not None and viewport_w > 0.0 and viewport_h > 0.0:
            anchored_img = self.screen_to_image(anchor_screen_pos, viewport_w, viewport_h)
            self.zoom = new_zoom
            new_center = QPointF(
                anchored_img.x() - (anchor_screen_pos.x() - viewport_w * 0.5) / new_zoom,
                anchored_img.y() - (anchor_screen_pos.y() - viewport_h * 0.5) / new_zoom,
            )
            self.set_view_center(new_center, content_w, content_h)
        else:
            self.zoom = new_zoom
        return True

    def compute_fit_zoom(
        self,
        viewport_w: float,
        viewport_h: float,
        content_w: float,
        content_h: float,
        margin_px: float = 0.0,
    ) -> float | None:
        """Returns clamped magnification fitting ``content_w x content_h`` inside viewport."""
        avail_w = float(viewport_w) - 2.0 * float(margin_px)
        avail_h = float(viewport_h) - 2.0 * float(margin_px)
        if content_w <= 0.0 or content_h <= 0.0 or avail_w <= 0.0 or avail_h <= 0.0:
            return None
        raw = min(avail_w / content_w, avail_h / content_h)
        return max(self.min_zoom, min(self.max_zoom, raw))


class ViewportZoomController(QObject):
    """Event filter translating pinch, smart-zoom, and Ctrl+Wheel into Qt signals.

    Uses Qt signals and weak viewport references so parent widgets and dialogs
    can connect ``@Slot`` methods without creating Python reference cycles.
    """

    zoom_by = Signal(float, object, bool)
    pan_by = Signal(float, float)
    gesture_started = Signal()
    gesture_ended = Signal()
    smart_zoom_requested = Signal(object)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        handle_smart_zoom: bool = True,
    ):
        """Initialize the viewport zoom controller.

        Args:
            parent: Optional Qt parent ``QObject``.
            handle_smart_zoom: Whether ``SmartZoomNativeGesture`` events are
                accepted and emitted on ``smart_zoom_requested``.
        """
        super().__init__(parent)
        self._attached_widgets: weakref.WeakSet[QWidget] = weakref.WeakSet()
        self._viewport_ref: weakref.ref[QWidget] | None = None
        self._native_gesture_active = False
        self._handle_smart_zoom = handle_smart_zoom

    def set_viewport(self, viewport: QWidget | None) -> None:
        """Set the target ``QScrollArea`` viewport weakly for coordinate mapping.

        Args:
            viewport: Target viewport widget, or None to clear the tracked
                reference.
        """
        self._viewport_ref = weakref.ref(viewport) if viewport is not None else None

    def attach(self, widget: QWidget | None) -> None:
        """Install this controller as an event filter on ``widget`` idempotently.

        On non-macOS platforms, also subscribes ``widget`` to ``PinchGesture``
        events as a fallback when OS native gesture events are unavailable.

        Args:
            widget: Target widget (typically the zoomed content widget or its
                enclosing ``QScrollArea.viewport()``), or None for a no-op.
        """
        if widget is None or widget in self._attached_widgets:
            return
        self._attached_widgets.add(widget)
        widget.installEventFilter(self)
        if sys.platform != "darwin":
            widget.grabGesture(Qt.GestureType.PinchGesture)

    def _resolve_viewport(self, watched: QObject | None = None) -> QWidget | None:
        if self._viewport_ref is not None:
            vp = self._viewport_ref()
            if vp is not None:
                return vp
        if isinstance(watched, QWidget):
            node: object = watched
            while node is not None and not isinstance(node, QScrollArea):
                node = node.parent() if isinstance(node, QWidget) else None
            if isinstance(node, QScrollArea):
                return node.viewport()
        return None

    def _to_viewport_pos(self, watched: QObject, local_pos: QPointF) -> QPointF:
        """Map a watched widget's local position into viewport coordinates."""
        viewport = self._resolve_viewport(watched)
        if viewport is None or watched is viewport:
            return QPointF(local_pos)
        if isinstance(watched, QWidget):
            if watched.parent() is viewport:
                return local_pos + QPointF(watched.pos())
            return QPointF(watched.mapTo(viewport, local_pos.toPoint()))
        return QPointF(local_pos)

    def _handle_native_gesture(self, watched: QObject, event: QNativeGestureEvent) -> bool:
        gesture_type = event.gestureType()
        if gesture_type == Qt.NativeGestureType.BeginNativeGesture:
            self._native_gesture_active = True
            self.gesture_started.emit()
            event.accept()
            return True

        if gesture_type == Qt.NativeGestureType.ZoomNativeGesture:
            self._native_gesture_active = True
            multiplier = compute_native_zoom_multiplier(event.value())
            vp_pos = self._to_viewport_pos(watched, event.position())
            self.zoom_by.emit(multiplier, vp_pos, True)
            event.accept()
            return True

        if gesture_type == Qt.NativeGestureType.EndNativeGesture:
            was_active = self._native_gesture_active
            self._native_gesture_active = False
            if was_active:
                self.gesture_ended.emit()
            event.accept()
            return True

        if gesture_type == Qt.NativeGestureType.SmartZoomNativeGesture and self._handle_smart_zoom:
            vp_pos = self._to_viewport_pos(watched, event.position())
            self.smart_zoom_requested.emit(vp_pos)
            event.accept()
            return True

        if gesture_type == Qt.NativeGestureType.PanNativeGesture:
            delta = event.delta()
            dx = float(delta.x())
            dy = float(delta.y())
            if math.isfinite(dx) and math.isfinite(dy) and (dx != 0.0 or dy != 0.0):
                self.pan_by.emit(dx, dy)
            event.accept()
            return True

        return False

    def _pinch_anchor_viewport_pos(self, watched: QObject, pinch: QPinchGesture) -> QPointF | None:
        viewport = self._resolve_viewport(watched)
        if viewport is None or not viewport.isVisible():
            return None
        global_pt = pinch.hotSpot() if pinch.hasHotSpot() else pinch.centerPoint()
        if global_pt.isNull():
            return None
        return QPointF(viewport.mapFromGlobal(global_pt.toPoint()))

    def _handle_qt_gesture(self, watched: QObject, event: QGestureEvent) -> bool:
        if self._native_gesture_active:
            return False
        gesture = event.gesture(Qt.GestureType.PinchGesture)
        if not isinstance(gesture, QPinchGesture):
            return False

        state = gesture.state()
        if state == Qt.GestureState.GestureStarted:
            self.gesture_started.emit()

        if gesture.changeFlags() & QPinchGesture.ChangeFlag.ScaleFactorChanged:
            scale_factor = float(gesture.scaleFactor())
            if (
                math.isfinite(scale_factor)
                and scale_factor > 0.0
                and abs(scale_factor - 1.0) > 1e-6
            ):
                clamped = max(MIN_ZOOM_MULTIPLIER, min(MAX_ZOOM_MULTIPLIER, scale_factor))
                vp_pos = self._pinch_anchor_viewport_pos(watched, gesture)
                self.zoom_by.emit(clamped, vp_pos, True)

        if state in (Qt.GestureState.GestureFinished, Qt.GestureState.GestureCanceled):
            self.gesture_ended.emit()

        event.accept()
        return True

    def _handle_wheel(self, watched: QObject, event: QWheelEvent) -> bool:
        if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            return False

        angle_y = event.angleDelta().y()
        if angle_y == 0:
            angle_y = event.pixelDelta().y()

        multiplier = compute_wheel_zoom_multiplier(angle_y)
        if multiplier != 1.0:
            vp_pos = self._to_viewport_pos(watched, event.position())
            self.zoom_by.emit(multiplier, vp_pos, True)
        event.accept()
        return True

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Intercepts native pinch, Qt pinch, and Ctrl+Wheel zoom events."""
        etype = event.type()
        if (
            etype == QEvent.Type.NativeGesture
            and isinstance(event, QNativeGestureEvent)
            and self._handle_native_gesture(watched, event)
        ):
            return True
        if (
            etype == QEvent.Type.Gesture
            and isinstance(event, QGestureEvent)
            and self._handle_qt_gesture(watched, event)
        ):
            return True
        if (
            etype == QEvent.Type.Wheel
            and isinstance(event, QWheelEvent)
            and self._handle_wheel(watched, event)
        ):
            return True

        return super().eventFilter(watched, event)
