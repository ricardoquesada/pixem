# Pixem
# Copyright 2026 - Ricardo Quesada
"""Pre-import options dialog with live pixel-art preview for image imports."""

import os.path
from typing import override

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from image_utils import ImageStats, compute_image_stats, find_content_crop_rect
from viewport_zoom import create_checkerboard_brush

__all__ = ["ImageImportOptionsDialog"]

_PREVIEW_MIN_WIDTH = 320
_PREVIEW_MIN_HEIGHT = 220
_PREVIEW_PADDING_PX = 12

LARGE_IMAGE_MAX_DIMENSION: int = 128
LARGE_IMAGE_MAX_OPAQUE_PIXELS: int = 20_000
LARGE_IMAGE_MAX_UNIQUE_COLORS: int = 32


class _ImageCropPreviewWidget(QWidget):
    """Checkerboard-backed widget rendering a pixel-crisp preview of an imported image."""

    def __init__(self, image: QImage, parent: QWidget | None = None):
        """Initializes the instance.

        Args:
            image: Initial ``QImage`` to preview.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._image = image.copy()
        self._checker_brush = create_checkerboard_brush()
        self.setMinimumSize(QSize(_PREVIEW_MIN_WIDTH, _PREVIEW_MIN_HEIGHT))

    def set_image(self, image: QImage) -> None:
        """Replaces the displayed preview image and schedules a repaint."""
        self._image = image.copy()
        self.update()

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        try:
            frame_rect = self.rect().adjusted(1, 1, -2, -2)
            painter.fillRect(frame_rect, self._checker_brush)

            if not self._image.isNull() and self._image.width() > 0 and self._image.height() > 0:
                avail_w = max(1, frame_rect.width() - 2 * _PREVIEW_PADDING_PX)
                avail_h = max(1, frame_rect.height() - 2 * _PREVIEW_PADDING_PX)
                scale = min(avail_w / self._image.width(), avail_h / self._image.height())
                draw_w = max(1, round(self._image.width() * scale))
                draw_h = max(1, round(self._image.height() * scale))
                draw_x = frame_rect.x() + (frame_rect.width() - draw_w) // 2
                draw_y = frame_rect.y() + (frame_rect.height() - draw_h) // 2
                target_rect = QRect(draw_x, draw_y, draw_w, draw_h)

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
    """Modal image import dialog offering GIMP-style Crop to Content preview and toggle."""

    def __init__(
        self,
        image: QImage,
        filename: str = "",
        *,
        default_crop_to_content: bool = False,
        parent: QWidget | None = None,
    ):
        """Initializes the image import options dialog.

        Args:
            image: Source raster ``QImage`` being imported.
            filename: Optional filesystem path shown in image details.
            default_crop_to_content: Initial state of the ``Crop to content`` checkbox.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self.setWindowTitle(self.tr("Import Image Options"))
        self.setMinimumWidth(420)

        self._original_image = image.copy()
        self._filename = filename
        self._crop_rect = find_content_crop_rect(self._original_image)
        if self.has_croppable_border and self._crop_rect is not None:
            self._cropped_image = self._original_image.copy(self._crop_rect)
        else:
            self._cropped_image = self._original_image.copy()

        self._original_stats = compute_image_stats(self._original_image)
        if self.has_croppable_border:
            self._cropped_stats = compute_image_stats(self._cropped_image)
        else:
            self._cropped_stats = self._original_stats

        self._setup_ui(default_crop_to_content)

    def _setup_ui(self, default_crop_to_content: bool) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(10)

        preview_group = QGroupBox(self.tr("Preview"))
        preview_layout = QVBoxLayout(preview_group)
        self._preview_widget = _ImageCropPreviewWidget(self._original_image, preview_group)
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
        options_layout = QVBoxLayout(options_group)
        self._crop_checkbox = QCheckBox(self.tr("Crop to content"), options_group)
        self._crop_checkbox.setChecked(bool(default_crop_to_content))
        self._crop_checkbox.setToolTip(
            self.tr(
                "Automatically trims transparent margins or matching solid outer borders "
                "around the artwork (similar to GIMP's Crop to Content)."
            )
        )
        self._crop_checkbox.toggled.connect(lambda _checked=False: self._refresh_preview())
        options_layout.addWidget(self._crop_checkbox)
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

    def _refresh_preview(self) -> None:
        """Updates the preview image and size readout for the current crop setting."""
        orig_w = self._original_image.width()
        orig_h = self._original_image.height()
        if self.has_croppable_border and self._crop_rect is not None:
            crop_w = self._crop_rect.width()
            crop_h = self._crop_rect.height()
            if self.crop_to_content:
                self._preview_widget.set_image(self._cropped_image)
                self._import_size_label.setText(
                    self.tr("{} \u00d7 {} px (trimmed {} \u00d7 {} px)").format(
                        crop_w,
                        crop_h,
                        orig_w - crop_w,
                        orig_h - crop_h,
                    )
                )
            else:
                self._preview_widget.set_image(self._original_image)
                self._import_size_label.setText(
                    self.tr("{} \u00d7 {} px (can trim to {} \u00d7 {} px)").format(
                        orig_w,
                        orig_h,
                        crop_w,
                        crop_h,
                    )
                )
        else:
            self._preview_widget.set_image(self._original_image)
            self._import_size_label.setText(f"{orig_w} \u00d7 {orig_h} px")

        stats = self.active_image_stats
        color_text = (
            f"{stats.unique_color_count:,}+"
            if stats.color_count_capped
            else f"{stats.unique_color_count:,}"
        )
        self._colors_label.setText(color_text)
        self._opaque_pixels_label.setText(f"{stats.opaque_pixel_count:,}")

        is_large = self.is_large_image
        if is_large:
            active_img = (
                self._cropped_image
                if self.crop_to_content and self.has_croppable_border
                else self._original_image
            )
            self._large_image_warning_label.setText(
                self.tr(
                    "Warning: This image ({} \u00d7 {} px, {} colors, {} opaque pixels) is large "
                    "for pixel-art stitch routing and may take a long time to analyze. "
                    "Consider resizing or reducing colors first, or cancel while importing if needed."
                ).format(
                    active_img.width(),
                    active_img.height(),
                    color_text,
                    f"{stats.opaque_pixel_count:,}",
                )
            )
        self._large_image_warning_label.setVisible(is_large)

    @property
    def active_image_stats(self) -> ImageStats:
        """Pixel and color statistics for the currently selected import image."""
        if self.crop_to_content and self.has_croppable_border:
            return self._cropped_stats
        return self._original_stats

    @property
    def is_large_image(self) -> bool:
        """True when the active image exceeds recommended size or color thresholds."""
        active_img = (
            self._cropped_image
            if self.crop_to_content and self.has_croppable_border
            else self._original_image
        )
        stats = self.active_image_stats
        return (
            active_img.width() > LARGE_IMAGE_MAX_DIMENSION
            or active_img.height() > LARGE_IMAGE_MAX_DIMENSION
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
        """Returns a copy of the final image according to ``crop_to_content``."""
        if self.crop_to_content and self.has_croppable_border:
            return self._cropped_image.copy()
        return self._original_image.copy()
