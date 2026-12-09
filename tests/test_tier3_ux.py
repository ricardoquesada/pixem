# Pixem
# Copyright 2026 - Ricardo Quesada
"""Tests for Tier 3 UX improvements across Pixel Editor, Partition Editor, and recoloring."""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QKeyEvent, QKeySequence, QMouseEvent
from PySide6.QtWidgets import QApplication, QColorDialog, QDialog, QMenu, QMessageBox

import canvas as canvas_mod
import main_window as main_window_mod
import partition_dialog as partition_dialog_mod
import state as state_mod
from document import Document
from image_utils import create_toolbar_glyph_icon
from layer import ImageLayer, Layer, LayerProperties, TextLayer
from main_window import MainWindow
from partition import Partition
from partition_dialog import (
    _MODE_HINTS,
    MAX_PARTITION_ZOOM_FACTOR,
    MIN_PARTITION_ZOOM_FACTOR,
    PAINT_SCALE_FACTOR,
    ImageWidget,
    PartitionDialog,
)
from pixel_editor_dialog import (
    DEFAULT_PIXEL_ZOOM_FACTOR,
    MAX_PIXEL_ZOOM_FACTOR,
    MIN_PIXEL_ZOOM_FACTOR,
    PixelEditorDialog,
    PixelImageWidget,
)
from res import rc_resources  # noqa: F401
from shape import Path, Point, Rect
from shortcuts_dialog import SHORTCUT_SECTIONS
from state import State
from undo_commands import compute_recolored_partition_name


class _HermeticPrefs(QObject):
    """Isolated preferences double so GUI tests never touch host QSettings."""

    STATE_VERSION = 1

    partition_background_color_changed = Signal(str)
    canvas_background_color_changed = Signal(str)
    canvas_hoop_color_changed = Signal(str)
    canvas_handle_color_changed = Signal(str)
    hoop_visible_changed = Signal(bool)
    hoop_size_changed = Signal(tuple)
    grid_visible_changed = Signal(bool)
    grid_size_changed = Signal(float)
    snap_to_grid_changed = Signal(bool)
    snap_to_hoop_changed = Signal(bool)
    snap_to_layers_changed = Signal(bool)
    rulers_visible_changed = Signal(bool)
    ruler_unit_changed = Signal(str)

    def get_hoop_size(self) -> tuple[float, float]:
        return (5.0, 7.0)

    def get_hoop_color_name(self) -> str:
        return "#ff0000"

    def get_hoop_visible(self) -> bool:
        return True

    def get_canvas_background_color_name(self) -> str:
        return "#000000"

    def get_partition_foreground_color_name(self) -> str:
        return "#ffffff"

    def get_partition_background_color_name(self) -> str:
        return "#00ff00"

    def get_canvas_handle_color_name(self) -> str:
        return "#ffaa00"

    def get_grid_visible(self) -> bool:
        return False

    def get_grid_size_mm(self) -> float:
        return 10.0

    def get_snap_to_grid(self) -> bool:
        return False

    def get_snap_to_hoop(self) -> bool:
        return False

    def get_snap_to_layers(self) -> bool:
        return False

    def get_rulers_visible(self) -> bool:
        return True

    def get_ruler_unit(self) -> str:
        return "mm"

    def get_open_file_on_startup(self) -> bool:
        return False

    def get_recent_files(self) -> list[str]:
        return []

    def add_recent_file(self, filename: str) -> None:
        pass

    def clear_recent_files(self) -> None:
        pass

    def save_recent_files(self) -> None:
        pass

    def get_window_geometry(self):
        return None

    def get_window_state(self):
        return None

    def set_window_geometry(self, geometry) -> None:
        pass

    def set_window_state(self, state) -> None:
        pass

    def get_default_window_geometry(self):
        return None

    def get_default_window_state(self):
        return None

    def set_default_window_geometry(self, geometry) -> None:
        pass

    def set_default_window_state(self, state) -> None:
        pass

    def set_open_files(self, files: list[str]) -> None:
        pass

    def set_active_file(self, filename: str | None) -> None:
        pass

    def get_delete_point_enabled(self) -> bool:
        return False

    def get_last_project_dir(self) -> str:
        return ""

    def set_last_project_dir(self, directory: str) -> None:
        pass

    def get_last_image_dir(self) -> str:
        return ""

    def set_last_image_dir(self, directory: str) -> None:
        pass


def _cleanup_window(win: MainWindow) -> None:
    for idx in range(win._tab_widget.count()):
        widget = win._tab_widget.widget(idx)
        if isinstance(widget, Document):
            widget.state.undo_stack.clear()
            widget.cleanup()
    win.close()


def _send_mouse(
    target,
    event_type: QMouseEvent.Type,
    pos: QPointF,
    button: Qt.MouseButton,
    buttons: Qt.MouseButton,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    event = QMouseEvent(event_type, pos, pos, button, buttons, modifiers)
    QApplication.sendEvent(target, event)


def _send_key(target, key: Qt.Key) -> None:
    event = QKeyEvent(QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(target, event)


class TestTier3PixelEditor(unittest.TestCase):
    """Tests Tier 3 Pixel Editor tools, grid default, zoom fit, and smart confirmation."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _make_two_island_image(self) -> QImage:
        # 5x5 image:
        # Left 2x2 red block (0..1, 0..1) separated by blue column at x=2 from
        # right 2x2 red block (3..4, 0..1), plus a diagonal red pixel at (2, 2).
        img = QImage(5, 5, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        for x in (0, 1, 3, 4):
            for y in (0, 1):
                img.setPixelColor(x, y, QColor("#ff0000"))
        img.setPixelColor(2, 0, QColor("#0000ff"))
        img.setPixelColor(2, 1, QColor("#0000ff"))
        img.setPixelColor(2, 2, QColor("#ff0000"))
        return img

    def test_new_toolbar_glyph_icons_and_shortcuts_dialog(self) -> None:
        for kind in ("flood_fill", "color_replace", "zoom_fit", "change_color"):
            icon = create_toolbar_glyph_icon(kind)
            self.assertFalse(icon.isNull(), f"Expected non-null icon for {kind}")
            self.assertFalse(icon.pixmap(16, 16).isNull())

        editor_section = next(
            section for section in SHORTCUT_SECTIONS if section.title == "Pixel & Partition Editors"
        )
        entries = {(entry.shortcut, entry.action) for entry in editor_section.entries}
        self.assertIn(("G", "Flood Fill"), entries)
        self.assertIn(("R", "Replace Color"), entries)
        self.assertIn(("0 / Ctrl+0", "Reset Zoom"), entries)
        self.assertIn(("Ctrl+9", "Zoom to Fit"), entries)

    def test_flood_fill_contiguous_single_command_undo_redo_and_palette_sync(self) -> None:
        img = self._make_two_island_image()
        dialog = PixelEditorDialog(img)
        self.addCleanup(dialog.close)
        widget = dialog._image_widget

        self.assertEqual(dialog._flood_fill_action.shortcut(), QKeySequence("G"))
        dialog._flood_fill_action.trigger()
        self.assertEqual(widget.tool, PixelImageWidget.Tool.FLOOD_FILL)
        self.assertTrue(dialog._flood_fill_action.isChecked())

        # Selecting a new color in palette keeps Flood Fill active.
        dialog._add_color_to_palette_widget(QColor("#00aa00"))
        dialog._palette_list.setCurrentRow(dialog._palette_list.count() - 1)
        self.assertEqual(widget.tool, PixelImageWidget.Tool.FLOOD_FILL)

        zoom = widget.zoom_factor
        start_pt = QPointF(0.5 * zoom, 0.5 * zoom)
        drag_pt = QPointF(2.5 * zoom, 0.5 * zoom)
        _send_mouse(
            widget,
            QMouseEvent.Type.MouseButtonPress,
            start_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        # Dragging onto the blue pixel must NOT paint or push a second command.
        _send_mouse(
            widget,
            QMouseEvent.Type.MouseMove,
            drag_pt,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            widget,
            QMouseEvent.Type.MouseButtonRelease,
            drag_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )

        self.assertEqual(dialog.undo_stack.count(), 1)
        # Contiguous left block filled green; blue barrier and disconnected red remain untouched.
        self.assertEqual(widget.get_image().pixelColor(0, 0), QColor("#00aa00"))
        self.assertEqual(widget.get_image().pixelColor(1, 1), QColor("#00aa00"))
        self.assertEqual(widget.get_image().pixelColor(2, 0), QColor("#0000ff"))
        self.assertEqual(widget.get_image().pixelColor(3, 0), QColor("#ff0000"))
        self.assertEqual(widget.get_image().pixelColor(2, 2), QColor("#ff0000"))

        palette_hexes = {
            dialog._palette_list.item(i).data(Qt.UserRole).name()
            for i in range(dialog._palette_list.count())
        }
        self.assertEqual(palette_hexes, {"#0000ff", "#00aa00", "#ff0000"})

        # Clicking again with same color is a no-op; out-of-bounds is also a no-op.
        _send_mouse(
            widget,
            QMouseEvent.Type.MouseButtonPress,
            start_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        widget._apply_flood_fill(-1, 0)
        self.assertEqual(dialog.undo_stack.count(), 1)

        # Undo restores red and removes green from the synced palette.
        dialog.undo_stack.undo()
        self.assertEqual(widget.get_image().pixelColor(0, 0), QColor("#ff0000"))
        palette_after_undo = {
            dialog._palette_list.item(i).data(Qt.UserRole).name()
            for i in range(dialog._palette_list.count())
        }
        self.assertEqual(palette_after_undo, {"#0000ff", "#ff0000"})

        dialog.undo_stack.redo()
        self.assertEqual(widget.get_image().pixelColor(0, 0), QColor("#00aa00"))
        palette_after_redo = {
            dialog._palette_list.item(i).data(Qt.UserRole).name()
            for i in range(dialog._palette_list.count())
        }
        self.assertEqual(palette_after_redo, {"#0000ff", "#00aa00", "#ff0000"})

    def test_color_replace_global_single_command_undo_redo_and_palette_sync(self) -> None:
        img = self._make_two_island_image()
        dialog = PixelEditorDialog(img)
        self.addCleanup(dialog.close)
        widget = dialog._image_widget

        self.assertEqual(dialog._color_replace_action.shortcut(), QKeySequence("R"))
        dialog._color_replace_action.trigger()
        self.assertEqual(widget.tool, PixelImageWidget.Tool.COLOR_REPLACE)

        widget.set_active_color(QColor("#00aa00"))
        zoom = widget.zoom_factor
        start_pt = QPointF(0.5 * zoom, 0.5 * zoom)
        drag_pt = QPointF(2.5 * zoom, 0.5 * zoom)
        _send_mouse(
            widget,
            QMouseEvent.Type.MouseButtonPress,
            start_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            widget,
            QMouseEvent.Type.MouseMove,
            drag_pt,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            widget,
            QMouseEvent.Type.MouseButtonRelease,
            drag_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )

        self.assertEqual(dialog.undo_stack.count(), 1)
        # All red pixels (both islands + diagonal) became green; blue untouched.
        for x, y in ((0, 0), (1, 1), (3, 0), (4, 1), (2, 2)):
            self.assertEqual(widget.get_image().pixelColor(x, y), QColor("#00aa00"))
        self.assertEqual(widget.get_image().pixelColor(2, 0), QColor("#0000ff"))

        palette_hexes = {
            dialog._palette_list.item(i).data(Qt.UserRole).name()
            for i in range(dialog._palette_list.count())
        }
        self.assertEqual(palette_hexes, {"#0000ff", "#00aa00"})

        # Same-color no-op and out-of-bounds no-op.
        _send_mouse(
            widget,
            QMouseEvent.Type.MouseButtonPress,
            start_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        widget._apply_color_replace(99, 99)
        self.assertEqual(dialog.undo_stack.count(), 1)

        dialog.undo_stack.undo()
        self.assertEqual(widget.get_image().pixelColor(3, 0), QColor("#ff0000"))
        palette_after_undo = {
            dialog._palette_list.item(i).data(Qt.UserRole).name()
            for i in range(dialog._palette_list.count())
        }
        self.assertEqual(palette_after_undo, {"#0000ff", "#ff0000"})

        dialog.undo_stack.redo()
        self.assertEqual(widget.get_image().pixelColor(3, 0), QColor("#00aa00"))

    def test_pixel_editor_default_grid_zoom_fit_and_smart_auto_fit(self) -> None:
        small_img = QImage(32, 32, QImage.Format.Format_ARGB32)
        small_img.fill(QColor("#112233"))
        small_dlg = PixelEditorDialog(small_img)
        self.addCleanup(small_dlg.close)

        self.assertTrue(small_dlg._image_widget._show_grid)
        self.assertTrue(small_dlg._show_grid_action.isChecked())
        self.assertEqual(small_dlg._image_widget.zoom_factor, DEFAULT_PIXEL_ZOOM_FACTOR)
        self.assertEqual(small_dlg._zoom_fit_action.shortcut(), QKeySequence("Ctrl+9"))

        small_dlg._image_widget.zoom_fit(QSize(320, 640))
        self.assertAlmostEqual(small_dlg._image_widget.zoom_factor, 10.0)
        small_dlg._image_widget.zoom_fit(QSize(16, 16))
        self.assertAlmostEqual(small_dlg._image_widget.zoom_factor, MIN_PIXEL_ZOOM_FACTOR)
        small_dlg._image_widget.zoom_fit(QSize(4096, 4096))
        self.assertAlmostEqual(small_dlg._image_widget.zoom_factor, MAX_PIXEL_ZOOM_FACTOR)

        small_dlg.resize(500, 420)
        small_dlg.show()
        QApplication.processEvents()
        small_dlg._zoom_fit_action.trigger()
        self.assertLess(small_dlg._image_widget.zoom_factor, DEFAULT_PIXEL_ZOOM_FACTOR)
        small_dlg._zoom_reset_action.trigger()
        self.assertAlmostEqual(small_dlg._image_widget.zoom_factor, DEFAULT_PIXEL_ZOOM_FACTOR)

        # 64x64 stays at 16.0; 128x128 auto-fits below 16.0.
        sprite_64 = QImage(64, 64, QImage.Format.Format_ARGB32)
        sprite_64.fill(QColor("#334455"))
        dlg_64 = PixelEditorDialog(sprite_64)
        self.addCleanup(dlg_64.close)
        self.assertAlmostEqual(dlg_64._image_widget.zoom_factor, DEFAULT_PIXEL_ZOOM_FACTOR)

        sprite_128 = QImage(128, 128, QImage.Format.Format_ARGB32)
        sprite_128.fill(QColor("#334455"))
        dlg_128 = PixelEditorDialog(sprite_128)
        self.addCleanup(dlg_128.close)
        self.assertLess(dlg_128._image_widget.zoom_factor, DEFAULT_PIXEL_ZOOM_FACTOR)

    def test_has_custom_routing_lifecycle_and_smart_confirmation(self) -> None:
        img = QImage(4, 4, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        layer = ImageLayer(img)
        layer.create_partitions()
        self.assertFalse(layer.has_custom_routing)
        self.assertFalse(layer.clone().has_custom_routing)

        data = layer.to_dict()
        self.assertIs(data["has_custom_routing"], False)
        reloaded = Layer.from_dict(data)
        self.assertFalse(reloaded.has_custom_routing)

        # Legacy dict without has_custom_routing defaults to bool(partitions).
        legacy_data = dict(data)
        del legacy_data["has_custom_routing"]
        legacy_layer = Layer.from_dict(legacy_data)
        self.assertTrue(legacy_layer.has_custom_routing)

        prefs = _HermeticPrefs()
        with patch.object(state_mod, "get_global_preferences", autospec=True, return_value=prefs):
            state = State()
            state.add_layer(layer)
            part = next(iter(layer.partitions.values()))

            state.update_partition_route(layer, part, list(reversed(part.route)))
            self.assertTrue(layer.has_custom_routing)
            state.undo_stack.undo()
            self.assertFalse(layer.has_custom_routing)
            state.undo_stack.redo()
            self.assertTrue(layer.has_custom_routing)

            state.update_layer_partitions(layer, dict(layer.partitions))
            self.assertTrue(layer.has_custom_routing)

            new_img = QImage(4, 4, QImage.Format.Format_ARGB32)
            new_img.fill(QColor("#00ff00"))
            new_layer = ImageLayer(new_img)
            new_layer.create_partitions()
            state.update_layer_image_and_partitions(layer, new_img, new_layer.partitions)
            self.assertFalse(layer.has_custom_routing)
            state.undo_stack.undo()
            self.assertTrue(layer.has_custom_routing)

            state.delete_partition(layer, part)
            self.assertTrue(layer.has_custom_routing)
            state.undo_stack.undo()
            self.assertTrue(layer.has_custom_routing)

        # PixelEditorDialog.accept() skips warning when has_custom_routing=False.
        dlg_no_custom = PixelEditorDialog(img, has_custom_routing=False)
        self.addCleanup(dlg_no_custom.close)
        dlg_no_custom._image_widget._apply_tool(QPoint(0, 0))
        with patch.object(QMessageBox, "warning", autospec=True) as mock_warn:
            dlg_no_custom.accept()
        mock_warn.assert_not_called()

        # PixelEditorDialog.accept() warns when pixels changed AND has_custom_routing=True.
        dlg_custom = PixelEditorDialog(img, has_custom_routing=True)
        self.addCleanup(dlg_custom.close)
        dlg_custom._image_widget.set_active_color(QColor("#00ff00"))
        dlg_custom._image_widget._apply_tool(QPoint(0, 0))
        with patch.object(
            QMessageBox,
            "warning",
            autospec=True,
            return_value=QMessageBox.StandardButton.Cancel,
        ) as mock_warn_custom:
            dlg_custom.accept()
        mock_warn_custom.assert_called_once()


class TestTier3PartitionEditor(unittest.TestCase):
    """Tests Tier 3 Partition Editor status bar, hints, zoom fit, and optimize feedback."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.prefs = _HermeticPrefs()
        self._patcher = patch.object(
            partition_dialog_mod,
            "get_global_preferences",
            autospec=True,
            return_value=self.prefs,
        )
        self._patcher.start()

    def tearDown(self) -> None:
        self._patcher.stop()

    def test_status_bar_hover_coords_mode_hints_and_no_hover_paint(self) -> None:
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        part = Partition([Rect(0, 0), Rect(1, 0), Rect(2, 1)], name="Red", color="#ff0000")
        dialog = PartitionDialog(img, part)
        self.addCleanup(dialog.close)

        widget = dialog._image_widget
        self.assertEqual(dialog._status_label.text(), "1600%")
        self.assertEqual(dialog._hint_label.text(), _MODE_HINTS[ImageWidget.EditMode.PAINT])

        # Hovering in PAINT mode updates coordinates without selecting/painting shapes.
        zoom = widget.zoom_factor
        _send_mouse(
            widget,
            QMouseEvent.Type.MouseMove,
            QPointF(2.5 * zoom, 1.5 * zoom),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
        )
        self.assertEqual(dialog._status_label.text(), "X: 2, Y: 1 · 1600%")
        self.assertEqual(widget._selected_shapes, [])

        # Out-of-bounds hover clears coordinates, keeping zoom %.
        _send_mouse(
            widget,
            QMouseEvent.Type.MouseMove,
            QPointF(20.0 * zoom, 20.0 * zoom),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
        )
        self.assertEqual(dialog._status_label.text(), "1600%")

        # Hover inside bounds then Leave event clears coordinates.
        _send_mouse(
            widget,
            QMouseEvent.Type.MouseMove,
            QPointF(1.5 * zoom, 0.5 * zoom),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
        )
        self.assertEqual(dialog._status_label.text(), "X: 1, Y: 0 · 1600%")
        QApplication.sendEvent(widget, QEvent(QEvent.Type.Leave))
        self.assertEqual(dialog._status_label.text(), "1600%")

        # Mode switch updates contextual hint across all modes.
        for mode in (
            ImageWidget.EditMode.ADD_AUTO_PATH,
            ImageWidget.EditMode.ADD_MANUAL_PATH,
            ImageWidget.EditMode.SELECT,
            ImageWidget.EditMode.PAINT,
        ):
            dialog.set_edit_mode(mode)
            self.assertEqual(dialog._hint_label.text(), _MODE_HINTS[mode])

    def test_grid_default_zoom_reset_zoom_fit_and_auto_fit(self) -> None:
        img = QImage(32, 32, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        part = Partition([Rect(0, 0)], name="Red", color="#ff0000")
        dialog = PartitionDialog(img, part)
        self.addCleanup(dialog.close)

        widget = dialog._image_widget
        self.assertTrue(widget._show_grid)
        self.assertTrue(dialog._action_show_grid.isChecked())
        self.assertEqual(widget.zoom_factor, PAINT_SCALE_FACTOR)
        self.assertEqual(dialog._action_zoom_reset.shortcut(), QKeySequence("Ctrl+0"))
        self.assertEqual(dialog._action_zoom_fit.shortcut(), QKeySequence("Ctrl+9"))

        widget.zoom_fit(QSize(320, 640))
        self.assertAlmostEqual(widget.zoom_factor, 10.0)
        self.assertEqual(dialog._status_label.text(), "1000%")

        widget.zoom_fit(QSize(16, 16))
        self.assertAlmostEqual(widget.zoom_factor, MIN_PARTITION_ZOOM_FACTOR)
        widget.zoom_fit(QSize(4096, 4096))
        self.assertAlmostEqual(widget.zoom_factor, MAX_PARTITION_ZOOM_FACTOR)

        _send_key(widget, Qt.Key.Key_0)
        self.assertAlmostEqual(widget.zoom_factor, PAINT_SCALE_FACTOR)

        dialog.resize(450, 380)
        dialog.show()
        QApplication.processEvents()
        dialog._action_zoom_fit.trigger()
        self.assertLess(widget.zoom_factor, PAINT_SCALE_FACTOR)
        dialog._action_zoom_reset.trigger()
        self.assertAlmostEqual(widget.zoom_factor, PAINT_SCALE_FACTOR)

        # 64x64 stays at PAINT_SCALE_FACTOR; 128x128 auto-fits below PAINT_SCALE_FACTOR.
        img_64 = QImage(64, 64, QImage.Format.Format_ARGB32)
        img_64.fill(QColor("#ff0000"))
        dlg_64 = PartitionDialog(img_64, Partition([Rect(0, 0)], name="R", color="#ff0000"))
        self.addCleanup(dlg_64.close)
        self.assertAlmostEqual(dlg_64._image_widget.zoom_factor, PAINT_SCALE_FACTOR)

        img_128 = QImage(128, 128, QImage.Format.Format_ARGB32)
        img_128.fill(QColor("#ff0000"))
        dlg_128 = PartitionDialog(img_128, Partition([Rect(0, 0)], name="R", color="#ff0000"))
        self.addCleanup(dlg_128.close)
        self.assertLess(dlg_128._image_widget.zoom_factor, PAINT_SCALE_FACTOR)

    def test_inline_optimization_feedback_and_mode_restore(self) -> None:
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        for x, y in ((1, 1), (1, 2), (4, 4), (4, 5)):
            img.setPixelColor(x, y, QColor("#ff0000"))
        for x, y in ((2, 2), (3, 2), (3, 3), (3, 4)):
            img.setPixelColor(x, y, QColor("#0000ff"))

        # 1. Already optimal route reports inline without dirtying undo stack.
        optimal_part = Partition([Rect(1, 1), Rect(1, 2)], name="opt", color="#ff0000")
        optimal_dlg = PartitionDialog(img, optimal_part)
        self.addCleanup(optimal_dlg.close)
        optimal_dlg.optimize_route()
        self.assertEqual(optimal_dlg._hint_label.text(), "Route is already optimal.")
        self.assertEqual(optimal_dlg.undo_stack.count(), 0)

        # 2. Route with jumps -> bridges reports before/after counts and restores on mode switch.
        unopt_route = [Rect(1, 2), Rect(4, 5), Rect(1, 1), Rect(4, 4)]
        unopt_part = Partition(unopt_route, name="unopt", color="#ff0000")
        dlg = PartitionDialog(img, unopt_part)
        self.addCleanup(dlg.close)
        dlg.optimize_route(use_covered_colors=False, allow_foreign_bridges=True)
        self.assertEqual(
            dlg._hint_label.text(),
            "Optimized route: 4 -> 5 shapes (bridges: 0 -> 1, jumps: 3 -> 0).",
        )
        dlg.set_edit_mode(ImageWidget.EditMode.SELECT)
        self.assertEqual(dlg._hint_label.text(), _MODE_HINTS[ImageWidget.EditMode.SELECT])


class TestTier3ChangePartitionColor(unittest.TestCase):
    """Tests route-preserving partition recoloring, name collision safety, and MainWindow UI."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.prefs = _HermeticPrefs()
        self._patchers = [
            patch.object(
                state_mod, "get_global_preferences", autospec=True, return_value=self.prefs
            ),
            patch.object(
                canvas_mod, "get_global_preferences", autospec=True, return_value=self.prefs
            ),
            patch.object(
                main_window_mod, "get_global_preferences", autospec=True, return_value=self.prefs
            ),
            patch.object(
                partition_dialog_mod,
                "get_global_preferences",
                autospec=True,
                return_value=self.prefs,
            ),
        ]
        for patcher in self._patchers:
            patcher.start()

    def tearDown(self) -> None:
        for patcher in reversed(self._patchers):
            patcher.stop()

    def test_compute_recolored_partition_name_and_reload_collision_safety(self) -> None:
        self.assertEqual(
            compute_recolored_partition_name("Custom Border", "#00ff00", {"#00ff00_0"}),
            "Custom Border",
        )
        self.assertEqual(
            compute_recolored_partition_name("#ff0000_0", "#00FF00", {"#00ff00_0", "#00ff00_1"}),
            "#00ff00_2",
        )

        # Two partitions: #ff0000_0 and #00ff00_0; recoloring #00ff00_0 to #ff0000
        # must produce #ff0000_1 so both survive to_dict()/from_dict() reload!
        img = QImage(2, 1, QImage.Format.Format_ARGB32)
        img.setPixelColor(0, 0, QColor("#ff0000"))
        img.setPixelColor(1, 0, QColor("#00ff00"))
        layer = Layer(img)
        layer.create_partitions()
        state = State()
        state.add_layer(layer)

        green_part = next(p for p in layer.partitions.values() if p.color == "#00ff00")
        self.assertTrue(state.change_partition_color(layer, green_part, "#ff0000"))
        self.assertEqual(green_part.name, "#ff0000_1")

        reloaded = Layer.from_dict(layer.to_dict())
        self.assertEqual(len(reloaded.partitions), 2)
        self.assertEqual({p.name for p in reloaded.partitions.values()}, {"#ff0000_0", "#ff0000_1"})

    def test_change_partition_color_preserves_route_handles_text_layer_and_undo_redo(self) -> None:
        state = State()
        img = QImage(3, 1, QImage.Format.Format_ARGB32)
        img.setPixelColor(0, 0, QColor("#ff0000"))
        img.setPixelColor(1, 0, QColor("#0000ff"))
        img.setPixelColor(2, 0, QColor("#ff0000"))
        layer = ImageLayer(img)
        custom_route = [Rect(2, 0), Path([Point(2, 0), Point(0, 0)]), Rect(0, 0)]
        red_part = Partition(list(custom_route), name="#ff0000_0", color="#ff0000")
        blue_part = Partition([Rect(1, 0)], name="Accent", color="#0000ff")
        layer.partitions = {"p_red": red_part, "p_blue": blue_part}
        layer.has_custom_routing = True
        state.add_layer(layer)
        state.undo_stack.clear()

        # Validation guards
        foreign_layer = Layer(img.copy())
        foreign_part = Partition([Rect(0, 0)], name="x", color="#123456")
        self.assertFalse(state.change_partition_color(foreign_layer, red_part, "#00aa00"))
        self.assertFalse(state.change_partition_color(layer, foreign_part, "#00aa00"))
        self.assertFalse(state.change_partition_color(layer, red_part, "not-a-color"))
        self.assertFalse(state.change_partition_color(layer, red_part, "#FF0000"))
        self.assertEqual(state.undo_stack.count(), 0)

        # Valid recolor preserves route, custom routing flag, and unaffected pixels.
        self.assertTrue(state.change_partition_color(layer, red_part, "#00AA55"))
        self.assertEqual(red_part.color, "#00aa55")
        self.assertEqual(red_part.name, "#00aa55_0")
        self.assertEqual(red_part.route, custom_route)
        self.assertTrue(layer.has_custom_routing)
        self.assertEqual(layer.image.pixelColor(0, 0), QColor("#00aa55"))
        self.assertEqual(layer.image.pixelColor(2, 0), QColor("#00aa55"))
        self.assertEqual(layer.image.pixelColor(1, 0), QColor("#0000ff"))

        state.undo_stack.undo()
        self.assertEqual(red_part.color, "#ff0000")
        self.assertEqual(red_part.name, "#ff0000_0")
        self.assertEqual(layer.image.pixelColor(0, 0), QColor("#ff0000"))
        self.assertEqual(red_part.route, custom_route)

        state.undo_stack.redo()
        self.assertEqual(red_part.color, "#00aa55")
        self.assertEqual(layer.image.pixelColor(2, 0), QColor("#00aa55"))

        # Single-partition TextLayer updates TextLayer.color_name on redo/undo.
        text_img = QImage(2, 2, QImage.Format.Format_ARGB32)
        text_img.fill(QColor("#112233"))
        text_layer = TextLayer(text_img)
        text_layer.color_name = "#112233"
        text_part = Partition([Rect(0, 0), Rect(1, 0)], name="#112233_0", color="#112233")
        text_layer.partitions = {"tp": text_part}
        state.add_layer(text_layer)

        self.assertTrue(state.change_partition_color(text_layer, text_part, "#445566"))
        self.assertEqual(text_layer.color_name, "#445566")
        state.undo_stack.undo()
        self.assertEqual(text_layer.color_name, "#112233")

    def test_main_window_change_color_action_wiring_and_edit_pixels_prompt_pass_through(
        self,
    ) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)

        # Disabled without open project
        self.assertFalse(win._change_partition_color_action.isEnabled())

        # Present in Partition menu and dock toolbar right after Edit Partition
        toolbar_actions = win._partitions_dock_toolbar.actions()
        self.assertEqual(
            toolbar_actions.index(win._change_partition_color_action),
            toolbar_actions.index(win._edit_partition_action) + 1,
        )
        partition_menu = next(
            act.menu()
            for act in win.menuBar().actions()
            if act.menu() is not None and "Partition" in act.text()
        )
        menu_actions = partition_menu.actions()
        self.assertEqual(
            menu_actions.index(win._change_partition_color_action),
            menu_actions.index(win._edit_partition_action) + 1,
        )

        # Populate project and select layer + partition
        state = State()
        img = QImage(2, 2, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        layer = ImageLayer(img)
        layer.properties = LayerProperties(name="Tile")
        layer.create_partitions()
        state.add_layer(layer)
        state.undo_stack.clear()

        win._create_document(state)
        QApplication.processEvents()

        # No partition selected yet -> disabled
        self.assertFalse(win._change_partition_color_action.isEnabled())

        # Select partition 0 -> enabled
        win._partition_list.setCurrentRow(0)
        QApplication.processEvents()
        self.assertTrue(win._change_partition_color_action.isEnabled())

        # Context menu includes _change_partition_color_action right after _edit_partition_action
        captured_actions: list[object] = []

        class _SpyMenu(QMenu):
            def exec(self, *_args, **_kwargs):
                captured_actions.extend(self.actions())

        with patch.object(
            main_window_mod,
            "QMenu",
            autospec=True,
            side_effect=lambda parent=None: _SpyMenu(parent),
        ):
            item_pos = win._partition_list.visualItemRect(win._partition_list.item(0)).center()
            win._on_partition_list_context_menu(item_pos)
        self.assertEqual(
            captured_actions.index(win._change_partition_color_action),
            captured_actions.index(win._edit_partition_action) + 1,
        )

        # Triggering _change_partition_color_action recolors and preserves list selection
        with patch.object(
            QColorDialog,
            "getColor",
            autospec=True,
            return_value=QColor("#22bb44"),
        ):
            win._change_partition_color_action.trigger()
        QApplication.processEvents()

        part = layer.selected_partition
        self.assertIsNotNone(part)
        self.assertEqual(part.color, "#22bb44")
        self.assertEqual(win._partition_list.currentRow(), 0)
        self.assertIn("#22bb44_0", win._partition_list.item(0).text())

        # _edit_layer_pixels passes has_custom_routing=layer.has_custom_routing
        passed_flags: list[bool] = []
        orig_ped_init = PixelEditorDialog.__init__

        def _spy_ped_init(
            dlg_self: PixelEditorDialog,
            image: QImage,
            parent=None,
            has_custom_routing: bool = True,
        ) -> None:
            passed_flags.append(has_custom_routing)
            orig_ped_init(dlg_self, image, parent, has_custom_routing=has_custom_routing)

        layer.has_custom_routing = False
        with (
            patch.object(PixelEditorDialog, "__init__", autospec=True, side_effect=_spy_ped_init),
            patch.object(
                PixelEditorDialog,
                "exec",
                autospec=True,
                return_value=QDialog.DialogCode.Rejected,
            ),
        ):
            win._edit_layer_pixels(layer)
        self.assertEqual(passed_flags, [False])


if __name__ == "__main__":
    unittest.main()
