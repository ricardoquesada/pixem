# Pixem
# Copyright 2025 - Ricardo Quesada

"""Dialog for selecting text, an 8-bit bitmap font, and a thread color."""

import logging
from typing import override

from PySide6.QtCore import QSize, Qt, Slot
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPaintEvent, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import image_utils

DEFAULT_SCALE_FACTOR = 5

logger = logging.getLogger(__name__)


def _create_checkerboard_brush(size: int = 8) -> QBrush:
    """Creates a neutral light/mid checkerboard brush for high-contrast previews.

    Args:
        size: Width and height in pixels of each checkerboard square.

    Returns:
        Tiled ``QBrush`` alternating light and mid-gray squares.
    """
    tile = QPixmap(size * 2, size * 2)
    light = QColor(224, 224, 224)
    dark = QColor(196, 196, 196)
    tile.fill(light)
    painter = QPainter(tile)
    painter.fillRect(size, 0, size, size, dark)
    painter.fillRect(0, size, size, size, dark)
    painter.end()
    return QBrush(tile)


class FontCanvas(QWidget):
    """Preview widget rendering scaled 8-bit bitmap text."""

    def __init__(self, parent: QWidget | None = None):
        """Initializes the instance.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._image: QImage | None = None
        self._checkerboard_brush = _create_checkerboard_brush()

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), self._checkerboard_brush)
        painter.scale(DEFAULT_SCALE_FACTOR, DEFAULT_SCALE_FACTOR)
        if self._image is not None:
            painter.drawImage(0, 0, self._image)
        painter.end()

    @override
    def sizeHint(self) -> QSize:
        if self._image is None:
            return QSize(40 * DEFAULT_SCALE_FACTOR, 8 * DEFAULT_SCALE_FACTOR)
        return QSize(
            self._image.width() * DEFAULT_SCALE_FACTOR + 2,
            self._image.height() * DEFAULT_SCALE_FACTOR + 2,
        )

    def set_image(self, image: QImage | None) -> None:
        """Sets the preview image and resizes the widget to match.

        Args:
            image: Rendered ``QImage`` preview, or None to clear.
        """
        self._image = image
        self.updateGeometry()
        self.setFixedSize(self.sizeHint())
        self.update()


class FontDialog(QDialog):
    """Modal dialog for configuring text, bitmap font, and color of a ``TextLayer``."""

    def __init__(
        self,
        text: str | None = None,
        font_name: str | None = None,
        color_name: str | None = None,
        parent: QWidget | None = None,
    ):
        """Initializes the instance.

        Args:
            text: Initial text string, or None for empty input.
            font_name: Initial bitmap font resource path, or None for default.
            color_name: Initial hex color string (e.g., ``"#RRGGBB"``), or None
                for black.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self.setWindowTitle(self.tr("Font Selection"))
        self._color = QColor(color_name) if color_name is not None else QColor(Qt.GlobalColor.black)
        self._setup_ui(text, font_name)
        if text is not None:
            self._regenerate_image()

    def _setup_ui(self, text: str | None, font_name: str | None) -> None:
        """Constructs widgets, layouts, and signal connections for the dialog."""
        self._canvas = FontCanvas()
        self._text_label = QLabel(self.tr("Text:"))
        self._text_edit = QLineEdit()
        if text is not None:
            self._text_edit.setText(text)
        self._text_edit.textChanged.connect(self._on_text_changed)

        self._font_label = QLabel(self.tr("Font:"))
        self._font_combo = QComboBox()
        font_items = (
            (self.tr("PETSCII (Commodore 8-bit)"), ":/fonts/petscii-charset.bin"),
            (self.tr("ATASCII (Atari 8-bit)"), ":/fonts/atascii-charset.bin"),
        )
        for label, resource_path in font_items:
            self._font_combo.addItem(label, resource_path)
            if font_name == resource_path:
                self._font_combo.setCurrentIndex(self._font_combo.count() - 1)
        self._font_combo.currentIndexChanged.connect(self._current_index_changed_combobox)

        self._color_button = QPushButton()
        self._color_button.clicked.connect(self._on_choose_color)
        self._color_label = QLabel(self.tr("Color:"))
        self._update_color_label()

        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self._ok_button = button_box.button(QDialogButtonBox.StandardButton.Ok)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)

        text_layout = QHBoxLayout()
        text_layout.addWidget(self._text_label)
        text_layout.addWidget(self._text_edit)

        font_layout = QHBoxLayout()
        font_layout.addWidget(self._font_label)
        font_layout.addWidget(self._font_combo)

        color_layout = QHBoxLayout()
        color_layout.addWidget(self._color_label)
        color_layout.addWidget(self._color_button)

        main_layout = QVBoxLayout()
        main_layout.addWidget(self._canvas)
        main_layout.addLayout(text_layout)
        main_layout.addLayout(font_layout)
        main_layout.addLayout(color_layout)
        main_layout.addWidget(button_box)
        self.setLayout(main_layout)
        self._update_ok_button_state()

    def _update_ok_button_state(self) -> None:
        if self._ok_button is not None:
            self._ok_button.setEnabled(bool(self._text_edit.text()))

    def _update_color_label(self) -> None:
        self._color_button.setText(self._color.name())
        self._color_button.setStyleSheet(
            f"background-color: {self._color.name()}; "
            f"color: {image_utils.contrast_text_color(self._color)};"
        )

    def _regenerate_image(self) -> None:
        image = image_utils.text_to_qimage(
            self._text_edit.text(), self._font_combo.currentData(), self._color.name()
        )
        self._canvas.set_image(image)

    @Slot()
    def _on_choose_color(self) -> None:
        color = QColorDialog.getColor(initial=self._color, parent=self)
        if color.isValid():
            self._color = color
            self._update_color_label()
            self._regenerate_image()

    @Slot(str)
    def _on_text_changed(self, _txt: str) -> None:
        self._update_ok_button_state()
        self._regenerate_image()

    @Slot()
    def _current_index_changed_combobox(self) -> None:
        self._regenerate_image()

    @override
    def accept(self) -> None:
        """Accepts the dialog only when non-empty text has been entered."""
        if not self._text_edit.text():
            return
        super().accept()

    def get_data(self) -> tuple[str, str, str]:
        """Returns the selected text, font resource path, and hex color name."""
        text = self._text_edit.text()
        font_name = self._font_combo.currentData(Qt.ItemDataRole.UserRole)
        color = self._color.name()
        return text, font_name, color


def main() -> None:
    """Runs ``FontDialog`` standalone for interactive testing."""
    logging.basicConfig(level=logging.INFO)
    QApplication([])
    dialog = FontDialog()
    if dialog.exec() == QDialog.DialogCode.Accepted:
        text, font_name, color_name = dialog.get_data()
        logger.info("Selected text=%r, font=%s, color=%s", text, font_name, color_name)


if __name__ == "__main__":
    main()
