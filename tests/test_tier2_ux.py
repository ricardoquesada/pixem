# Pixem
# Copyright 2026 - Ricardo Quesada
"""Tests for Tier 2 UX and quality-of-life improvements."""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QEvent, QObject, QPointF, QSizeF, Qt, Signal
from PySide6.QtGui import QColor, QFocusEvent, QImage, QKeyEvent, QKeySequence, QMouseEvent, QPixmap
from PySide6.QtWidgets import QApplication, QMenu

import canvas as canvas_mod
import document as document_mod
import main_window as main_window_mod
import partition_dialog as partition_dialog_mod
import state as state_mod
from canvas import Canvas, _format_transform_hud_text
from document import Document
from image_utils import create_toolbar_glyph_icon
from layer import Layer, LayerProperties
from main_window import (
    MainWindow,
    _format_partition_label,
    _format_partition_tooltip,
)
from partition import Partition
from res import rc_resources  # noqa: F401
from shape import Path, Point, Rect
from shortcuts_dialog import SHORTCUT_SECTIONS, ShortcutsDialog
from state import State
from welcome_widget import MAX_WELCOME_RECENT_FILES, WelcomeWidget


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

    def __init__(self) -> None:
        super().__init__()
        self._recent_files: list[str] = []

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
        return list(self._recent_files)

    def add_recent_file(self, filename: str) -> None:
        if filename in self._recent_files:
            self._recent_files.remove(filename)
        self._recent_files.insert(0, filename)

    def clear_recent_files(self) -> None:
        self._recent_files.clear()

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


def _make_sample_state() -> State:
    state = State()
    state.hoop_size = (5.0, 7.0)
    img = QImage(4, 2, QImage.Format.Format_ARGB32)
    img.fill(QColor("#00000000"))
    for x in range(4):
        img.setPixelColor(x, 0, QColor("#ff0000"))
        img.setPixelColor(x, 1, QColor("#0044ff"))
    layer = Layer(img)
    layer.properties = LayerProperties(name="Hero", position=(20.0, 20.0), pixel_size=(3.0, 3.0))
    layer.create_partitions(QColor(0, 0, 0, 0))
    state.add_layer(layer)
    state.undo_stack.clear()
    return state


def _send_mouse(
    target: Canvas,
    event_type: QMouseEvent.Type,
    pos: QPointF,
    button: Qt.MouseButton,
    buttons: Qt.MouseButton,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    ev = QMouseEvent(event_type, pos, pos, button, buttons, modifiers)
    QApplication.sendEvent(target, ev)


class TestTier2UxUnits(unittest.TestCase):
    """Pure unit tests for Tier 2 helpers, icons, shortcuts, welcome, and HUD formatting."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_partition_label_and_tooltip_formatting(self) -> None:
        p_no_paths = Partition([Rect(0, 0), Rect(1, 0)], name="Crimson", color="#ff0000")
        self.assertEqual(_format_partition_label(p_no_paths), "Crimson · 2 px")
        tip_no_paths = _format_partition_tooltip(p_no_paths)
        self.assertIn("#FF0000", tip_no_paths)
        self.assertIn("2", tip_no_paths)
        self.assertIn("0", tip_no_paths)

        p_one_path = Partition(
            [Rect(0, 0), Path([Point(0, 0), Point(2, 0)]), Rect(2, 0)],
            name=None,
            color="#00aa55",
        )
        self.assertEqual(_format_partition_label(p_one_path), "#00AA55 · 2 px, 1 path")

        p_multi_paths = Partition(
            [
                Rect(0, 0),
                Path([Point(0, 0), Point(1, 0)]),
                Rect(1, 0),
                Path([Point(1, 0), Point(3, 0)]),
                Rect(3, 0),
            ],
            name="Sky",
            color="#0088ff",
        )
        self.assertEqual(_format_partition_label(p_multi_paths), "Sky · 3 px, 2 paths")

    def test_toolbar_glyph_icons_and_unknown_kind(self) -> None:
        kinds = (
            "export",
            "pixel_view",
            "realistic_stitch",
            "technical_stitch",
            "jump_stitches",
            "stitch_player",
            "reorder",
            "edit_partition",
            "delete",
        )
        for kind in kinds:
            icon = create_toolbar_glyph_icon(kind)
            self.assertFalse(icon.isNull(), f"Expected non-null icon for {kind}")
            self.assertFalse(icon.pixmap(16, 16).isNull())

        with self.assertRaisesRegex(ValueError, "Unsupported toolbar glyph kind"):
            create_toolbar_glyph_icon("nonexistent_glyph")

    def test_shortcuts_dialog_sections_and_live_filter(self) -> None:
        self.assertEqual(len(SHORTCUT_SECTIONS), 5)
        dialog = ShortcutsDialog()
        self.addCleanup(dialog.close)

        self.assertEqual(dialog._tree.topLevelItemCount(), 5)
        for idx in range(dialog._tree.topLevelItemCount()):
            self.assertFalse(dialog._tree.topLevelItem(idx).isHidden())

        dialog._search_edit.setText("Optimize All Partitions")
        visible_sections = [
            dialog._tree.topLevelItem(i)
            for i in range(dialog._tree.topLevelItemCount())
            if not dialog._tree.topLevelItem(i).isHidden()
        ]
        self.assertEqual(len(visible_sections), 1)
        self.assertEqual(visible_sections[0].text(0), "Layers & Partitions")
        visible_children = [
            visible_sections[0].child(j).text(0)
            for j in range(visible_sections[0].childCount())
            if not visible_sections[0].child(j).isHidden()
        ]
        self.assertEqual(visible_children, ["Ctrl+Shift+O"])

        dialog._search_edit.clear()
        for idx in range(dialog._tree.topLevelItemCount()):
            self.assertFalse(dialog._tree.topLevelItem(idx).isHidden())

    def test_welcome_widget_recent_files_and_signals(self) -> None:
        welcome = WelcomeWidget()
        self.addCleanup(welcome.close)

        self.assertTrue(welcome._recent_header.isHidden())
        self.assertTrue(welcome._recent_list.isHidden())

        new_calls: list[bool] = []
        open_calls: list[bool] = []
        recent_calls: list[str] = []
        welcome.new_project_requested.connect(lambda: new_calls.append(True))
        welcome.open_file_requested.connect(lambda: open_calls.append(True))
        welcome.recent_file_selected.connect(recent_calls.append)

        welcome._new_button.click()
        welcome._open_button.click()
        self.assertEqual(len(new_calls), 1)
        self.assertEqual(len(open_calls), 1)

        paths = [
            "/alpha/logo.pixemproj",
            "/beta/logo.pixemproj",
            "/gamma/unique.pixemproj",
            *[f"/dir{i}/proj_{i}.pixemproj" for i in range(10)],
        ]
        welcome.set_recent_files(paths)
        self.assertFalse(welcome._recent_header.isHidden())
        self.assertFalse(welcome._recent_list.isHidden())
        self.assertEqual(welcome._recent_list.count(), MAX_WELCOME_RECENT_FILES)
        self.assertEqual(welcome._recent_list.item(0).text(), "logo.pixemproj — alpha")
        self.assertEqual(welcome._recent_list.item(1).text(), "logo.pixemproj — beta")
        self.assertEqual(welcome._recent_list.item(2).text(), "unique.pixemproj")
        self.assertEqual(welcome._recent_list.item(0).toolTip(), "/alpha/logo.pixemproj")

        welcome._recent_list.itemClicked.emit(welcome._recent_list.item(1))
        self.assertEqual(recent_calls, ["/beta/logo.pixemproj"])

        welcome.set_recent_files(())
        self.assertTrue(welcome._recent_header.isHidden())
        self.assertTrue(welcome._recent_list.isHidden())

    def test_format_transform_hud_text(self) -> None:
        state = _make_sample_state()
        layer = state.layers[0]
        self.assertIsNone(
            _format_transform_hud_text(
                Canvas.ModeStatus.IDLE, layer, QPointF(1.0, 2.0), QSizeF(3.0, 3.0), 0.0
            )
        )
        self.assertEqual(
            _format_transform_hud_text(
                Canvas.ModeStatus.MOVING, layer, QPointF(12.34, -5.66), QSizeF(3.0, 3.0), 0.0
            ),
            "X: 12.3, Y: -5.7 mm",
        )
        self.assertEqual(
            _format_transform_hud_text(
                Canvas.ModeStatus.SCALING, layer, QPointF(0.0, 0.0), QSizeF(2.5, 3.0), 0.0
            ),
            "10.0 × 6.0 mm  (2.50×3.00 mm/px)",
        )
        self.assertEqual(
            _format_transform_hud_text(
                Canvas.ModeStatus.ROTATING, layer, QPointF(0.0, 0.0), QSizeF(3.0, 3.0), 365.4
            ),
            "5°",
        )


class TestTier2UxIntegration(unittest.TestCase):
    """Integration tests covering MainWindow and Canvas Tier 2 features."""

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
                document_mod, "get_global_preferences", autospec=True, return_value=self.prefs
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
        for p in self._patchers:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patchers):
            p.stop()

    def test_physical_size_spinboxes_and_aspect_modes_with_undo(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        state = _make_sample_state()
        layer = state.layers[0]
        win._create_document(state)
        QApplication.processEvents()

        # Spinbox configuration and initial 4x2 @ 3.0mm/px -> 12.0 x 6.0 mm.
        self.assertEqual(win._layer_width_spinbox.decimals(), 1)
        self.assertAlmostEqual(win._layer_width_spinbox.singleStep(), 1.0)
        self.assertAlmostEqual(win._layer_width_spinbox.minimum(), 1.0)
        self.assertAlmostEqual(win._layer_width_spinbox.maximum(), 9999.9)
        self.assertFalse(win._layer_width_spinbox.keyboardTracking())
        self.assertFalse(win._layer_height_spinbox.keyboardTracking())
        self.assertAlmostEqual(win._layer_width_spinbox.value(), 12.0, places=1)
        self.assertAlmostEqual(win._layer_height_spinbox.value(), 6.0, places=1)

        # Square mode: setting physical width updates both pixel axes and height, in 1 undo step.
        win._layer_width_spinbox.setValue(20.0)
        self.assertAlmostEqual(layer.pixel_size.width(), 5.0, places=3)
        self.assertAlmostEqual(layer.pixel_size.height(), 5.0, places=3)
        self.assertAlmostEqual(win._layer_height_spinbox.value(), 10.0, places=1)
        self.assertEqual(state.undo_stack.count(), 1)

        state.undo_stack.undo()
        self.assertAlmostEqual(layer.pixel_size.width(), 3.0, places=3)
        self.assertAlmostEqual(win._layer_width_spinbox.value(), 12.0, places=1)
        state.undo_stack.clear()

        # VGA / NTSC mode: editing physical height derives pixel width as px_h / 1.2.
        win._pixel_aspect_ratio_combo.setCurrentText("VGA / NTSC")
        state.undo_stack.clear()
        win._layer_height_spinbox.setValue(12.0)
        self.assertAlmostEqual(layer.pixel_size.height(), 6.0, places=3)
        self.assertAlmostEqual(layer.pixel_size.width(), 5.0, places=3)
        self.assertAlmostEqual(win._layer_width_spinbox.value(), 20.0, places=1)

        # Freeform mode: width and height edit independently.
        win._pixel_aspect_ratio_combo.setCurrentText("Freeform")
        prev_px_h = layer.pixel_size.height()
        win._layer_width_spinbox.setValue(16.0)
        self.assertAlmostEqual(layer.pixel_size.width(), 4.0, places=3)
        self.assertAlmostEqual(layer.pixel_size.height(), prev_px_h, places=3)

        # Image pixel dimension change refreshes physical size spinboxes.
        new_img = QImage(8, 4, QImage.Format.Format_ARGB32)
        new_img.fill(QColor("#ff0000"))
        state.update_layer_image_and_partitions(layer, new_img, layer.partitions)
        self.assertAlmostEqual(win._layer_width_spinbox.value(), 8 * layer.pixel_size.width(), 1)
        self.assertAlmostEqual(win._layer_height_spinbox.value(), 4 * layer.pixel_size.height(), 1)

    def test_aspect_ratio_aware_corner_scaling(self) -> None:
        state = _make_sample_state()
        layer = state.layers[0]
        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        self.addCleanup(canvas.close)
        canvas.resize(800, 600)

        # 1) Default Square mode locks 1:1 aspect ratio on asymmetric corner drag.
        handles = canvas._get_layer_handles(layer)
        br_px = canvas.world_to_screen(handles[Canvas.HandleType.BOTTOM_RIGHT])
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonPress,
            br_px,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            br_px + QPointF(40.0, 10.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonRelease,
            br_px + QPointF(40.0, 10.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
        self.assertAlmostEqual(layer.pixel_size.width(), layer.pixel_size.height(), places=3)
        self.assertEqual(layer.properties.pixel_aspect_ratio_mode, "Square")

        # 2) Holding Shift on Square mode unlocks aspect and switches mode to Freeform.
        handles = canvas._get_layer_handles(layer)
        br_px = canvas.world_to_screen(handles[Canvas.HandleType.BOTTOM_RIGHT])
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonPress,
            br_px,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ShiftModifier,
        )
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            br_px + QPointF(60.0, 5.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ShiftModifier,
        )
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonRelease,
            br_px + QPointF(60.0, 5.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ShiftModifier,
        )
        self.assertNotAlmostEqual(layer.pixel_size.width(), layer.pixel_size.height(), places=2)
        self.assertEqual(layer.properties.pixel_aspect_ratio_mode, "Freeform")

        # 3) Freeform mode without Shift scales freely, while Shift locks aspect ratio.
        handles = canvas._get_layer_handles(layer)
        br_px = canvas.world_to_screen(handles[Canvas.HandleType.BOTTOM_RIGHT])
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonPress,
            br_px,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            br_px + QPointF(10.0, 40.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonRelease,
            br_px + QPointF(10.0, 40.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
        self.assertEqual(layer.properties.pixel_aspect_ratio_mode, "Freeform")

        orig_ratio = (layer.image.width() * layer.pixel_size.width()) / (
            layer.image.height() * layer.pixel_size.height()
        )
        handles = canvas._get_layer_handles(layer)
        br_px = canvas.world_to_screen(handles[Canvas.HandleType.BOTTOM_RIGHT])
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonPress,
            br_px,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ShiftModifier,
        )
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            br_px + QPointF(50.0, 10.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ShiftModifier,
        )
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonRelease,
            br_px + QPointF(50.0, 10.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ShiftModifier,
        )
        new_ratio = (layer.image.width() * layer.pixel_size.width()) / (
            layer.image.height() * layer.pixel_size.height()
        )
        self.assertAlmostEqual(new_ratio, orig_ratio, places=2)

    def test_docks_rich_partitions_and_optimize_all(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)

        # Dock footer toolbars contain expected actions with icons.
        layer_tb_actions = win._layers_dock_toolbar.actions()
        for expected in (
            win._add_image_layer_action,
            win._add_text_layer_action,
            win._duplicate_layer_action,
            win._delete_layer_action,
        ):
            self.assertIn(expected, layer_tb_actions)

        part_tb_actions = win._partitions_dock_toolbar.actions()
        for expected in (
            win._edit_partition_action,
            win._optimize_all_partitions_action,
            win._reorder_partitions_action,
            win._delete_partition_action,
        ):
            self.assertIn(expected, part_tb_actions)
            self.assertFalse(expected.icon().isNull())

        # Empty state disables optimize all.
        self.assertFalse(win._optimize_all_partitions_action.isEnabled())

        # Create a 5x1 image: red at x=0 and x=4, green cover at x=1,2,3.
        state = State()
        img = QImage(5, 1, QImage.Format.Format_ARGB32)
        img.setPixelColor(0, 0, QColor("#ff0000"))
        img.setPixelColor(1, 0, QColor("#00ff00"))
        img.setPixelColor(2, 0, QColor("#00ff00"))
        img.setPixelColor(3, 0, QColor("#00ff00"))
        img.setPixelColor(4, 0, QColor("#ff0000"))
        layer = Layer(img)
        layer.properties = LayerProperties(name="BridgeLayer", pixel_size=(3.0, 3.0))
        layer._partitions = {
            "p_red": Partition([Rect(0, 0), Rect(4, 0)], name="Red", color="#ff0000"),
            "p_green": Partition(
                [Rect(1, 0), Rect(2, 0), Rect(3, 0)], name="Green", color="#00ff00"
            ),
        }
        state.add_layer(layer)
        state.undo_stack.clear()

        win._create_document(state)
        QApplication.processEvents()

        self.assertTrue(win._optimize_all_partitions_action.isEnabled())
        self.assertEqual(win._partition_list.count(), 2)
        first_item = win._partition_list.item(0)
        self.assertIn("2 px", first_item.text())
        self.assertIn("#FF0000", first_item.toolTip())

        # Optimize all routes: inserts covered bridge under green in a single undoable step.
        win._on_partition_optimize_all()
        self.assertEqual(state.undo_stack.count(), 1)
        self.assertIn("Optimized", win.statusBar().currentMessage())
        red_part = next(iter(layer.partitions.values()))
        self.assertTrue(any(isinstance(s, Path) for s in red_part.route))
        self.assertIn("1 path", win._partition_list.item(0).text())

        # Second optimize is a no-op with no new undo command.
        win._on_partition_optimize_all()
        self.assertEqual(state.undo_stack.count(), 1)
        self.assertIn("already optimized", win.statusBar().currentMessage())

        # Undo restores unoptimized routes and refreshes partition list label.
        state.undo_stack.undo()
        red_part_restored = next(iter(layer.partitions.values()))
        self.assertFalse(any(isinstance(s, Path) for s in red_part_restored.route))
        self.assertNotIn("path", win._partition_list.item(0).text())

        # Single-partition route update refreshes item label & tooltip in place.
        new_route = [Rect(0, 0), Path([Point(0, 0), Point(4, 0)]), Rect(4, 0)]
        state.update_partition_route(layer, red_part_restored, new_route)
        self.assertIn("1 path", win._partition_list.item(0).text())
        self.assertIn("Connecting paths: 1", win._partition_list.item(0).toolTip())

    def test_toolbar_cleanup_help_shortcuts_and_welcome_stack(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)

        # Empty-state shows WelcomeWidget.
        self.assertIs(win._central_stack.currentWidget(), win._welcome_widget)

        # Toolbar has _export_action after _save_action and omits _canvas_mode_move_action.
        tb_actions = win._toolbar.actions()
        save_idx = tb_actions.index(win._save_action)
        self.assertIs(tb_actions[save_idx + 1], win._export_action)
        self.assertNotIn(win._canvas_mode_move_action, tb_actions)

        for action in (
            win._export_action,
            win._pixel_view_action,
            win._realistic_stitch_view_action,
            win._technical_stitch_view_action,
            win._show_jump_stitches_action,
            win._show_stitch_player_action,
        ):
            self.assertFalse(action.icon().isNull())
            self.assertTrue(bool(action.toolTip()))

        # Help menu contains Keyboard Shortcuts... (F1) before About.
        help_menu = None
        for action in win.menuBar().actions():
            menu = action.menu()
            if isinstance(menu, QMenu) and win.about_action in menu.actions():
                help_menu = menu
                break
        self.assertIsNotNone(help_menu)
        assert help_menu is not None
        help_actions = help_menu.actions()
        self.assertIn(win._shortcuts_action, help_actions)
        self.assertLess(
            help_actions.index(win._shortcuts_action),
            help_actions.index(win.about_action),
        )
        self.assertEqual(win._shortcuts_action.shortcut(), QKeySequence("F1"))

        with patch.object(ShortcutsDialog, "exec", autospec=True, return_value=0) as mock_exec:
            win._on_show_shortcuts_dialog()
            mock_exec.assert_called_once()

        # Opening a document switches stack to _tab_widget; closing last returns to _welcome_widget.
        win._on_new_project()
        QApplication.processEvents()
        self.assertIs(win._central_stack.currentWidget(), win._tab_widget)

        win._on_tab_close_requested(0)
        QApplication.processEvents()
        self.assertEqual(win._tab_widget.count(), 0)
        self.assertIs(win._central_stack.currentWidget(), win._welcome_widget)

    def test_live_transform_hud_lifecycle_and_offscreen_exclusion(self) -> None:
        state = _make_sample_state()
        layer = state.layers[0]
        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        self.addCleanup(canvas.close)
        canvas.resize(800, 600)

        self.assertIsNone(canvas.active_transform_hud_text)

        # MOVING updates HUD text and clears on Escape.
        start_px = canvas.world_to_screen(QPointF(24.0, 22.0))
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonPress,
            start_px,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            start_px + QPointF(25.0, 10.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        hud_move = canvas.active_transform_hud_text
        self.assertIsNotNone(hud_move)
        assert hud_move is not None
        self.assertIn("mm", hud_move)

        # Offscreen render_to_qimage must NEVER paint HUD pill.
        with patch.object(canvas, "_draw_transform_hud", autospec=True) as spy_hud:
            offscreen = canvas.render_to_qimage()
            self.assertIsNotNone(offscreen)
            spy_hud.assert_not_called()

        # Widget/QPixmap paint with show_handles=True DOES paint HUD pill.
        widget_pixmap = QPixmap(canvas.size())
        with patch.object(canvas, "_draw_transform_hud", autospec=True) as spy_hud:
            canvas._paint_to_qimage(widget_pixmap, True, True, True, show_handles=True)
            spy_hud.assert_called_once()

        # Cancel via Escape clears HUD.
        ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(canvas, ev)
        self.assertIsNone(canvas.active_transform_hud_text)
        self.assertIsNone(canvas._hud_cursor_px)

        # ROTATING updates HUD and clears on focusOutEvent.
        handles = canvas._get_layer_handles(layer)
        rot_px = canvas.world_to_screen(handles[Canvas.HandleType.ROTATION])
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonPress,
            rot_px,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            rot_px + QPointF(20.0, 15.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        hud_rot = canvas.active_transform_hud_text
        self.assertIsNotNone(hud_rot)
        assert hud_rot is not None
        self.assertTrue(hud_rot.endswith("°"))

        canvas.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        self.assertIsNone(canvas.active_transform_hud_text)
        self.assertIsNone(canvas._hud_cursor_px)


if __name__ == "__main__":
    unittest.main()
