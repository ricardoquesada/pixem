# Pixem
# Copyright 2026 - Ricardo Quesada

"""Interactive ``Add Patch Border...`` dialog with live pixel-art silhouette preview."""

from __future__ import annotations

from typing import override

from PySide6.QtCore import QRect, QSize, Qt, Slot
from PySide6.QtGui import QColor, QImage, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from image_utils import contrast_text_color
from layer import Layer
from patch_border import PatchBorderOptions, build_patch_border_image
from viewport_zoom import create_checkerboard_brush

__all__ = ["PatchBorderDialog"]


class _PatchBorderPreviewWidget(QWidget):
    """Renders the source sprite composited over its generated patch border."""

    def __init__(self, source_image: QImage, parent: QWidget | None = None):
        """Initializes the preview widget."""
        super().__init__(parent)
        self._source = source_image.copy()
        self._border = QImage()
        self._pad = (0, 0)
        self._checker = create_checkerboard_brush()
        self.setMinimumSize(QSize(280, 220))

    def set_border_preview(self, border_img: QImage, pad: tuple[int, int]) -> None:
        """Updates the rendered border overlay and repaints."""
        self._border = border_img.copy()
        self._pad = pad
        self.update()

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        try:
            frame = self.rect().adjusted(1, 1, -2, -2)
            painter.fillRect(frame, self._checker)

            base = self._border if not self._border.isNull() else self._source
            if not base.isNull() and base.width() > 0 and base.height() > 0:
                avail_w = max(1, frame.width() - 16)
                avail_h = max(1, frame.height() - 16)
                scale = min(avail_w / base.width(), avail_h / base.height())
                dw = max(1, round(base.width() * scale))
                dh = max(1, round(base.height() * scale))
                dx = frame.x() + (frame.width() - dw) // 2
                dy = frame.y() + (frame.height() - dh) // 2
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                if not self._border.isNull():
                    painter.drawImage(QRect(dx, dy, dw, dh), self._border)
                    pad_x, pad_y = self._pad
                    sx = dx + round(pad_x * scale)
                    sy = dy + round(pad_y * scale)
                    sw = max(1, round(self._source.width() * scale))
                    sh = max(1, round(self._source.height() * scale))
                    painter.drawImage(QRect(sx, sy, sw, sh), self._source)
                else:
                    painter.drawImage(QRect(dx, dy, dw, dh), self._source)

            painter.setPen(QPen(QColor(140, 140, 150), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(frame)
        finally:
            painter.end()


class PatchBorderDialog(QDialog):
    """Modal dialog configuring a one-click silhouette patch border around a layer."""

    def __init__(self, source_layer: Layer, parent: QWidget | None = None):
        """Initializes the patch border configuration dialog."""
        super().__init__(parent)
        self.setWindowTitle(self.tr("Add Patch Border"))
        self.setMinimumWidth(520)

        self._source_layer = source_layer
        self._border_color = QColor("#111111")
        self._backing_color = QColor("#f5f5f5")

        self._preview = _PatchBorderPreviewWidget(source_layer.image, self)

        self._margin_spin = QSpinBox(self)
        self._margin_spin.setRange(0, 6)
        self._margin_spin.setValue(1)
        self._margin_spin.setSuffix(self.tr(" px"))
        self._margin_spin.valueChanged.connect(self._refresh_preview)

        self._thickness_spin = QSpinBox(self)
        self._thickness_spin.setRange(1, 6)
        self._thickness_spin.setValue(2)
        self._thickness_spin.setSuffix(self.tr(" px"))
        self._thickness_spin.valueChanged.connect(self._refresh_preview)

        self._rounded_checkbox = QCheckBox(self.tr("Rounded outer corners"), self)
        self._rounded_checkbox.setChecked(True)
        self._rounded_checkbox.toggled.connect(self._refresh_preview)

        self._border_color_btn = QPushButton(self)
        self._border_color_btn.clicked.connect(self._on_pick_border_color)

        self._backing_checkbox = QCheckBox(self.tr("Fill inner patch backing"), self)
        self._backing_checkbox.setChecked(False)
        self._backing_checkbox.toggled.connect(self._on_backing_toggled)

        self._backing_color_btn = QPushButton(self)
        self._backing_color_btn.setEnabled(False)
        self._backing_color_btn.clicked.connect(self._on_pick_backing_color)

        backing_row = QHBoxLayout()
        backing_row.setContentsMargins(0, 0, 0, 0)
        backing_row.addWidget(self._backing_checkbox)
        backing_row.addWidget(self._backing_color_btn)

        self._fill_combo = QComboBox(self)
        self._fill_combo.addItem(self.tr("Contour Fill (Satin-like)"), "contour_fill")
        self._fill_combo.addItem(self.tr("Auto Fill (Tatami)"), "auto_fill")

        self._spacing_spin = QDoubleSpinBox(self)
        self._spacing_spin.setRange(0.15, 0.80)
        self._spacing_spin.setDecimals(2)
        self._spacing_spin.setSingleStep(0.05)
        self._spacing_spin.setValue(0.25)
        self._spacing_spin.setSuffix(" mm")

        self._stop_checkbox = QCheckBox(
            self.tr("Insert machine Stop for appliqué / iron-on placement"), self
        )
        self._stop_checkbox.setChecked(False)

        self._summary_label = QLabel(self)
        self._summary_label.setStyleSheet("color: palette(placeholder-text);")

        form = QFormLayout()
        form.addRow(self.tr("Margin:"), self._margin_spin)
        form.addRow(self.tr("Border Thickness:"), self._thickness_spin)
        form.addRow("", self._rounded_checkbox)
        form.addRow(self.tr("Border Color:"), self._border_color_btn)
        form.addRow(self.tr("Patch Backing:"), backing_row)
        form.addRow(self.tr("Border Fill:"), self._fill_combo)
        form.addRow(self.tr("Row Spacing:"), self._spacing_spin)
        form.addRow("", self._stop_checkbox)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText(self.tr("Add Patch Border"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        right_col = QVBoxLayout()
        right_col.addLayout(form)
        right_col.addWidget(self._summary_label)
        right_col.addStretch(1)

        top_row = QHBoxLayout()
        top_row.addWidget(self._preview, 1)
        top_row.addLayout(right_col, 1)

        root = QVBoxLayout(self)
        root.addLayout(top_row, 1)
        root.addWidget(buttons)

        self._sync_color_buttons()
        self._refresh_preview()

    def border_options(self) -> PatchBorderOptions:
        """Returns the immutable ``PatchBorderOptions`` reflecting current controls."""
        fill_method = str(self._fill_combo.currentData() or "contour_fill")
        return PatchBorderOptions(
            margin_px=self._margin_spin.value(),
            thickness_px=self._thickness_spin.value(),
            border_color=self._border_color.name(),
            backing_color=(
                self._backing_color.name() if self._backing_checkbox.isChecked() else None
            ),
            fill_method=fill_method,
            row_spacing_mm=self._spacing_spin.value(),
            rounded_corners=self._rounded_checkbox.isChecked(),
            add_placement_stop=self._stop_checkbox.isChecked(),
        )

    def _sync_color_buttons(self) -> None:
        for btn, color in (
            (self._border_color_btn, self._border_color),
            (self._backing_color_btn, self._backing_color),
        ):
            btn.setText(color.name().upper())
            btn.setStyleSheet(
                f"background-color: {color.name()}; color: {contrast_text_color(color)};"
            )

    @Slot()
    def _on_pick_border_color(self) -> None:
        chosen = QColorDialog.getColor(self._border_color, self, self.tr("Patch Border Color"))
        if chosen.isValid():
            self._border_color = chosen
            self._sync_color_buttons()
            self._refresh_preview()

    @Slot()
    def _on_pick_backing_color(self) -> None:
        chosen = QColorDialog.getColor(self._backing_color, self, self.tr("Patch Backing Color"))
        if chosen.isValid():
            self._backing_color = chosen
            self._sync_color_buttons()
            self._refresh_preview()

    @Slot(bool)
    def _on_backing_toggled(self, checked: bool) -> None:
        self._backing_color_btn.setEnabled(checked)
        self._refresh_preview()

    @Slot()
    def _refresh_preview(self) -> None:
        opts = self.border_options()
        border_img, pad = build_patch_border_image(self._source_layer.image, opts)
        self._preview.set_border_preview(border_img, pad)
        if not border_img.isNull():
            px_w = self._source_layer.pixel_size.width()
            px_h = self._source_layer.pixel_size.height()
            self._summary_label.setText(
                self.tr("Patch size: {} × {} px ({:.1f} × {:.1f} mm)").format(
                    border_img.width(),
                    border_img.height(),
                    border_img.width() * px_w,
                    border_img.height() * px_h,
                )
            )
        else:
            self._summary_label.setText(self.tr("No opaque pixels found in layer."))
