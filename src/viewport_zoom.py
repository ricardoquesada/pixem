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

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, Signal
from PySide6.QtGui import QNativeGestureEvent, QWheelEvent
from PySide6.QtWidgets import QGestureEvent, QPinchGesture, QScrollArea, QWidget

WHEEL_BASE_FACTOR = 1.25
WHEEL_STEP_UNITS = 120.0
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
