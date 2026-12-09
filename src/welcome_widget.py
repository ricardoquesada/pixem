# Pixem
# Copyright 2026 - Ricardo Quesada
"""Empty-state welcome widget displayed when no project tab is open."""

import os.path
from collections import Counter
from collections.abc import Sequence

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

MAX_WELCOME_RECENT_FILES = 8


def format_recent_file_entries(recent_files: Sequence[str]) -> list[tuple[str, str]]:
    """Formats recent file paths into disambiguated ``(label, full_path)`` pairs.

    Args:
        recent_files: Ordered sequence of filesystem paths.

    Returns:
        List of ``(display_label, full_path)`` tuples where duplicate basenames
        include their parent directory name (or full directory when needed).
    """
    basename_counts = Counter(os.path.basename(f) for f in recent_files)
    parent_counts = Counter(
        (os.path.basename(f), os.path.basename(os.path.dirname(f))) for f in recent_files
    )
    entries: list[tuple[str, str]] = []
    for file_name in recent_files:
        basename = os.path.basename(file_name)
        if basename_counts[basename] > 1:
            parent_dir = os.path.dirname(file_name)
            parent_name = os.path.basename(parent_dir)
            if parent_name and parent_counts[(basename, parent_name)] == 1:
                suffix = parent_name
            else:
                suffix = parent_dir
            label = f"{basename} — {suffix}" if suffix else basename
        else:
            label = basename
        entries.append((label, file_name))
    return entries


class WelcomeWidget(QWidget):
    """Centered empty-state start card shown when no document tabs are open."""

    new_project_requested = Signal()
    open_file_requested = Signal()
    recent_file_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        """Initializes the instance.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self.setObjectName("welcome_widget")

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(32, 32, 32, 32)
        outer_layout.addStretch(1)

        card_row = QHBoxLayout()
        card_row.addStretch(1)

        card = QFrame(self)
        card.setObjectName("welcome_card")
        card.setMaximumWidth(480)
        card.setMinimumWidth(360)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(24, 24, 24, 24)
        card_layout.setSpacing(12)

        icon_label = QLabel(card)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = QPixmap(":/icons/pixem.png")
        if not pixmap.isNull():
            icon_label.setPixmap(
                pixmap.scaled(
                    64,
                    64,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        card_layout.addWidget(icon_label)

        title_label = QLabel(self.tr("Pixem"), card)
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_font = QFont(title_label.font())
        title_font.setPointSize(20)
        title_font.setBold(True)
        title_label.setFont(title_font)
        card_layout.addWidget(title_label)

        subtitle_label = QLabel(
            self.tr("Drop a PNG or .pixemproj file anywhere in this window to begin"),
            card,
        )
        subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle_label.setWordWrap(True)
        card_layout.addWidget(subtitle_label)

        buttons_row = QHBoxLayout()
        buttons_row.setSpacing(10)

        self._new_button = QPushButton(self.tr("New Project (Ctrl+N)"), card)
        self._new_button.clicked.connect(self.new_project_requested.emit)
        buttons_row.addWidget(self._new_button)

        self._open_button = QPushButton(self.tr("Open Image or Project... (Ctrl+O)"), card)
        self._open_button.clicked.connect(self.open_file_requested.emit)
        buttons_row.addWidget(self._open_button)

        card_layout.addLayout(buttons_row)

        self._recent_header = QLabel(self.tr("Recent Projects"), card)
        recent_font = QFont(self._recent_header.font())
        recent_font.setBold(True)
        self._recent_header.setFont(recent_font)
        card_layout.addWidget(self._recent_header)

        self._recent_list = QListWidget(card)
        self._recent_list.setObjectName("welcome_recent_list")
        self._recent_list.setMaximumHeight(200)
        self._recent_list.itemClicked.connect(self._on_recent_item_triggered)
        self._recent_list.itemDoubleClicked.connect(self._on_recent_item_triggered)
        card_layout.addWidget(self._recent_list)

        card_row.addWidget(card)
        card_row.addStretch(1)
        outer_layout.addLayout(card_row)
        outer_layout.addStretch(1)

        self.set_recent_files(())

    def set_recent_files(self, recent_files: Sequence[str]) -> None:
        """Populates the recent projects list and hides it when empty.

        Args:
            recent_files: Ordered sequence of recent project/image file paths.
        """
        self._recent_list.clear()
        capped = list(recent_files[:MAX_WELCOME_RECENT_FILES])
        for label, full_path in format_recent_file_entries(capped):
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, full_path)
            item.setToolTip(full_path)
            self._recent_list.addItem(item)

        has_recent = self._recent_list.count() > 0
        self._recent_header.setVisible(has_recent)
        self._recent_list.setVisible(has_recent)

    @Slot(QListWidgetItem)
    def _on_recent_item_triggered(self, item: QListWidgetItem | None) -> None:
        if item is None:
            return
        file_path = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(file_path, str) and file_path:
            self.recent_file_selected.emit(file_path)
