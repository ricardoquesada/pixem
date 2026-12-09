# Pixem
# Copyright 2026 - Ricardo Quesada
"""Physical coordinate rulers (mm / inches) with live cursor ticks for Canvas."""

from __future__ import annotations

import math
from types import MappingProxyType
from typing import override

from PySide6.QtCore import QRectF, Qt, Slot
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent, QPalette, QPen
from PySide6.QtWidgets import QToolButton, QWidget

RULER_THICKNESS_PX = 22
INCHES_TO_MM = 25.4
VALID_RULER_UNITS: frozenset[str] = frozenset({"mm", "in"})

_MM_CANDIDATES: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 20.0, 25.0, 50.0, 100.0, 200.0)
_MM_SUBDIVISIONS = MappingProxyType(
    {
        1.0: 2,
        2.0: 2,
        5.0: 5,
        10.0: 5,
        20.0: 4,
        25.0: 5,
        50.0: 5,
        100.0: 5,
        200.0: 4,
    }
)

_IN_CANDIDATES: tuple[float, ...] = (0.125, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0)
_IN_SUBDIVISIONS = MappingProxyType(
    {
        0.125: 2,
        0.25: 2,
        0.5: 4,
        1.0: 4,
        2.0: 4,
        5.0: 5,
        10.0: 5,
    }
)

_MIN_MAJOR_SPACING_MM_PX = 48.0
_MIN_MAJOR_SPACING_IN_PX = 56.0


def choose_ruler_step(scale_px_per_mm: float, unit: str = "mm") -> tuple[float, int]:
    """Return ``(major_step_in_unit, minor_subdivisions)`` for the active zoom scale.

    Picks the smallest clean major tick interval whose screen spacing meets the
    legibility threshold for the requested unit.

    Args:
        scale_px_per_mm: Effective display pixels per millimeter.
        unit: Unit system, ``"mm"`` or ``"in"``.

    Returns:
        Tuple of ``(major_step, minor_subdivisions)`` in ``unit``.
    """
    safe_scale = scale_px_per_mm if math.isfinite(scale_px_per_mm) and scale_px_per_mm > 0 else 5.0
    normalized = unit if unit in VALID_RULER_UNITS else "mm"

    if normalized == "in":
        px_per_unit = safe_scale * INCHES_TO_MM
        for step in _IN_CANDIDATES:
            if step * px_per_unit >= _MIN_MAJOR_SPACING_IN_PX:
                return step, _IN_SUBDIVISIONS[step]
        last = _IN_CANDIDATES[-1]
        return last, _IN_SUBDIVISIONS[last]

    for step in _MM_CANDIDATES:
        if step * safe_scale >= _MIN_MAJOR_SPACING_MM_PX:
            return step, _MM_SUBDIVISIONS[step]
    last = _MM_CANDIDATES[-1]
    return last, _MM_SUBDIVISIONS[last]


def format_ruler_label(value_in_unit: float, unit: str = "mm") -> str:
    """Format a ruler major-tick coordinate compactly without trailing zeros."""
    if abs(value_in_unit) < 1e-9:
        return "0"
    rounded_int = round(value_in_unit)
    if abs(value_in_unit - rounded_int) < 1e-6:
        return str(rounded_int)
    text = f"{value_in_unit:.3f}" if unit == "in" else f"{value_in_unit:.2f}"
    return text.rstrip("0").rstrip(".")


class CanvasRuler(QWidget):
    """Horizontal or vertical physical measurement ruler synced to zoom and scroll."""

    def __init__(
        self,
        orientation: Qt.Orientation,
        parent: QWidget | None = None,
    ):
        """Initialize a ruler bar for ``orientation``.

        Args:
            orientation: Horizontal or vertical ruler orientation.
            parent: Optional parent widget, or None for a top-level widget.
        """
        super().__init__(parent)
        self._orientation = orientation
        self._scale_px_per_mm: float = 5.0
        self._scroll_offset_px: float = 0.0
        self._unit: str = "mm"
        self._cursor_mm: float | None = None

        if orientation == Qt.Orientation.Horizontal:
            self.setFixedHeight(RULER_THICKNESS_PX)
        else:
            self.setFixedWidth(RULER_THICKNESS_PX)

        font = QFont(self.font())
        font.setPointSize(8)
        self.setFont(font)

    @property
    def unit(self) -> str:
        """Active ruler unit (``"mm"`` or ``"in"``)."""
        return self._unit

    @property
    def scale_px_per_mm(self) -> float:
        """Current display pixels per millimeter."""
        return self._scale_px_per_mm

    @property
    def scroll_offset_px(self) -> float:
        """Current scroll offset in display pixels."""
        return self._scroll_offset_px

    @property
    def cursor_mm(self) -> float | None:
        """Tracked cursor coordinate in millimeters, or ``None`` when outside."""
        return self._cursor_mm

    @Slot(float)
    def set_scale(self, px_per_mm: float) -> None:
        """Update display pixels-per-millimeter scale and repaint."""
        if not math.isfinite(px_per_mm) or px_per_mm <= 0.0:
            return
        if abs(self._scale_px_per_mm - px_per_mm) < 1e-6:
            return
        self._scale_px_per_mm = float(px_per_mm)
        self.update()

    @Slot(float)
    def set_scroll_offset(self, offset_px: float) -> None:
        """Update viewport pixel offset and repaint."""
        val = float(offset_px)
        if not math.isfinite(val):
            return
        if abs(self._scroll_offset_px - val) < 1e-6:
            return
        self._scroll_offset_px = val
        self.update()

    @Slot(str)
    def set_unit(self, unit: str) -> None:
        """Set display unit to ``"mm"`` or ``"in"`` and repaint."""
        normalized = unit if unit in VALID_RULER_UNITS else "mm"
        if normalized == self._unit:
            return
        self._unit = normalized
        self.update()

    @Slot(object)
    def set_cursor_mm(self, coord_mm: float | None) -> None:
        """Update the cursor indicator coordinate in millimeters.

        Args:
            coord_mm: World coordinate in millimeters, or None (or non-finite)
                to clear the cursor indicator.
        """
        if coord_mm is not None and not math.isfinite(coord_mm):
            coord_mm = None
        if coord_mm == self._cursor_mm:
            return
        self._cursor_mm = None if coord_mm is None else float(coord_mm)
        self.update()

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        palette = self.palette()
        bg_color = palette.color(QPalette.ColorRole.Window)
        fg_color = palette.color(QPalette.ColorRole.WindowText)
        border_color = palette.color(QPalette.ColorRole.Mid)

        w = self.width()
        h = self.height()
        painter.fillRect(0, 0, w, h, bg_color)

        is_horizontal = self._orientation == Qt.Orientation.Horizontal
        length = w if is_horizontal else h
        thickness = h if is_horizontal else w

        # Border hairline separating ruler from viewport.
        painter.setPen(QPen(border_color, 1))
        if is_horizontal:
            painter.drawLine(0, thickness - 1, length, thickness - 1)
        else:
            painter.drawLine(thickness - 1, 0, thickness - 1, length)

        mm_per_unit = INCHES_TO_MM if self._unit == "in" else 1.0
        px_per_unit = self._scale_px_per_mm * mm_per_unit
        if px_per_unit <= 0.0 or length <= 0:
            painter.end()
            return

        major_step, subdivisions = choose_ruler_step(self._scale_px_per_mm, self._unit)
        minor_step = major_step / subdivisions

        start_unit = self._scroll_offset_px / px_per_unit
        end_unit = (self._scroll_offset_px + length) / px_per_unit
        first_idx = math.floor(start_unit / minor_step)
        last_idx = math.ceil(end_unit / minor_step)

        tick_pen = QPen(fg_color, 1)
        minor_color = QColor(fg_color)
        minor_color.setAlpha(135)
        minor_pen = QPen(minor_color, 1)

        for idx in range(first_idx, last_idx + 1):
            val_unit = idx * minor_step
            pos_px = val_unit * px_per_unit - self._scroll_offset_px
            if pos_px < -1.0 or pos_px > length + 1.0:
                continue

            is_major = idx % subdivisions == 0
            tick_len = 10 if is_major else 5
            painter.setPen(tick_pen if is_major else minor_pen)

            px_i = round(pos_px)
            if is_horizontal:
                painter.drawLine(px_i, thickness - tick_len, px_i, thickness - 1)
            else:
                painter.drawLine(thickness - tick_len, px_i, thickness - 1, px_i)

            if is_major:
                label = format_ruler_label(val_unit, self._unit)
                painter.setPen(tick_pen)
                if is_horizontal:
                    painter.drawText(
                        QRectF(px_i + 3, 1, 64, thickness - 9),
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                        label,
                    )
                else:
                    painter.save()
                    painter.translate(2, px_i - 3)
                    painter.rotate(-90)
                    painter.drawText(
                        QRectF(0, 0, 64, thickness - 9),
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                        label,
                    )
                    painter.restore()

        if self._cursor_mm is not None:
            cursor_px = round(self._cursor_mm * self._scale_px_per_mm - self._scroll_offset_px)
            if 0 <= cursor_px <= length:
                accent = palette.color(QPalette.ColorRole.Highlight)
                if not accent.isValid():
                    accent = QColor("#2563eb")
                painter.setPen(QPen(accent, 1.5))
                if is_horizontal:
                    painter.drawLine(cursor_px, 0, cursor_px, thickness - 1)
                else:
                    painter.drawLine(0, cursor_px, thickness - 1, cursor_px)

        painter.end()


class RulerCornerButton(QToolButton):
    """Square corner widget toggling ruler units between ``mm`` and ``in``."""

    def __init__(self, unit: str = "mm", parent: QWidget | None = None):
        """Initialize the corner unit-toggle button.

        Args:
            unit: Initial unit system (``"mm"`` or ``"in"``).
            parent: Optional parent widget, or None for a top-level widget.
        """
        super().__init__(parent)
        self.setFixedSize(RULER_THICKNESS_PX, RULER_THICKNESS_PX)
        self.setAutoRaise(True)
        font = QFont(self.font())
        font.setPointSize(7)
        font.setBold(True)
        self.setFont(font)
        self.setToolTip(self.tr("Click to toggle ruler units (mm / in)"))
        self._unit = "mm"
        self.set_unit(unit)

    @Slot(str)
    def set_unit(self, unit: str) -> None:
        """Update button text to reflect the active ruler unit."""
        normalized = unit if unit in VALID_RULER_UNITS else "mm"
        self._unit = normalized
        self.setText(normalized)
