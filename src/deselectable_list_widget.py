# Pixem
# Copyright 2025 Ricardo Quesada

"""Custom ``QListWidget`` allowing single-selection click-to-deselect."""

from typing import override

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QListWidget, QWidget


class DeselectableListWidget(QListWidget):
    """``QListWidget`` that deselects an already-selected item on single click.

    Intended for ``SingleSelection`` mode while preserving double-click and
    drag-and-drop interactions via a short double-click-interval timer.
    """

    def __init__(self, parent: QWidget | None = None):
        """Initializes the instance.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._deselection_timer = QTimer(self)
        self._deselection_timer.setSingleShot(True)
        self._deselection_timer.timeout.connect(self._perform_deselection)

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        item = self.itemAt(event.position().toPoint())
        # Second press of a double-click on the same selected item should not be deselected;
        # clicking a different item cancels the pending deselection timer immediately.
        if self._deselection_timer.isActive():
            if item and item.isSelected():
                super().mousePressEvent(event)
                return
            self._deselection_timer.stop()

        if (
            self.selectionMode() == QListWidget.SelectionMode.SingleSelection
            and event.button() == Qt.MouseButton.LeftButton
        ):
            item = self.itemAt(event.position().toPoint())
            if item and item.isSelected():
                # Delay deselection until the double-click window expires so double-clicks
                # and drags still function normally.
                self._deselection_timer.start(QApplication.doubleClickInterval())
                super().mousePressEvent(event)
                return

        super().mousePressEvent(event)

    @override
    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self._deselection_timer.stop()
        super().mouseDoubleClickEvent(event)

    @override
    def startDrag(self, supportedActions: Qt.DropAction) -> None:
        self._deselection_timer.stop()
        super().startDrag(supportedActions)

    def _perform_deselection(self) -> None:
        self.setCurrentItem(None)
