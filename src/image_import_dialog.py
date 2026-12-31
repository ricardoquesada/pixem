# Pixem
# Copyright 2026 - Ricardo Quesada
"""Pre-import options dialog with live pixel-art preview and image preparation tools."""

from __future__ import annotations

import os.path
from typing import override

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from embroidery.threads import DEFAULT_THREAD_PALETTE_ID, list_thread_palettes
from image_prep import (
    ImagePrepOptions,
    detect_integer_pixel_scale,
    preprocess_import_image,
)
from image_utils import ImageStats, compute_image_stats, contrast_text_color, find_content_crop_rect
from viewport_zoom import create_checkerboard_brush

__all__ = ["ImageImportOptionsDialog"]

_PREVIEW_MIN_WIDTH = 340
_PREVIEW_MIN_HEIGHT = 220
_PREVIEW_PADDING_PX = 12

LARGE_IMAGE_MAX_DIMENSION: int = 128
LARGE_IMAGE_MAX_OPAQUE_PIXELS: int = 20_000
LARGE_IMAGE_MAX_UNIQUE_COLORS: int = 32


class _ImageCropPreviewWidget(QWidget):
    """Checkerboard-backed widget rendering a crisp preview with optional eyedropper."""

    color_picked = Signal(tuple)  # emits (r, g, b)

    def __init__(self, image: QImage, parent: QWidget | None = None):
        """Initializes the instance."""
        super().__init__(parent)
        self._image = image.copy()
        self._checker_brush = create_checkerboard_brush()
        self._eyedropper_active = False
        self._last_target_rect = QRect()
        self.setMinimumSize(QSize(_PREVIEW_MIN_WIDTH, _PREVIEW_MIN_HEIGHT))

    def set_image(self, image: QImage) -> None:
        """Replaces the displayed preview image and schedules a repaint."""
        self._image = image.copy()
        self.update()

    def set_eyedropper_active(self, active: bool) -> None:
        """Enables or disables click-to-pick fabric color mode on the preview."""
        self._eyedropper_active = bool(active)
        if self._eyedropper_active:
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.unsetCursor()

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            self._eyedropper_active
            and event.button() == Qt.MouseButton.LeftButton
            and not self._image.isNull()
            and self._last_target_rect.isValid()
            and self._last_target_rect.contains(event.position().toPoint())
        ):
            rel_x = event.position().x() - self._last_target_rect.x()
            rel_y = event.position().y() - self._last_target_rect.y()
            px = max(
                0,
                min(
                    self._image.width() - 1,
                    int(rel_x * self._image.width() / max(1, self._last_target_rect.width())),
                ),
            )
            py = max(
                0,
                min(
                    self._image.height() - 1,
                    int(rel_y * self._image.height() / max(1, self._last_target_rect.height())),
                ),
            )
            qcolor = self._image.pixelColor(px, py)
            if qcolor.alpha() > 0:
                self.color_picked.emit((qcolor.red(), qcolor.green(), qcolor.blue()))
            event.accept()
            return
        super().mousePressEvent(event)

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        try:
            frame_rect = self.rect().adjusted(1, 1, -2, -2)
            painter.fillRect(frame_rect, self._checker_brush)

            self._last_target_rect = QRect()
            if not self._image.isNull() and self._image.width() > 0 and self._image.height() > 0:
                avail_w = max(1, frame_rect.width() - 2 * _PREVIEW_PADDING_PX)
                avail_h = max(1, frame_rect.height() - 2 * _PREVIEW_PADDING_PX)
                scale = min(avail_w / self._image.width(), avail_h / self._image.height())
                draw_w = max(1, round(self._image.width() * scale))
                draw_h = max(1, round(self._image.height() * scale))
                draw_x = frame_rect.x() + (frame_rect.width() - draw_w) // 2
                draw_y = frame_rect.y() + (frame_rect.height() - draw_h) // 2
                target_rect = QRect(draw_x, draw_y, draw_w, draw_h)
                self._last_target_rect = target_rect

                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                painter.drawImage(target_rect, self._image)

                painter.setPen(QPen(QColor(60, 60, 60, 180), 1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(target_rect)

            painter.setPen(QPen(QColor(150, 150, 150), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(frame_rect)
        finally:
            painter.end()


class ImageImportOptionsDialog(QDialog):
    """Modal image import dialog with live preview, crop, downscale, quantize, and knock-out."""

    def __init__(
        self,
        image: QImage,
        filename: str = "",
        *,
        default_crop_to_content: bool = False,
        default_palette_id: str = DEFAULT_THREAD_PALETTE_ID,
        parent: QWidget | None = None,
    ):
        """Initializes the image import options dialog."""
        super().__init__(parent)
        self.setWindowTitle(self.tr("Import Image Options"))
        self.setMinimumWidth(480)

        self._original_image = image.copy()
        self._filename = filename
        self._default_palette_id = default_palette_id
        self._crop_rect = find_content_crop_rect(self._original_image)
        if self.has_croppable_border and self._crop_rect is not None:
            self._cropped_image = self._original_image.copy(self._crop_rect)
        else:
            self._cropped_image = self._original_image.copy()

        self._detected_scale = detect_integer_pixel_scale(self._original_image)
        self._knockout_rgb: tuple[int, int, int] | None = None

        self._original_stats = compute_image_stats(self._original_image)
        self._cropped_stats = (
            compute_image_stats(self._cropped_image)
            if self.has_croppable_border
            else self._original_stats
        )
        self._active_image: QImage = self._original_image.copy()
        self._active_stats: ImageStats = self._original_stats

        self._setup_ui(default_crop_to_content)

    def _setup_ui(self, default_crop_to_content: bool) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(8)

        preview_group = QGroupBox(self.tr("Preview"))
        preview_layout = QVBoxLayout(preview_group)
        self._preview_widget = _ImageCropPreviewWidget(self._original_image, preview_group)
        self._preview_widget.color_picked.connect(self._on_preview_color_picked)
        preview_layout.addWidget(self._preview_widget)
        root.addWidget(preview_group)

        details_group = QGroupBox(self.tr("Image Details"))
        details_layout = QFormLayout(details_group)

        if self._filename:
            file_label = QLabel(os.path.basename(self._filename), details_group)
            file_label.setToolTip(self._filename)
            details_layout.addRow(self.tr("File:"), file_label)

        orig_w = self._original_image.width()
        orig_h = self._original_image.height()
        self._original_size_label = QLabel(f"{orig_w} \u00d7 {orig_h} px", details_group)
        details_layout.addRow(self.tr("Original Size:"), self._original_size_label)

        self._import_size_label = QLabel(details_group)
        details_layout.addRow(self.tr("Import Size:"), self._import_size_label)

        self._colors_label = QLabel(details_group)
        details_layout.addRow(self.tr("Colors:"), self._colors_label)

        self._opaque_pixels_label = QLabel(details_group)
        details_layout.addRow(self.tr("Opaque Pixels:"), self._opaque_pixels_label)

        self._status_note_label = QLabel(
            self.tr("No outer borders detected to crop."), details_group
        )
        self._status_note_label.setStyleSheet("color: palette(placeholderText);")
        self._status_note_label.setVisible(not self.has_croppable_border)
        details_layout.addRow("", self._status_note_label)
        root.addWidget(details_group)

        self._large_image_warning_label = QLabel(self)
        self._large_image_warning_label.setWordWrap(True)
        self._large_image_warning_label.setStyleSheet(
            "QLabel {"
            "  background-color: rgba(245, 158, 11, 0.15);"
            "  border: 1px solid rgba(217, 119, 6, 0.65);"
            "  border-radius: 4px;"
            "  padding: 8px;"
            "}"
        )
        self._large_image_warning_label.setVisible(False)
        root.addWidget(self._large_image_warning_label)

        options_group = QGroupBox(self.tr("Import Settings"))
        options_form = QFormLayout(options_group)

        self._crop_checkbox = QCheckBox(self.tr("Crop to content"), options_group)
        self._crop_checkbox.setChecked(bool(default_crop_to_content))
        self._crop_checkbox.setToolTip(
            self.tr(
                "Automatically trims transparent margins or matching solid outer borders "
                "around the artwork."
            )
        )
        self._crop_checkbox.toggled.connect(lambda _checked=False: self._refresh_preview())
        options_form.addRow("", self._crop_checkbox)

        # Pixel Grid Downscale row
        downscale_row = QHBoxLayout()
        self._downscale_spinbox = QSpinBox(options_group)
        self._downscale_spinbox.setRange(1, 16)
        self._downscale_spinbox.setValue(1)
        self._downscale_spinbox.setSuffix("x")
        self._downscale_spinbox.setToolTip(
            self.tr("Downscale integer-upscaled pixel art cleanly back to its native grid.")
        )
        self._downscale_spinbox.valueChanged.connect(lambda _v=1: self._refresh_preview())
        downscale_row.addWidget(self._downscale_spinbox)

        self._apply_detected_scale_btn = QPushButton(
            self.tr("Use Detected {}x").format(self._detected_scale), options_group
        )
        self._apply_detected_scale_btn.setVisible(self._detected_scale > 1)
        self._apply_detected_scale_btn.clicked.connect(
            lambda _checked=False: self._downscale_spinbox.setValue(self._detected_scale)
        )
        downscale_row.addWidget(self._apply_detected_scale_btn)
        downscale_row.addStretch(1)
        options_form.addRow(self.tr("Pixel Downscale:"), downscale_row)

        # Color Quantization & Thread Palette Snap row
        quantize_row = QHBoxLayout()
        self._reduce_colors_checkbox = QCheckBox(self.tr("Limit to"), options_group)
        self._reduce_colors_checkbox.toggled.connect(self._on_quantize_toggled)
        quantize_row.addWidget(self._reduce_colors_checkbox)

        self._max_colors_spinbox = QSpinBox(options_group)
        self._max_colors_spinbox.setRange(2, 64)
        self._max_colors_spinbox.setValue(12)
        self._max_colors_spinbox.setSuffix(self.tr(" colors"))
        self._max_colors_spinbox.setEnabled(False)
        self._max_colors_spinbox.valueChanged.connect(lambda _v=12: self._refresh_preview())
        quantize_row.addWidget(self._max_colors_spinbox)

        self._snap_palette_combo = QComboBox(options_group)
        self._snap_palette_combo.addItem(self.tr("No Palette Snap"), "")
        for info in list_thread_palettes():
            self._snap_palette_combo.addItem(
                f"{info.display_name} ({info.color_count})", info.palette_id
            )
        self._snap_palette_combo.currentIndexChanged.connect(lambda _i=0: self._refresh_preview())
        quantize_row.addWidget(self._snap_palette_combo, 1)
        options_form.addRow(self.tr("Color Reduction:"), quantize_row)

        # Ignore Specks row
        self._specks_spinbox = QSpinBox(options_group)
        self._specks_spinbox.setRange(0, 25)
        self._specks_spinbox.setValue(0)
        self._specks_spinbox.setSpecialValueText(self.tr("Off"))
        self._specks_spinbox.setSuffix(self.tr(" px"))
        self._specks_spinbox.setToolTip(
            self.tr(
                "Absorb isolated pixel islands up to this size into their surrounding neighbor "
                "color to reduce thread trims."
            )
        )
        self._specks_spinbox.valueChanged.connect(lambda _v=0: self._refresh_preview())
        options_form.addRow(self.tr("Ignore Specks:"), self._specks_spinbox)

        # Fabric Color Knock-Out row
        knockout_row = QHBoxLayout()
        self._knockout_color_btn = QPushButton(self.tr("None"), options_group)
        self._knockout_color_btn.setMinimumWidth(84)
        self._knockout_color_btn.clicked.connect(self._on_choose_knockout_color)
        knockout_row.addWidget(self._knockout_color_btn)

        self._knockout_pick_btn = QPushButton(self.tr("Pick"), options_group)
        self._knockout_pick_btn.setCheckable(True)
        self._knockout_pick_btn.setToolTip(
            self.tr("Click a color in the preview to leave that fabric color unsewn.")
        )
        self._knockout_pick_btn.toggled.connect(self._preview_widget.set_eyedropper_active)
        knockout_row.addWidget(self._knockout_pick_btn)

        self._knockout_clear_btn = QPushButton(self.tr("Clear"), options_group)
        self._knockout_clear_btn.setEnabled(False)
        self._knockout_clear_btn.clicked.connect(self._on_clear_knockout_color)
        knockout_row.addWidget(self._knockout_clear_btn)

        self._knockout_tolerance_spinbox = QSpinBox(options_group)
        self._knockout_tolerance_spinbox.setRange(0, 120)
        self._knockout_tolerance_spinbox.setValue(24)
        self._knockout_tolerance_spinbox.setPrefix(self.tr("Tolerance: "))
        self._knockout_tolerance_spinbox.setToolTip(
            self.tr(
                "RGB color distance tolerance for matching similar fabric shades "
                "(0 matches only the exact picked color)."
            )
        )
        self._knockout_tolerance_spinbox.setEnabled(False)
        self._knockout_tolerance_spinbox.valueChanged.connect(lambda _v=24: self._refresh_preview())
        knockout_row.addWidget(self._knockout_tolerance_spinbox)
        knockout_row.addStretch(1)
        options_form.addRow(self.tr("Fabric Knock-Out:"), knockout_row)

        root.addWidget(options_group)

        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self._ok_button: QPushButton | None = button_box.button(QDialogButtonBox.StandardButton.Ok)
        if self._ok_button is not None:
            self._ok_button.setText(self.tr("Import"))
            self._ok_button.setDefault(True)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        root.addWidget(button_box)

        self._refresh_preview()

    def _on_quantize_toggled(self, checked: bool) -> None:
        self._max_colors_spinbox.setEnabled(checked)
        self._refresh_preview()

    def _on_choose_knockout_color(self) -> None:
        initial = (
            QColor(*self._knockout_rgb) if self._knockout_rgb is not None else QColor("#ffffff")
        )
        chosen = QColorDialog.getColor(
            initial, self, self.tr("Choose Fabric Color to Leave Unsewn")
        )
        if chosen.isValid():
            self.set_knockout_rgb((chosen.red(), chosen.green(), chosen.blue()))

    def _on_preview_color_picked(self, rgb: tuple[int, int, int]) -> None:
        self._knockout_pick_btn.setChecked(False)
        self.set_knockout_rgb(rgb)

    def _on_clear_knockout_color(self) -> None:
        self._knockout_pick_btn.setChecked(False)
        self.set_knockout_rgb(None)

    def set_knockout_rgb(self, rgb: tuple[int, int, int] | None) -> None:
        """Sets or clears the fabric knock-out RGB color and refreshes the preview."""
        self._knockout_rgb = rgb
        if rgb is None:
            self._knockout_color_btn.setText(self.tr("None"))
            self._knockout_color_btn.setStyleSheet("")
            self._knockout_clear_btn.setEnabled(False)
            self._knockout_tolerance_spinbox.setEnabled(False)
        else:
            qcolor = QColor(*rgb)
            self._knockout_color_btn.setText(qcolor.name())
            self._knockout_color_btn.setStyleSheet(
                f"background-color: {qcolor.name()}; color: {contrast_text_color(qcolor)};"
            )
            self._knockout_clear_btn.setEnabled(True)
            self._knockout_tolerance_spinbox.setEnabled(True)
        self._refresh_preview()

    def prep_options(self) -> ImagePrepOptions:
        """Returns the current ``ImagePrepOptions`` snapshot."""
        palette_data = self._snap_palette_combo.currentData()
        snap_palette_id = palette_data if isinstance(palette_data, str) and palette_data else None
        return ImagePrepOptions(
            crop_to_content=self.crop_to_content,
            downscale_factor=self._downscale_spinbox.value(),
            knockout_rgb=self._knockout_rgb,
            knockout_tolerance=self._knockout_tolerance_spinbox.value(),
            max_colors=(
                self._max_colors_spinbox.value()
                if self._reduce_colors_checkbox.isChecked()
                else None
            ),
            snap_palette_id=snap_palette_id,
            ignore_specks=self._specks_spinbox.value(),
        )

    def _has_extra_prep_active(self, opts: ImagePrepOptions) -> bool:
        return (
            opts.downscale_factor > 1
            or opts.knockout_rgb is not None
            or opts.max_colors is not None
            or opts.snap_palette_id is not None
            or opts.ignore_specks > 0
        )

    def _refresh_preview(self) -> None:
        """Recomputes the preprocessed preview image, size readout, and warnings."""
        opts = self.prep_options()
        orig_w = self._original_image.width()
        orig_h = self._original_image.height()

        if not self._has_extra_prep_active(opts):
            if self.has_croppable_border and self.crop_to_content:
                self._active_image = self._cropped_image
                self._active_stats = self._cropped_stats
            else:
                self._active_image = self._original_image
                self._active_stats = self._original_stats
        else:
            self._active_image = preprocess_import_image(self._original_image, opts)
            self._active_stats = compute_image_stats(self._active_image)

        self._preview_widget.set_image(self._active_image)

        act_w = self._active_image.width()
        act_h = self._active_image.height()
        if not self._has_extra_prep_active(opts) and self.has_croppable_border and self._crop_rect:
            crop_w = self._crop_rect.width()
            crop_h = self._crop_rect.height()
            if self.crop_to_content:
                self._import_size_label.setText(
                    self.tr("{} \u00d7 {} px (trimmed {} \u00d7 {} px)").format(
                        crop_w, crop_h, orig_w - crop_w, orig_h - crop_h
                    )
                )
            else:
                self._import_size_label.setText(
                    self.tr("{} \u00d7 {} px (can trim to {} \u00d7 {} px)").format(
                        orig_w, orig_h, crop_w, crop_h
                    )
                )
        else:
            self._import_size_label.setText(f"{act_w} \u00d7 {act_h} px")

        stats = self._active_stats
        color_text = (
            f"{stats.unique_color_count:,}+"
            if stats.color_count_capped
            else f"{stats.unique_color_count:,}"
        )
        self._colors_label.setText(color_text)
        self._opaque_pixels_label.setText(f"{stats.opaque_pixel_count:,}")

        is_large = self.is_large_image
        if is_large:
            self._large_image_warning_label.setText(
                self.tr(
                    "Warning: This image ({} \u00d7 {} px, {} colors, {} opaque pixels) is large "
                    "for pixel-art stitch routing and may take a long time to analyze. "
                    "Try Pixel Downscale, Color Reduction, or Ignore Specks below."
                ).format(act_w, act_h, color_text, f"{stats.opaque_pixel_count:,}")
            )
        self._large_image_warning_label.setVisible(is_large)

    @property
    def active_image_stats(self) -> ImageStats:
        """Pixel and color statistics for the currently selected import image."""
        return self._active_stats

    @property
    def is_large_image(self) -> bool:
        """True when the active image exceeds recommended size or color thresholds."""
        stats = self._active_stats
        return (
            self._active_image.width() > LARGE_IMAGE_MAX_DIMENSION
            or self._active_image.height() > LARGE_IMAGE_MAX_DIMENSION
            or stats.opaque_pixel_count > LARGE_IMAGE_MAX_OPAQUE_PIXELS
            or stats.color_count_capped
            or stats.unique_color_count > LARGE_IMAGE_MAX_UNIQUE_COLORS
        )

    @property
    def crop_to_content(self) -> bool:
        """Whether the ``Crop to content`` option is currently checked."""
        return self._crop_checkbox.isChecked()

    @property
    def crop_rect(self) -> QRect | None:
        """Detected content bounding rectangle, or None if image is uniform/empty."""
        return QRect(self._crop_rect) if self._crop_rect is not None else None

    @property
    def has_croppable_border(self) -> bool:
        """True when a smaller non-empty content rectangle was detected."""
        return self._crop_rect is not None and self._crop_rect != self._original_image.rect()

    def result_image(self) -> QImage:
        """Returns a copy of the final preprocessed image."""
        return self._active_image.copy()
