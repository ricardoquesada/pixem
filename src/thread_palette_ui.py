# Pixem
# Copyright 2026 - Ricardo Quesada

"""Shared Qt widget helpers for thread palette selection and ``.gpl`` import."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QComboBox, QFileDialog, QMessageBox, QWidget

from embroidery.threads import (
    ThreadPalette,
    list_thread_palettes,
    resolve_thread_palette_id,
)
from preferences import Preferences


def populate_thread_palette_combo(combo: QComboBox, selected_palette_id: str) -> None:
    """Populates ``combo`` with all built-in and custom thread palettes.

    Args:
        combo: Target ``QComboBox`` whose items will be replaced.
        selected_palette_id: Palette identifier to select after populating.
    """
    resolved_id = resolve_thread_palette_id(selected_palette_id)
    was_blocked = combo.blockSignals(True)
    try:
        combo.clear()
        for info in list_thread_palettes():
            suffix = "" if info.is_builtin else " [Custom]"
            label = f"{info.display_name} ({info.color_count}){suffix}"
            combo.addItem(label, info.palette_id)
        idx = combo.findData(resolved_id)
        if idx >= 0:
            combo.setCurrentIndex(idx)
    finally:
        combo.blockSignals(was_blocked)


def prompt_import_gpl_palette(
    parent: QWidget,
    preferences: Preferences,
) -> ThreadPalette | None:
    """Prompts the user for a ``.gpl`` file and imports it into ``preferences``.

    Args:
        parent: Parent widget hosting the file and error dialogs.
        preferences: ``Preferences`` instance storing persisted custom palettes.

    Returns:
        Imported ``ThreadPalette`` on success, or None if cancelled or invalid.
    """
    filepath, _ = QFileDialog.getOpenFileName(
        parent,
        QCoreApplication.translate("ThreadPaletteUI", "Import Thread Palette (.gpl)"),
        "",
        QCoreApplication.translate("ThreadPaletteUI", "GIMP Palette Files (*.gpl);;All Files (*)"),
    )
    if not filepath:
        return None
    try:
        return preferences.import_custom_palette(filepath)
    except (OSError, ValueError) as exc:
        QMessageBox.warning(
            parent,
            QCoreApplication.translate("ThreadPaletteUI", "Invalid Thread Palette"),
            str(exc),
        )
        return None
