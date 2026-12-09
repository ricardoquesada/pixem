# Pixem
# Copyright 2026 - Ricardo Quesada
"""Keyboard shortcuts cheat-sheet dialog."""

from dataclasses import dataclass

from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)


@dataclass(frozen=True)
class ShortcutEntry:
    """Single keyboard or mouse shortcut binding entry.

    Attributes:
        shortcut: Human-readable key/mouse combination string.
        action: Concise description of the bound command or interaction.
    """

    shortcut: str
    action: str


@dataclass(frozen=True)
class ShortcutSection:
    """Logical group of related keyboard and mouse shortcuts.

    Attributes:
        title: Section heading displayed in the cheat-sheet tree.
        entries: Ordered immutable tuple of ``ShortcutEntry`` items.
    """

    title: str
    entries: tuple[ShortcutEntry, ...]


SHORTCUT_SECTIONS: tuple[ShortcutSection, ...] = (
    ShortcutSection(
        title="File & Project",
        entries=(
            ShortcutEntry("Ctrl+N", "New Project"),
            ShortcutEntry("Ctrl+O", "Open Image or Project"),
            ShortcutEntry("Ctrl+S", "Save Project"),
            ShortcutEntry("Ctrl+Shift+S", "Save Project As..."),
            ShortcutEntry("Ctrl+W", "Close Project"),
            ShortcutEntry("Ctrl+E", "Export Embroidery..."),
            ShortcutEntry("Ctrl+Shift+E", "Export Embroidery As..."),
            ShortcutEntry("Ctrl+P", "Print / Report..."),
            ShortcutEntry("Ctrl+Shift+D", "Document Properties"),
            ShortcutEntry("Ctrl+Q", "Exit"),
        ),
    ),
    ShortcutSection(
        title="View & Navigation",
        entries=(
            ShortcutEntry("Ctrl+1", "Pixel View"),
            ShortcutEntry("Ctrl+2", "Realistic Stitch View"),
            ShortcutEntry("Ctrl+3", "Technical Stitch View"),
            ShortcutEntry("`", "Hold Quick Peek Pixel View"),
            ShortcutEntry("Ctrl+J", "Show Jump Stitches"),
            ShortcutEntry("Ctrl+U", "Show Faint Pixel Underlay"),
            ShortcutEntry("Ctrl+G", "Show Grid"),
            ShortcutEntry("Ctrl+R", "Show Rulers"),
            ShortcutEntry("Ctrl+0", "Reset Zoom (1:1)"),
            ShortcutEntry("Ctrl+9", "Zoom to Fit"),
            ShortcutEntry("+ / -", "Zoom In / Zoom Out"),
            ShortcutEntry("Space+Drag / Middle-Drag", "Pan Canvas"),
        ),
    ),
    ShortcutSection(
        title="Layers & Partitions",
        entries=(
            ShortcutEntry("Ctrl+I", "Add Image Layer"),
            ShortcutEntry("Ctrl+T", "Add Text Layer"),
            ShortcutEntry("Ctrl+D", "Duplicate Layer"),
            ShortcutEntry("Delete / Backspace", "Delete Selected Layer or Partition"),
            ShortcutEntry("Arrows", "Nudge Selected Layer 0.5 mm"),
            ShortcutEntry("Shift+Arrows", "Nudge Selected Layer 5 mm"),
            ShortcutEntry("H", "Flip Layer Horizontal"),
            ShortcutEntry("V", "Flip Layer Vertical"),
            ShortcutEntry("Shift+Drag", "Snap Rotation 15° / Toggle Aspect Lock"),
            ShortcutEntry("Esc", "Cancel Active Drag / Scale / Rotate"),
            ShortcutEntry("Ctrl+Shift+H", "Fit Layer to Hoop"),
            ShortcutEntry("Ctrl+Alt+P", "Edit Selected Partition"),
            ShortcutEntry("Ctrl+Shift+O", "Optimize All Partitions"),
        ),
    ),
    ShortcutSection(
        title="Stitch Simulator",
        entries=(
            ShortcutEntry("Ctrl+Shift+P", "Toggle Stitch Simulator"),
            ShortcutEntry("K", "Play / Pause Stitch Simulation"),
            ShortcutEntry("J", "Slower Playback"),
            ShortcutEntry("L", "Faster Playback"),
            ShortcutEntry(", / .", "Step Backward / Forward 1 Stitch"),
            ShortcutEntry("< / >", "Step Backward / Forward 10 Stitches"),
            ShortcutEntry("[ / ]", "Previous / Next Color Stop"),
        ),
    ),
    ShortcutSection(
        title="Pixel & Partition Editors",
        entries=(
            ShortcutEntry("P", "Pencil / Paint Pixels"),
            ShortcutEntry("E", "Eraser"),
            ShortcutEntry("I", "Eyedropper"),
            ShortcutEntry("G", "Flood Fill"),
            ShortcutEntry("R", "Replace Color"),
            ShortcutEntry("A", "Auto Path"),
            ShortcutEntry("M", "Manual Path"),
            ShortcutEntry("S", "Select"),
            ShortcutEntry("O", "Optimize Route"),
            ShortcutEntry("0 / Ctrl+0", "Reset Zoom"),
            ShortcutEntry("Ctrl+9", "Zoom to Fit"),
            ShortcutEntry("Enter / Double-Click", "Finish Manual Path"),
            ShortcutEntry("Right-Click", "Eyedropper / Undo Vertex / Remove"),
        ),
    ),
)


class ShortcutsDialog(QDialog):
    """Searchable modal dialog presenting Pixem's keyboard and mouse shortcuts."""

    def __init__(self, parent: QWidget | None = None):
        """Initializes the instance.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self.setWindowTitle(self.tr("Keyboard Shortcuts"))
        self.resize(560, 520)

        self._search_edit = QLineEdit(self)
        self._search_edit.setPlaceholderText(self.tr("Filter shortcuts or actions..."))
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.textChanged.connect(self._on_filter_changed)

        self._tree = QTreeWidget(self)
        self._tree.setColumnCount(2)
        self._tree.setHeaderLabels([self.tr("Shortcut"), self.tr("Action")])
        self._tree.setRootIsDecorated(True)
        self._tree.setAlternatingRowColors(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        header = self._tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

        self._populate_tree()

        button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        button_box.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self._search_edit)
        layout.addWidget(self._tree)
        layout.addWidget(button_box)

    def _populate_tree(self) -> None:
        section_font = QFont(self._tree.font())
        section_font.setBold(True)
        shortcut_font = QFont(self._tree.font())
        shortcut_font.setBold(True)

        for section in SHORTCUT_SECTIONS:
            section_item = QTreeWidgetItem(self._tree, [self.tr(section.title), ""])
            section_item.setFont(0, section_font)
            section_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            section_item.setFirstColumnSpanned(True)

            for entry in section.entries:
                child = QTreeWidgetItem(
                    section_item,
                    [entry.shortcut, self.tr(entry.action)],
                )
                child.setFont(0, shortcut_font)
                child.setFlags(Qt.ItemFlag.ItemIsEnabled)

            section_item.setExpanded(True)

    @Slot(str)
    def _on_filter_changed(self, text: str) -> None:
        query = text.strip().casefold()
        for i in range(self._tree.topLevelItemCount()):
            section_item = self._tree.topLevelItem(i)
            section_title = section_item.text(0).casefold()
            section_matches = bool(query) and query in section_title
            visible_children = 0

            for j in range(section_item.childCount()):
                child = section_item.child(j)
                matches = (
                    not query
                    or section_matches
                    or query in child.text(0).casefold()
                    or query in child.text(1).casefold()
                )
                child.setHidden(not matches)
                if matches:
                    visible_children += 1

            section_item.setHidden(visible_children == 0)
            if visible_children > 0:
                section_item.setExpanded(True)
