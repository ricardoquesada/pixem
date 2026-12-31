# Pixem
# Copyright 2026 - Ricardo Quesada

"""Floating contextual canvas task bar for rapid layer actions."""

from __future__ import annotations

from typing import override

from PySide6.QtCore import QPoint, Qt, Signal, Slot
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QWidget,
)

from image_utils import create_toolbar_glyph_icon
from layer import ImageLayer, Layer

__all__ = ["ContextualTaskBar"]

_FILL_ITEMS: tuple[tuple[str, str], ...] = (
    ("auto_fill", "Auto Fill"),
    ("contour_fill", "Contour"),
    ("circular_fill", "Circular"),
    ("legacy_fill", "Legacy"),
    ("cross_stitch", "Cross (X)"),
)


class ContextualTaskBar(QFrame):
    """Draggable floating pill bar positioned over the active canvas viewport.

    Exposes the most frequent per-layer actions right next to the canvas so the
    user does not need to ping-pong across right-hand docks.
    """

    fill_method_selected = Signal(str)
    edit_pixels_requested = Signal()
    optimize_routes_requested = Signal()
    fit_to_hoop_requested = Signal()
    flip_horizontal_requested = Signal()
    flip_vertical_requested = Signal()
    duplicate_requested = Signal()
    lock_toggled = Signal(bool)
    dismissed = Signal()

    def __init__(self, parent: QWidget | None = None):
        """Initializes the floating contextual pill widget."""
        super().__init__(parent)
        self.setObjectName("contextual_taskbar")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFrameShadow(QFrame.Shadow.Raised)
        self.setStyleSheet(
            "QFrame#contextual_taskbar {"
            "  background-color: palette(window);"
            "  border: 1px solid palette(mid);"
            "  border-radius: 8px;"
            "}"
        )

        self._dragging = False
        self._drag_offset = QPoint()
        self._user_positioned = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 3, 6, 3)
        layout.setSpacing(4)

        self._grip = QLabel("⋮⋮", self)
        self._grip.setToolTip(self.tr("Drag to reposition task bar"))
        self._grip.setCursor(Qt.CursorShape.OpenHandCursor)
        self._grip.setStyleSheet("color: palette(placeholder-text); padding: 0 2px;")
        layout.addWidget(self._grip)

        self.fill_combo = QComboBox(self)
        self.fill_combo.setToolTip(self.tr("Fill Method for selected layer"))
        self.fill_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.fill_combo.setMinimumContentsLength(8)
        for key, label in _FILL_ITEMS:
            self.fill_combo.addItem(self.tr(label), key)
        self.fill_combo.currentIndexChanged.connect(self._on_fill_combo_changed)
        layout.addWidget(self.fill_combo)

        self.edit_pixels_btn = self._make_btn(
            self.tr("Pixels"),
            self.tr("Edit Layer Pixels"),
            self.edit_pixels_requested.emit,
        )
        self.optimize_btn = self._make_btn(
            self.tr("Optimize"),
            self.tr("Optimize All Partitions (Ctrl+Shift+O)"),
            self.optimize_routes_requested.emit,
        )
        self.fit_hoop_btn = self._make_btn(
            self.tr("Fit Hoop"),
            self.tr("Fit Layer to Hoop (Ctrl+Shift+H)"),
            self.fit_to_hoop_requested.emit,
        )
        self.flip_h_btn = self._make_btn(
            self.tr("Flip H"),
            self.tr("Flip Horizontal (H)"),
            self.flip_horizontal_requested.emit,
        )
        self.flip_v_btn = self._make_btn(
            self.tr("Flip V"),
            self.tr("Flip Vertical (V)"),
            self.flip_vertical_requested.emit,
        )
        self.duplicate_btn = self._make_btn(
            self.tr("Dup"),
            self.tr("Duplicate Layer (Ctrl+D)"),
            self.duplicate_requested.emit,
            icon_kind="duplicate",
        )
        self.lock_btn = self._make_btn(
            self.tr("Lock"),
            self.tr("Lock / Unlock Layer (Ctrl+L)"),
            None,
            icon_kind="lock",
            checkable=True,
        )
        self.lock_btn.toggled.connect(self.lock_toggled.emit)

        self.close_btn = QToolButton(self)
        self.close_btn.setAutoRaise(True)
        self.close_btn.setText("×")
        self.close_btn.setToolTip(
            self.tr("Hide Contextual Task Bar (View -> Show Contextual Task Bar)")
        )
        self.close_btn.clicked.connect(self.dismissed.emit)

        for btn in (
            self.edit_pixels_btn,
            self.optimize_btn,
            self.fit_hoop_btn,
            self.flip_h_btn,
            self.flip_v_btn,
            self.duplicate_btn,
            self.lock_btn,
            self.close_btn,
        ):
            layout.addWidget(btn)

        self.adjustSize()
        self.hide()

    def _make_btn(
        self,
        text: str,
        tooltip: str,
        callback: object | None,
        *,
        icon_kind: str | None = None,
        checkable: bool = False,
    ) -> QToolButton:
        btn = QToolButton(self)
        btn.setAutoRaise(True)
        btn.setText(text)
        btn.setToolTip(tooltip)
        btn.setCheckable(checkable)
        if icon_kind is not None:
            btn.setIcon(create_toolbar_glyph_icon(icon_kind))
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        else:
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        if callable(callback):
            btn.clicked.connect(callback)
        return btn

    def sync_for_layer(self, layer: Layer | None, *, enabled_pref: bool) -> None:
        """Synchronizes button states and visibility for ``layer``."""
        if not enabled_pref or layer is None:
            self.hide()
            return

        locked = bool(layer.locked)
        editable = not locked
        self.fill_combo.blockSignals(True)
        idx = self.fill_combo.findData(layer.embroidery_params.fill_method)
        if idx >= 0:
            self.fill_combo.setCurrentIndex(idx)
        self.fill_combo.blockSignals(False)
        self.fill_combo.setEnabled(editable)

        self.edit_pixels_btn.setEnabled(editable and isinstance(layer, ImageLayer))
        self.optimize_btn.setEnabled(editable and len(layer.partitions) > 0)
        self.fit_hoop_btn.setEnabled(editable)
        self.flip_h_btn.setEnabled(editable)
        self.flip_v_btn.setEnabled(editable)
        self.duplicate_btn.setEnabled(True)

        self.lock_btn.blockSignals(True)
        self.lock_btn.setChecked(locked)
        self.lock_btn.blockSignals(False)

        self.adjustSize()
        self.reposition_in_parent()
        self.show()
        self.raise_()

    def reposition_in_parent(self) -> None:
        """Positions the bar centered near the bottom of its parent (or clamps user drag)."""
        parent = self.parentWidget()
        if parent is None:
            return
        pw = parent.width()
        ph = parent.height()
        bw = self.sizeHint().width()
        bh = self.sizeHint().height()
        margin = 12
        if not self._user_positioned:
            x = max(margin, (pw - bw) // 2)
            y = max(margin, ph - bh - margin)
        else:
            x = max(margin, min(self.x(), max(margin, pw - bw - margin)))
            y = max(margin, min(self.y(), max(margin, ph - bh - margin)))
        self.move(x, y)

    @Slot(int)
    def _on_fill_combo_changed(self, _index: int) -> None:
        method = self.fill_combo.currentData()
        if isinstance(method, str) and method:
            self.fill_method_selected.emit(method)

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_offset = event.position().toPoint()
            self._grip.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and self.parentWidget() is not None:
            delta = event.position().toPoint() - self._drag_offset
            target = self.pos() + delta
            parent = self.parentWidget()
            margin = 6
            max_x = max(margin, parent.width() - self.width() - margin)
            max_y = max(margin, parent.height() - self.height() - margin)
            self.move(max(margin, min(target.x(), max_x)), max(margin, min(target.y(), max_y)))
            self._user_positioned = True
            event.accept()
            return
        super().mouseMoveEvent(event)

    @override
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._grip.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)
