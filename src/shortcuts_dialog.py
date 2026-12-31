# Pixem
# Copyright 2026 - Ricardo Quesada
"""Keyboard shortcuts cheat-sheet dialog."""

from dataclasses import dataclass

from PySide6.QtCore import QT_TRANSLATE_NOOP, QCoreApplication, Qt, Slot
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
        title=QT_TRANSLATE_NOOP("ShortcutsDialog", "File & Project"),
        entries=(
            ShortcutEntry("Ctrl+N", QT_TRANSLATE_NOOP("ShortcutsDialog", "New Project")),
            ShortcutEntry("Ctrl+O", QT_TRANSLATE_NOOP("ShortcutsDialog", "Open Image or Project")),
            ShortcutEntry("Ctrl+S", QT_TRANSLATE_NOOP("ShortcutsDialog", "Save Project")),
            ShortcutEntry(
                "Ctrl+Shift+S", QT_TRANSLATE_NOOP("ShortcutsDialog", "Save Project As...")
            ),
            ShortcutEntry("Ctrl+W", QT_TRANSLATE_NOOP("ShortcutsDialog", "Close Project")),
            ShortcutEntry("Ctrl+E", QT_TRANSLATE_NOOP("ShortcutsDialog", "Export Embroidery...")),
            ShortcutEntry(
                "Ctrl+Shift+E", QT_TRANSLATE_NOOP("ShortcutsDialog", "Export Embroidery As...")
            ),
            ShortcutEntry("Ctrl+P", QT_TRANSLATE_NOOP("ShortcutsDialog", "Print / Report...")),
            ShortcutEntry(
                "Ctrl+Shift+D", QT_TRANSLATE_NOOP("ShortcutsDialog", "Document Properties")
            ),
            ShortcutEntry("Ctrl+Z", QT_TRANSLATE_NOOP("ShortcutsDialog", "Undo")),
            ShortcutEntry("Ctrl+Shift+Z", QT_TRANSLATE_NOOP("ShortcutsDialog", "Redo")),
            ShortcutEntry("F1", QT_TRANSLATE_NOOP("ShortcutsDialog", "Keyboard Shortcuts")),
            ShortcutEntry("Ctrl+Q", QT_TRANSLATE_NOOP("ShortcutsDialog", "Exit")),
        ),
    ),
    ShortcutSection(
        title=QT_TRANSLATE_NOOP("ShortcutsDialog", "View & Navigation"),
        entries=(
            ShortcutEntry("Ctrl+1", QT_TRANSLATE_NOOP("ShortcutsDialog", "Pixel View")),
            ShortcutEntry("Ctrl+2", QT_TRANSLATE_NOOP("ShortcutsDialog", "Realistic Stitch View")),
            ShortcutEntry("Ctrl+3", QT_TRANSLATE_NOOP("ShortcutsDialog", "Technical Stitch View")),
            ShortcutEntry("`", QT_TRANSLATE_NOOP("ShortcutsDialog", "Hold Quick Peek Pixel View")),
            ShortcutEntry("Ctrl+J", QT_TRANSLATE_NOOP("ShortcutsDialog", "Show Jump Stitches")),
            ShortcutEntry(
                "Ctrl+U", QT_TRANSLATE_NOOP("ShortcutsDialog", "Show Faint Pixel Underlay")
            ),
            ShortcutEntry("Ctrl+Shift+M", QT_TRANSLATE_NOOP("ShortcutsDialog", "Show Density Map")),
            ShortcutEntry("Ctrl+G", QT_TRANSLATE_NOOP("ShortcutsDialog", "Show Grid")),
            ShortcutEntry("Ctrl+R", QT_TRANSLATE_NOOP("ShortcutsDialog", "Show Rulers")),
            ShortcutEntry("Ctrl+0", QT_TRANSLATE_NOOP("ShortcutsDialog", "Reset Zoom (1:1)")),
            ShortcutEntry("Ctrl+9", QT_TRANSLATE_NOOP("ShortcutsDialog", "Zoom to Fit")),
            ShortcutEntry("+ / -", QT_TRANSLATE_NOOP("ShortcutsDialog", "Zoom In / Zoom Out")),
            ShortcutEntry(
                "Space+Drag / Middle-Drag", QT_TRANSLATE_NOOP("ShortcutsDialog", "Pan Canvas")
            ),
        ),
    ),
    ShortcutSection(
        title=QT_TRANSLATE_NOOP("ShortcutsDialog", "Layers & Partitions"),
        entries=(
            ShortcutEntry("Ctrl+I", QT_TRANSLATE_NOOP("ShortcutsDialog", "Add Image Layer")),
            ShortcutEntry("Ctrl+T", QT_TRANSLATE_NOOP("ShortcutsDialog", "Add Text Layer")),
            ShortcutEntry("Ctrl+D", QT_TRANSLATE_NOOP("ShortcutsDialog", "Duplicate Layer")),
            ShortcutEntry(
                "Delete / Backspace",
                QT_TRANSLATE_NOOP("ShortcutsDialog", "Delete Selected Layer or Partition"),
            ),
            ShortcutEntry(
                "Arrows", QT_TRANSLATE_NOOP("ShortcutsDialog", "Nudge Selected Layer 0.5 mm")
            ),
            ShortcutEntry(
                "Shift+Arrows", QT_TRANSLATE_NOOP("ShortcutsDialog", "Nudge Selected Layer 5 mm")
            ),
            ShortcutEntry("H", QT_TRANSLATE_NOOP("ShortcutsDialog", "Flip Layer Horizontal")),
            ShortcutEntry("V", QT_TRANSLATE_NOOP("ShortcutsDialog", "Flip Layer Vertical")),
            ShortcutEntry(
                "Shift+Drag",
                QT_TRANSLATE_NOOP("ShortcutsDialog", "Snap Rotation 15° / Toggle Aspect Lock"),
            ),
            ShortcutEntry(
                "Esc", QT_TRANSLATE_NOOP("ShortcutsDialog", "Cancel Active Drag / Scale / Rotate")
            ),
            ShortcutEntry(
                "Ctrl+Shift+H", QT_TRANSLATE_NOOP("ShortcutsDialog", "Fit Layer to Hoop")
            ),
            ShortcutEntry(
                "Ctrl+L", QT_TRANSLATE_NOOP("ShortcutsDialog", "Lock / Unlock Selected Layer")
            ),
            ShortcutEntry(
                "Ctrl+Shift+C",
                QT_TRANSLATE_NOOP("ShortcutsDialog", "Recolor / Palette Swap..."),
            ),
            ShortcutEntry(
                "Ctrl+Alt+P", QT_TRANSLATE_NOOP("ShortcutsDialog", "Edit Selected Partition")
            ),
            ShortcutEntry(
                "Ctrl+Shift+O", QT_TRANSLATE_NOOP("ShortcutsDialog", "Optimize All Partitions")
            ),
        ),
    ),
    ShortcutSection(
        title=QT_TRANSLATE_NOOP("ShortcutsDialog", "Stitch Simulator"),
        entries=(
            ShortcutEntry(
                "Ctrl+Shift+P", QT_TRANSLATE_NOOP("ShortcutsDialog", "Toggle Stitch Simulator")
            ),
            ShortcutEntry("Ctrl+Shift+F", QT_TRANSLATE_NOOP("ShortcutsDialog", "Find Stitch...")),
            ShortcutEntry(
                "K", QT_TRANSLATE_NOOP("ShortcutsDialog", "Play / Pause Stitch Simulation")
            ),
            ShortcutEntry("J", QT_TRANSLATE_NOOP("ShortcutsDialog", "Slower Playback")),
            ShortcutEntry("L", QT_TRANSLATE_NOOP("ShortcutsDialog", "Faster Playback")),
            ShortcutEntry(
                ", / .",
                QT_TRANSLATE_NOOP("ShortcutsDialog", "Step Backward / Forward 1 Stitch"),
            ),
            ShortcutEntry(
                "< / >",
                QT_TRANSLATE_NOOP("ShortcutsDialog", "Step Backward / Forward 10 Stitches"),
            ),
            ShortcutEntry(
                "[ / ]", QT_TRANSLATE_NOOP("ShortcutsDialog", "Previous / Next Color Stop")
            ),
        ),
    ),
    ShortcutSection(
        title=QT_TRANSLATE_NOOP("ShortcutsDialog", "Pixel & Partition Editors"),
        entries=(
            ShortcutEntry("P", QT_TRANSLATE_NOOP("ShortcutsDialog", "Pencil / Paint Pixels")),
            ShortcutEntry("E", QT_TRANSLATE_NOOP("ShortcutsDialog", "Eraser")),
            ShortcutEntry("I", QT_TRANSLATE_NOOP("ShortcutsDialog", "Eyedropper")),
            ShortcutEntry("G", QT_TRANSLATE_NOOP("ShortcutsDialog", "Flood Fill")),
            ShortcutEntry("R", QT_TRANSLATE_NOOP("ShortcutsDialog", "Replace Color")),
            ShortcutEntry("A", QT_TRANSLATE_NOOP("ShortcutsDialog", "Auto Path")),
            ShortcutEntry("M", QT_TRANSLATE_NOOP("ShortcutsDialog", "Manual Path")),
            ShortcutEntry("S", QT_TRANSLATE_NOOP("ShortcutsDialog", "Select")),
            ShortcutEntry("O", QT_TRANSLATE_NOOP("ShortcutsDialog", "Optimize Route")),
            ShortcutEntry("0 / Ctrl+0", QT_TRANSLATE_NOOP("ShortcutsDialog", "Reset Zoom")),
            ShortcutEntry("Ctrl+9", QT_TRANSLATE_NOOP("ShortcutsDialog", "Zoom to Fit")),
            ShortcutEntry(
                "Ctrl+Z / Ctrl+Shift+Z",
                QT_TRANSLATE_NOOP("ShortcutsDialog", "Local Undo / Redo"),
            ),
            ShortcutEntry(
                "Shift+Arrows",
                QT_TRANSLATE_NOOP("ShortcutsDialog", "Adjust & Reorder Route Selection"),
            ),
            ShortcutEntry(
                "Delete / Backspace",
                QT_TRANSLATE_NOOP("ShortcutsDialog", "Delete Selected Route Shapes"),
            ),
            ShortcutEntry(
                "Esc",
                QT_TRANSLATE_NOOP("ShortcutsDialog", "Cancel Manual Path / Clear Selection"),
            ),
            ShortcutEntry(
                "Enter / Double-Click",
                QT_TRANSLATE_NOOP("ShortcutsDialog", "Finish Manual Path"),
            ),
            ShortcutEntry(
                "Right-Click",
                QT_TRANSLATE_NOOP("ShortcutsDialog", "Eyedropper / Undo Vertex / Remove"),
            ),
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
            section_item = QTreeWidgetItem(
                self._tree, [QCoreApplication.translate("ShortcutsDialog", section.title), ""]
            )
            section_item.setFont(0, section_font)
            section_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            section_item.setFirstColumnSpanned(True)

            for entry in section.entries:
                child = QTreeWidgetItem(
                    section_item,
                    [
                        entry.shortcut,
                        QCoreApplication.translate("ShortcutsDialog", entry.action),
                    ],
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
