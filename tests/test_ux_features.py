# Pixem
# Copyright 2026 - Ricardo Quesada
"""Tests for Pixem UX features.

Covers rulers, Space+Drag panning, nudging, peek, shuttles, Follow Needle,
stitch inspector, drag-and-drop, and context menus.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QMimeData, QObject, QPoint, QPointF, Qt, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QDragEnterEvent,
    QDropEvent,
    QFocusEvent,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
)
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

import canvas as canvas_mod
import document as document_mod
import main_window as main_window_mod
import partition_dialog as partition_dialog_mod
import state as state_mod
from canvas import NUDGE_SHIFT_STEP_MM, NUDGE_STEP_MM, Canvas, ViewMode
from document import Document
from embroidery.model import ColorBlock, Stitch, StitchCommand, StitchPlan, StitchRun, ThreadSpec
from layer import ImageLayer, Layer, LayerProperties, TextLayer
from main_window import MainWindow, _default_image_layer_name, _default_text_layer_name
from partition import Partition
from partition_dialog import PartitionDialog
from pixel_editor_dialog import PixelEditorDialog
from res import rc_resources  # noqa: F401
from rulers import RULER_THICKNESS_PX, CanvasRuler, choose_ruler_step, format_ruler_label
from shape import Rect
from state import State
from stitch_inspector import inspect_stitch_at


class _HermeticPrefs(QObject):
    """Isolated preferences double so GUI tests never touch user QSettings."""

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
        self._hoop_visible = True
        self._rulers_visible = True
        self._ruler_unit = "mm"
        self._last_project_dir = ""
        self._last_image_dir = ""

    def get_hoop_size(self) -> tuple[float, float]:
        return (5.0, 7.0)

    def get_hoop_color_name(self) -> str:
        return "#ff0000"

    def get_hoop_visible(self) -> bool:
        return self._hoop_visible

    def set_hoop_visible(self, visible: bool) -> None:
        flag = bool(visible)
        if flag != self._hoop_visible:
            self._hoop_visible = flag
            self.hoop_visible_changed.emit(flag)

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
        return self._rulers_visible

    def set_rulers_visible(self, visible: bool) -> None:
        flag = bool(visible)
        if flag != self._rulers_visible:
            self._rulers_visible = flag
            self.rulers_visible_changed.emit(flag)

    def get_ruler_unit(self) -> str:
        return self._ruler_unit

    def set_ruler_unit(self, unit: str) -> None:
        norm = unit if unit in ("mm", "in") else "mm"
        if norm != self._ruler_unit:
            self._ruler_unit = norm
            self.ruler_unit_changed.emit(norm)

    def get_open_file_on_startup(self) -> bool:
        return False

    def get_recent_files(self) -> list[str]:
        return []

    def add_recent_file(self, filename: str) -> None:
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
        return (
            self._last_project_dir
            if self._last_project_dir and os.path.isdir(self._last_project_dir)
            else ""
        )

    def set_last_project_dir(self, directory: str) -> None:
        if directory and os.path.isdir(directory):
            self._last_project_dir = directory

    def get_last_image_dir(self) -> str:
        return (
            self._last_image_dir
            if self._last_image_dir and os.path.isdir(self._last_image_dir)
            else ""
        )

    def set_last_image_dir(self, directory: str) -> None:
        if directory and os.path.isdir(directory):
            self._last_image_dir = directory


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


def _send_key(
    target,
    event_type: QKeyEvent.Type,
    key: Qt.Key,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    text: str = "",
) -> None:
    ev = QKeyEvent(event_type, key, modifiers, text)
    QApplication.sendEvent(target, ev)


def _send_mouse(
    target,
    event_type: QMouseEvent.Type,
    pos: QPointF,
    button: Qt.MouseButton,
    buttons: Qt.MouseButton,
) -> None:
    ev = QMouseEvent(event_type, pos, pos, button, buttons, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(target, ev)


class TestRulersAndStitchInspectorUnits(unittest.TestCase):
    """Pure logic tests for physical rulers and stitch hit-testing."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_choose_ruler_step_and_label_formatting(self) -> None:
        step_mm, sub_mm = choose_ruler_step(5.0, "mm")
        self.assertGreaterEqual(step_mm * 5.0, 48.0)
        self.assertGreaterEqual(sub_mm, 2)

        step_hi, _ = choose_ruler_step(60.0, "mm")
        self.assertEqual(step_hi, 1.0)

        step_in, sub_in = choose_ruler_step(5.0, "in")
        self.assertGreaterEqual(step_in * 25.4 * 5.0, 56.0)
        self.assertGreaterEqual(sub_in, 2)

        self.assertEqual(format_ruler_label(0.0, "mm"), "0")
        self.assertEqual(format_ruler_label(10.0, "mm"), "10")
        self.assertEqual(format_ruler_label(0.5, "in"), "0.5")
        self.assertEqual(format_ruler_label(0.125, "in"), "0.125")

    def test_canvas_ruler_painting_and_cursor_tracking(self) -> None:
        ruler = CanvasRuler(Qt.Orientation.Horizontal)
        ruler.resize(300, RULER_THICKNESS_PX)
        ruler.set_scale(10.0)
        ruler.set_scroll_offset(20)
        ruler.set_unit("in")
        ruler.set_cursor_mm(12.5)
        ruler.repaint()
        self.assertEqual(ruler.unit, "in")
        self.assertAlmostEqual(ruler.scale_px_per_mm, 10.0)
        self.assertEqual(ruler.scroll_offset_px, 20)
        self.assertAlmostEqual(ruler.cursor_mm, 12.5)

    def test_inspect_stitch_at_hits_closest_and_respects_cutoff(self) -> None:
        plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=ThreadSpec(hex_color="#ff0000", rgb=(255, 0, 0), name="Crimson"),
                    layer_uuid="layer-1",
                    partition_uuids=("part-1",),
                    runs=[
                        StitchRun(
                            stitches=[
                                Stitch(10.0, 10.0, StitchCommand.STITCH),
                                Stitch(14.0, 10.0, StitchCommand.STITCH),
                                Stitch(14.0, 13.0, StitchCommand.STITCH),
                            ],
                            is_underlay=False,
                            partition_uuid="part-1",
                        )
                    ],
                )
            ],
        )

        hit = inspect_stitch_at(plan, 12.0, 10.2, max_distance_mm=1.0)
        self.assertIsNotNone(hit)
        self.assertEqual(hit.thread_name, "Crimson")
        self.assertEqual(hit.stitch_index, 2)
        self.assertEqual(hit.total_stitches, 3)
        self.assertAlmostEqual(hit.length_mm, 4.0)
        self.assertEqual(hit.layer_uuid, "layer-1")
        self.assertEqual(hit.partition_uuid, "part-1")

        # Simulator cutoff at 2 excludes segment 2->3
        hit_third = inspect_stitch_at(plan, 14.1, 12.0, max_distance_mm=1.0, max_stitches=2)
        self.assertIsNone(hit_third)
        hit_third_visible = inspect_stitch_at(plan, 14.1, 12.0, max_distance_mm=1.0, max_stitches=3)
        self.assertIsNotNone(hit_third_visible)
        self.assertEqual(hit_third_visible.stitch_index, 3)

        self.assertIsNone(inspect_stitch_at(plan, 50.0, 50.0, max_distance_mm=1.0))

    def test_inspect_stitch_at_single_stitch_truncation_and_tiebreak(self) -> None:
        plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=ThreadSpec(hex_color="#ff0000", rgb=(255, 0, 0), name="Red"),
                    layer_uuid="layer-1",
                    partition_uuids=("part-1",),
                    runs=[
                        StitchRun(
                            stitches=[Stitch(5.0, 5.0, StitchCommand.STITCH)],
                            is_underlay=False,
                            partition_uuid="part-1",
                        )
                    ],
                ),
                ColorBlock(
                    color_hex="#0000ff",
                    thread=ThreadSpec(hex_color="#0000ff", rgb=(0, 0, 255), name="Blue"),
                    layer_uuid="layer-2",
                    partition_uuids=("part-2",),
                    runs=[
                        StitchRun(
                            stitches=[
                                Stitch(20.0, 20.0, StitchCommand.STITCH),
                                Stitch(24.0, 20.0, StitchCommand.STITCH),
                            ],
                            is_underlay=False,
                            partition_uuid="part-2",
                        )
                    ],
                ),
            ],
        )

        single_hit = inspect_stitch_at(plan, 5.2, 5.0, max_distance_mm=1.0)
        self.assertIsNotNone(single_hit)
        assert single_hit is not None
        self.assertEqual(single_hit.stitch_index, 1)
        self.assertEqual(single_hit.length_mm, 0.0)

        # Limiting a 2-stitch run to 1 stitch leaves its single penetration point.
        truncated_hit = inspect_stitch_at(plan, 20.1, 20.0, max_distance_mm=1.0, max_stitches=2)
        self.assertIsNotNone(truncated_hit)
        assert truncated_hit is not None
        self.assertEqual(truncated_hit.stitch_index, 2)
        self.assertEqual(truncated_hit.thread_name, "Blue")
        self.assertEqual(truncated_hit.length_mm, 0.0)
        self.assertIsNone(inspect_stitch_at(plan, 23.0, 20.0, max_distance_mm=1.0, max_stitches=2))


def _cleanup_window(win: MainWindow) -> None:
    for idx in range(win._tab_widget.count()):
        widget = win._tab_widget.widget(idx)
        if isinstance(widget, Document):
            widget.state.undo_stack.clear()
            widget.cleanup()
    win.close()


class TestUxWorkflowsIntegration(unittest.TestCase):
    """Integration tests across dialogs, Document, Canvas, and MainWindow."""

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

    def test_space_drag_pan_in_partition_and_pixel_dialogs(self) -> None:
        img = QImage(64, 64, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))

        # 1. PartitionDialog Space+LeftDrag pans free camera without mutating undo stack
        part = Partition([Rect(0, 0)], name="Red", color="#ff0000")
        pd = PartitionDialog(img, part)
        pd.resize(300, 260)
        pd.show()
        self.addCleanup(pd.close)
        QApplication.processEvents()

        w = pd._image_widget
        start_center = w.view_center
        _send_key(w, QKeyEvent.Type.KeyPress, Qt.Key.Key_Space)
        _send_mouse(
            w,
            QMouseEvent.Type.MouseButtonPress,
            QPointF(120, 120),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            w,
            QMouseEvent.Type.MouseMove,
            QPointF(90, 95),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            w,
            QMouseEvent.Type.MouseButtonRelease,
            QPointF(90, 95),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
        _send_key(w, QKeyEvent.Type.KeyRelease, Qt.Key.Key_Space)

        zoom = w.zoom_factor
        self.assertAlmostEqual(w.view_center.x(), start_center.x() + 30.0 / zoom, places=5)
        self.assertAlmostEqual(w.view_center.y(), start_center.y() + 25.0 / zoom, places=5)
        self.assertEqual(pd.undo_stack.count(), 0)

        # 2. PixelEditorDialog Space+LeftDrag pans free camera without drawing pixels
        ped = PixelEditorDialog(img)
        ped.resize(300, 260)
        ped.show()
        self.addCleanup(ped.close)
        QApplication.processEvents()

        pw = ped._image_widget
        p_start_center = pw.view_center
        pw.set_active_color(QColor("#00ff00"))
        _send_key(pw, QKeyEvent.Type.KeyPress, Qt.Key.Key_Space)
        _send_mouse(
            pw,
            QMouseEvent.Type.MouseButtonPress,
            QPointF(100, 100),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            pw,
            QMouseEvent.Type.MouseMove,
            QPointF(75, 80),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        _send_mouse(
            pw,
            QMouseEvent.Type.MouseButtonRelease,
            QPointF(75, 80),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
        _send_key(pw, QKeyEvent.Type.KeyRelease, Qt.Key.Key_Space)

        pzoom = pw.zoom_factor
        self.assertAlmostEqual(pw.view_center.x(), p_start_center.x() + 25.0 / pzoom, places=5)
        self.assertAlmostEqual(pw.view_center.y(), p_start_center.y() + 20.0 / pzoom, places=5)
        self.assertEqual(ped.undo_stack.count(), 0)

    def test_arrow_key_nudging_coalesces_undo_and_supports_shift(self) -> None:
        state = _make_sample_state()
        layer = state.selected_layer
        self.assertIsNotNone(layer)
        start_x = layer.position.x()
        start_y = layer.position.y()

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)

        _send_key(canvas, QKeyEvent.Type.KeyPress, Qt.Key.Key_Right)
        _send_key(canvas, QKeyEvent.Type.KeyPress, Qt.Key.Key_Right)
        _send_key(
            canvas, QKeyEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier
        )

        self.assertAlmostEqual(layer.position.x(), start_x + 2 * NUDGE_STEP_MM)
        self.assertAlmostEqual(layer.position.y(), start_y + NUDGE_SHIFT_STEP_MM)
        self.assertEqual(state.undo_stack.count(), 1)

        state.undo_stack.undo()
        self.assertAlmostEqual(layer.position.x(), start_x)
        self.assertAlmostEqual(layer.position.y(), start_y)

    def test_quick_peek_toggles_pixel_preview_without_changing_view_mode(self) -> None:
        state = _make_sample_state()
        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        canvas.view_mode = ViewMode.REALISTIC_STITCH
        self.assertFalse(canvas.is_quick_peeking)

        _send_key(canvas, QKeyEvent.Type.KeyPress, Qt.Key.Key_QuoteLeft)
        self.assertTrue(canvas.is_quick_peeking)
        self.assertEqual(canvas.view_mode, ViewMode.REALISTIC_STITCH)

        _send_key(canvas, QKeyEvent.Type.KeyRelease, Qt.Key.Key_QuoteLeft)
        self.assertFalse(canvas.is_quick_peeking)

        _send_key(canvas, QKeyEvent.Type.KeyPress, Qt.Key.Key_QuoteLeft)
        self.assertTrue(canvas.is_quick_peeking)
        QApplication.sendEvent(canvas, QFocusEvent(QFocusEvent.Type.FocusOut))
        self.assertFalse(canvas.is_quick_peeking)

    def test_follow_needle_auto_scrolls_when_needle_leaves_viewport_deadzone(self) -> None:
        state = _make_sample_state()
        layer = state.layers[0]
        layer.properties = LayerProperties(
            name="Hero", position=(50.0, 50.0), pixel_size=(3.0, 3.0)
        )

        doc = Document(state)
        doc.resize(300, 260)
        doc.view_mode = ViewMode.REALISTIC_STITCH
        doc.show()
        self.addCleanup(doc.cleanup)
        self.addCleanup(doc.close)

        doc.stitch_cache.ensure_up_to_date(state)
        doc.canvas.set_zoom_factor(6.0)
        doc.set_stitch_player_visible(True)
        QApplication.processEvents()

        doc.canvas.set_view_center_mm(QPointF(0.0, 0.0))
        QApplication.processEvents()

        doc.stitch_player.set_follow_needle(True)
        self.assertTrue(doc.canvas.follow_needle)

        # Layer sits at (50mm, 50mm) -> at 6.0x zoom (30 px/mm), needle is outside the
        # (0, 0)-centered viewport, so seeking to stitch 1 must pan the camera toward (50, 50).
        doc.stitch_player.seek(1)
        QApplication.processEvents()
        self.assertGreater(doc.canvas.view_center_mm.x(), 20.0)
        self.assertGreater(doc.canvas.view_center_mm.y(), 20.0)

        # Active user panning suppresses Follow Needle camera adjustments.
        saved_center = doc.canvas.view_center_mm
        doc.canvas._pan_last_pos = QPointF(0.0, 0.0)
        doc.canvas.ensure_world_point_visible(10.0, 10.0)
        doc.canvas._pan_last_pos = None
        self.assertEqual(doc.canvas.view_center_mm, saved_center)

    def test_main_window_rulers_shuttles_inspector_context_menu_and_dnd(self) -> None:
        win = MainWindow()
        win.resize(960, 700)
        win.show()
        self.addCleanup(_cleanup_window, win)

        state = _make_sample_state()
        doc = win._create_document(state)
        QApplication.processEvents()

        # 1. Rulers & Ctrl+R toggle + unit toggle
        self.assertTrue(doc.rulers_visible)
        self.assertEqual(doc.ruler_unit, "mm")
        win._show_rulers_action.trigger()
        self.assertFalse(doc.rulers_visible)
        win._show_rulers_action.trigger()
        self.assertTrue(doc.rulers_visible)
        doc._ruler_corner.click()
        self.assertEqual(doc.ruler_unit, "in")

        # 2. Underlay shortcut Ctrl+U
        self.assertEqual(win._show_pixel_underlay_action.shortcut().toString(), "Ctrl+U")
        win._show_pixel_underlay_action.trigger()
        self.assertTrue(doc.show_pixel_underlay_in_stitch_view)

        # 3. Simulator shuttle shortcuts (no-op when hidden, active when shown)
        doc.stitch_cache.ensure_up_to_date(state)
        doc.view_mode = ViewMode.REALISTIC_STITCH
        win._on_sim_step_next()
        self.assertEqual(doc.stitch_player.current_stitch, 0)

        win._show_stitch_player_action.setChecked(True)
        win._on_toggle_stitch_player(True)
        self.assertTrue(doc.stitch_player_visible)
        win._on_sim_step_next()
        self.assertEqual(doc.stitch_player.current_stitch, 1)
        win._on_sim_step_next_10()
        self.assertEqual(doc.stitch_player.current_stitch, 11)
        win._on_sim_step_prev_10()
        self.assertEqual(doc.stitch_player.current_stitch, 1)
        win._on_sim_step_prev()
        self.assertEqual(doc.stitch_player.current_stitch, 0)
        win._on_sim_next_color()
        self.assertGreater(doc.stitch_player.current_stitch, 0)
        win._on_sim_prev_color()
        self.assertEqual(doc.stitch_player.current_stitch, 0)
        initial_speed = doc.stitch_player.speed_multiplier
        win._on_sim_speed_up()
        self.assertGreater(doc.stitch_player.speed_multiplier, initial_speed)
        win._on_sim_speed_down()
        self.assertAlmostEqual(doc.stitch_player.speed_multiplier, initial_speed)

        # 4. Hover stitch inspector updates status bar in stitch mode and clears in pixel mode
        win._on_toggle_stitch_player(False)
        plan = doc.stitch_cache.plan
        self.assertIsNotNone(plan)
        first_stitch = plan.blocks[0].runs[0].stitches[0]
        doc.canvas._emit_cursor_position(
            doc.canvas.world_to_screen(QPointF(first_stitch.x_mm, first_stitch.y_mm))
        )
        self.assertIn("Stitch #", win._cursor_position_label.text())
        self.assertIn("Hero", win._cursor_position_label.text())

        doc.view_mode = ViewMode.PIXEL
        self.assertNotIn("Stitch #", win._cursor_position_label.text())

        # 5. Context menu builder + Canvas.contextMenuEvent signal
        layer = state.selected_layer
        menu, tags = win._build_layer_context_menu(layer)
        action_texts = [a.text() for a in menu.actions() if not a.isSeparator()]
        self.assertIn("Duplicate Layer", action_texts)
        self.assertIn("Hide Layer", action_texts)
        self.assertIn("toggle_visible", tags.values())

        text_layer = TextLayer("Hi", ":/fonts/petscii-charset.bin", "#ffffff")
        tmenu, ttags = win._build_layer_context_menu(text_layer)
        self.assertIn("edit_text", ttags.values())
        self.assertIn("Edit Text...", [a.text() for a in tmenu.actions() if not a.isSeparator()])

        emitted_ctx: list[str | None] = []

        def _record_ctx(_gpos, luuid) -> None:
            emitted_ctx.append(luuid)

        doc.canvas.canvas_context_menu_requested.disconnect(win._on_canvas_context_menu)
        doc.canvas.canvas_context_menu_requested.connect(_record_ctx)
        layer_px = doc.canvas.world_to_screen(
            QPointF(layer.position.x() + 1.0, layer.position.y() + 1.0)
        ).toPoint()
        ctx_ev = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse,
            layer_px,
            doc.canvas.mapToGlobal(layer_px),
        )
        doc.canvas.contextMenuEvent(ctx_ev)
        doc.canvas.canvas_context_menu_requested.disconnect(_record_ctx)
        doc.canvas.canvas_context_menu_requested.connect(win._on_canvas_context_menu)
        self.assertEqual(emitted_ctx, [layer.uuid])

        # 6. Drag-and-drop image import & rejection of unsupported files
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_path = os.path.join(tmpdir, "notes.txt")
            with open(bad_path, "w", encoding="utf-8") as fh:
                fh.write("hello")
            bad_mime = QMimeData()
            bad_mime.setUrls([QUrl.fromLocalFile(bad_path)])
            self.assertEqual(win._extract_droppable_paths(bad_mime), [])

            png_path = os.path.join(tmpdir, "dropped.png")
            drop_img = QImage(4, 4, QImage.Format.Format_ARGB32)
            drop_img.fill(QColor("#22cc44"))
            drop_img.save(png_path, "PNG")

            good_mime = QMimeData()
            good_mime.setUrls([QUrl.fromLocalFile(png_path)])
            drag_ev = QDragEnterEvent(
                QPoint(200, 200),
                Qt.DropAction.CopyAction,
                good_mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            win.dragEnterEvent(drag_ev)
            self.assertTrue(drag_ev.isAccepted())

            before_layers = len(state.layers)
            drop_ev = QDropEvent(
                QPointF(doc.canvas.mapTo(win, QPoint(250, 220))),
                Qt.DropAction.CopyAction,
                good_mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            win.dropEvent(drop_ev)
            self.assertTrue(drop_ev.isAccepted())

            deadline = time.monotonic() + 3.0
            while len(state.layers) == before_layers and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.01)

            self.assertEqual(len(state.layers), before_layers + 1)
            self.assertIsInstance(state.layers[-1], ImageLayer)

    def test_export_dialogs_preserve_uppercase_ext_and_alert_on_failure(self) -> None:
        state = _make_sample_state()
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        win._create_document(state, None)

        with tempfile.TemporaryDirectory() as tmpdir:
            png_target = os.path.join(tmpdir, "missing_dir", "SPRITE.PNG")
            with (
                patch.object(
                    QFileDialog,
                    "getSaveFileName",
                    autospec=True,
                    return_value=(png_target, "PNG (*.png)"),
                ),
                patch.object(QMessageBox, "critical", autospec=True) as mock_crit,
            ):
                win._on_export_to_png_as()
            mock_crit.assert_called_once()
            self.assertIn("SPRITE.PNG", mock_crit.call_args.args[2])
            self.assertNotIn("SPRITE.PNG.png", mock_crit.call_args.args[2])

            svg_target = os.path.join(tmpdir, "missing_dir", "OUT.SVG")
            with (
                patch.object(
                    QFileDialog,
                    "getSaveFileName",
                    autospec=True,
                    return_value=(svg_target, "SVG (*.svg)"),
                ),
                patch.object(QMessageBox, "critical", autospec=True) as mock_crit_svg,
            ):
                win._on_export_legacy_svg()
            mock_crit_svg.assert_called_once()
            self.assertIn("OUT.SVG", mock_crit_svg.call_args.args[2])
            self.assertNotIn("OUT.SVG.svg", mock_crit_svg.call_args.args[2])

    def test_primary_screen_none_guards_do_not_crash(self) -> None:
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        part = Partition([Rect(0, 0)], name="Red", color="#ff0000")

        with patch.object(QGuiApplication, "primaryScreen", autospec=True, return_value=None):
            win = MainWindow()
            self.addCleanup(_cleanup_window, win)
            win._on_reset_layout()

            ped = PixelEditorDialog(img)
            self.addCleanup(ped.close)
            ped._resize_dialog()

            pd = PartitionDialog(img, part)
            self.addCleanup(pd.close)
            pd._resize_dialog()

    def test_show_hoop_action_toggles_open_document_and_syncs_tabs(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)

        # Without an open document, toggling updates global preferences.
        win._show_hoop_action.trigger()
        self.assertFalse(self.prefs.get_hoop_visible())
        win._show_hoop_action.trigger()
        self.assertTrue(self.prefs.get_hoop_visible())

        state1 = _make_sample_state()
        doc1 = win._create_document(state1)
        state2 = _make_sample_state()
        doc2 = win._create_document(state2)
        QApplication.processEvents()

        self.assertTrue(doc2.state.hoop_visible)
        self.assertTrue(win._show_hoop_action.isChecked())

        win._show_hoop_action.trigger()
        self.assertFalse(doc2.state.hoop_visible)
        self.assertFalse(doc2.canvas._cached_hoop_visible)

        # Switching back to doc1 syncs action checkmark to doc1's hoop_visible (True).
        win._tab_widget.setCurrentWidget(doc1)
        self.assertTrue(win._show_hoop_action.isChecked())
        win._tab_widget.setCurrentWidget(doc2)
        self.assertFalse(win._show_hoop_action.isChecked())

    def test_hidden_layer_handles_ignored_hover_cursors_and_escape_cancels_drag(self) -> None:
        state = _make_sample_state()
        layer = state.selected_layer
        self.assertIsNotNone(layer)
        if layer is None:
            self.fail("Expected a selected layer in sample state")

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        canvas.resize(600, 500)

        # Hovering corner handle sets diagonal resize cursor; rotation handle sets pointing hand.
        handles = canvas._get_layer_handles(layer)
        top_left_px = canvas.world_to_screen(handles[Canvas.HandleType.TOP_LEFT])
        rotation_px = canvas.world_to_screen(handles[Canvas.HandleType.ROTATION])
        inside_px = canvas.world_to_screen(
            QPointF(layer.position.x() + 2.0, layer.position.y() + 1.0)
        )
        outside_px = canvas.world_to_screen(QPointF(-5.0, -5.0))

        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            top_left_px,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
        )
        self.assertEqual(canvas.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)

        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            rotation_px,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
        )
        self.assertEqual(canvas.cursor().shape(), Qt.CursorShape.PointingHandCursor)

        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            inside_px,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
        )
        self.assertEqual(canvas.cursor().shape(), Qt.CursorShape.SizeAllCursor)

        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            outside_px,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
        )
        self.assertEqual(canvas.cursor().shape(), Qt.CursorShape.ArrowCursor)

        # Rotating 45 deg rotates TOP_LEFT from diagonal (45 deg) to vertical (90 deg).
        rotated_props = LayerProperties(
            name=layer.name,
            position=layer.properties.position,
            pixel_size=layer.properties.pixel_size,
            rotation=45,
        )
        state.set_layer_properties(layer, rotated_props)
        rotated_top_left_px = canvas.world_to_screen(
            canvas._get_layer_handles(layer)[Canvas.HandleType.TOP_LEFT]
        )
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            rotated_top_left_px,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
        )
        self.assertEqual(canvas.cursor().shape(), Qt.CursorShape.SizeVerCursor)
        state.undo_stack.undo()
        state.undo_stack.clear()

        # Dragging a corner handle then pressing Esc cancels without pushing an undo command.
        orig_pos = layer.position
        orig_pixel_size = layer.pixel_size
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonPress,
            top_left_px,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        self.assertEqual(canvas._mode_status, Canvas.ModeStatus.SCALING)
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseMove,
            top_left_px + QPointF(15.0, 15.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        _send_key(canvas, QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape)
        self.assertEqual(canvas._mode_status, Canvas.ModeStatus.IDLE)
        self.assertEqual(state.undo_stack.count(), 0)
        self.assertEqual(layer.position, orig_pos)
        self.assertEqual(layer.pixel_size, orig_pixel_size)

        # Hidden layer handles must not be clickable.
        props = LayerProperties(
            name=layer.name,
            position=layer.properties.position,
            pixel_size=layer.properties.pixel_size,
            visible=False,
        )
        state.set_layer_properties(layer, props)
        _send_mouse(
            canvas,
            QMouseEvent.Type.MouseButtonPress,
            top_left_px,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        self.assertEqual(canvas._mode_status, Canvas.ModeStatus.IDLE)

    def test_layers_dock_checkbox_dimming_unselected_rename_and_opacity_spinbox(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        state = _make_sample_state()
        layer_a = state.layers[0]

        img_b = QImage(2, 2, QImage.Format.Format_ARGB32)
        img_b.fill(QColor("#00ff00"))
        layer_b = Layer(img_b)
        layer_b.properties = LayerProperties(name="Villain")
        state.add_layer(layer_b)
        state.undo_stack.clear()

        win._create_document(state)
        QApplication.processEvents()

        # Checkboxes exist and toggle visibility undoably.
        item_a = win._find_layer_list_item(layer_a.uuid)
        item_b = win._find_layer_list_item(layer_b.uuid)
        self.assertIsNotNone(item_a)
        self.assertIsNotNone(item_b)
        if item_a is None or item_b is None:
            self.fail("Expected layer list items for both layers")
        self.assertEqual(item_a.checkState(), Qt.CheckState.Checked)

        item_a.setCheckState(Qt.CheckState.Unchecked)
        self.assertFalse(layer_a.visible)
        self.assertTrue(item_a.font().italic())

        # Rename unselected layer_a via state while layer_b stays selected; row text must update.
        win._layer_list.setCurrentItem(item_b)
        renamed_props = LayerProperties(
            name="Renamed Hero",
            position=layer_a.properties.position,
            pixel_size=layer_a.properties.pixel_size,
            visible=False,
        )
        state.set_layer_properties(layer_a, renamed_props)
        self.assertEqual(item_a.text(), "Renamed Hero")

        # Opacity spinbox syncs with slider and coalesces undo commands; spinboxes disable tracking.
        for spinbox in (
            win._position_x_spinbox,
            win._position_y_spinbox,
            win._pixel_width_spinbox,
            win._pixel_height_spinbox,
            win._rotation_spinbox,
            win._opacity_spinbox,
        ):
            self.assertFalse(spinbox.keyboardTracking())

        state.undo_stack.clear()
        win._opacity_spinbox.setValue(60)
        win._opacity_spinbox.setValue(40)
        self.assertAlmostEqual(layer_b.opacity, 0.4)
        self.assertEqual(win._opacity_slider.value(), 40)
        self.assertEqual(state.undo_stack.count(), 1)

    def test_dirty_close_save_discard_cancel_and_deduplicate_open_tabs(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)

        with tempfile.TemporaryDirectory() as tmpdir:
            proj_path = os.path.join(tmpdir, "hero.pixemproj")
            state = _make_sample_state()
            self.assertTrue(state.save_to_filename(proj_path))

            doc = win._create_document(state, proj_path)
            QApplication.processEvents()
            self.assertEqual(win._tab_widget.count(), 1)

            # Re-opening the same project switches to existing tab rather than duplicating.
            win._open_filename(proj_path)
            self.assertEqual(win._tab_widget.count(), 1)

            # Dirty the document and verify Save / Discard / Cancel branches.
            state.nudge_layer_position(state.selected_layer, 1.0, 0.0)
            self.assertFalse(state.undo_stack.isClean())

            with patch.object(
                QMessageBox,
                "warning",
                autospec=True,
                return_value=QMessageBox.StandardButton.Cancel,
            ) as mock_warn:
                self.assertTrue(win._maybe_abort_operation_if_dirty(doc))
            self.assertIn("hero.pixemproj", mock_warn.call_args.args[2])

            with patch.object(
                QMessageBox,
                "warning",
                autospec=True,
                return_value=QMessageBox.StandardButton.Save,
            ):
                self.assertFalse(win._maybe_abort_operation_if_dirty(doc))
            self.assertTrue(state.undo_stack.isClean())

            # Dirty again and choose Discard.
            state.nudge_layer_position(state.selected_layer, 1.0, 0.0)
            with patch.object(
                QMessageBox,
                "warning",
                autospec=True,
                return_value=QMessageBox.StandardButton.Discard,
            ):
                self.assertFalse(win._maybe_abort_operation_if_dirty(doc))

        # Canceling Save As on an untitled dirty document keeps the close aborted.
        untitled_state = _make_sample_state()
        untitled_doc = win._create_document(untitled_state, None)
        untitled_state.nudge_layer_position(untitled_state.selected_layer, 1.0, 0.0)
        with (
            patch.object(
                QMessageBox,
                "warning",
                autospec=True,
                return_value=QMessageBox.StandardButton.Save,
            ) as mock_untitled_warn,
            patch.object(QFileDialog, "getSaveFileName", autospec=True, return_value=("", "")),
        ):
            self.assertTrue(win._maybe_abort_operation_if_dirty(untitled_doc))
        self.assertIn("Untitled", mock_untitled_warn.call_args.args[2])

    def test_double_click_text_layer_ignores_empty_text(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        state = _make_sample_state()
        win._create_document(state)

        text_layer = TextLayer("Hi", ":/fonts/petscii-charset.bin", "#ffffff")
        state.add_layer(text_layer)
        with patch.object(main_window_mod, "FontDialog", autospec=True) as mock_font_dialog:
            mock_font_dialog.return_value.exec.return_value = True
            mock_font_dialog.return_value.get_data.return_value = (
                "",
                ":/fonts/petscii-charset.bin",
                "#ffffff",
            )
            win._process_double_click_on_layer(text_layer.uuid)
        self.assertEqual(text_layer.text, "Hi")

    def test_drop_on_panned_zoomed_canvas_uses_screen_to_world_and_negative_clamping(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        win.resize(900, 700)
        state = State()
        state.hoop_size = (5.0, 7.0)
        doc = win._create_document(state)
        win.show()
        QApplication.processEvents()

        # Pan and zoom so screen_to_world diverges significantly from canvas_local / scale.
        doc.canvas.set_zoom_factor(2.0)
        doc.canvas.set_view_center_mm(QPointF(-20.0, -15.0))
        QApplication.processEvents()

        with tempfile.TemporaryDirectory() as tmpdir:
            png_path = os.path.join(tmpdir, "star_sprite.png")
            drop_img = QImage(4, 4, QImage.Format.Format_ARGB32)
            drop_img.fill(QColor("#22cc44"))
            drop_img.save(png_path, "PNG")

            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(png_path)])
            canvas_pt = QPoint(
                doc.canvas.width() // 2 - 10,
                doc.canvas.height() // 2 - 10,
            )
            expected_world = doc.canvas.screen_to_world(QPointF(canvas_pt))
            self.assertLess(expected_world.x(), 0.0)
            self.assertLess(expected_world.y(), 0.0)

            drop_ev = QDropEvent(
                QPointF(doc.canvas.mapTo(win, canvas_pt)),
                Qt.DropAction.CopyAction,
                mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            win.dropEvent(drop_ev)
            self.assertTrue(drop_ev.isAccepted())

            deadline = time.monotonic() + 3.0
            while len(state.layers) == 0 and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.01)

            self.assertEqual(len(state.layers), 1)
            layer = state.layers[0]
            self.assertEqual(layer.name, "star_sprite")
            orig_w = layer.image.width() * layer.pixel_size.width()
            orig_h = layer.image.height() * layer.pixel_size.height()
            self.assertAlmostEqual(
                layer.properties.position[0],
                max(-1000.0, min(1000.0, round(expected_world.x() - orig_w * 0.5, 2))),
                places=2,
            )
            self.assertAlmostEqual(
                layer.properties.position[1],
                max(-1000.0, min(1000.0, round(expected_world.y() - orig_h * 0.5, 2))),
                places=2,
            )

    def test_smart_auto_naming_for_images_and_text(self) -> None:
        self.assertEqual(_default_image_layer_name("/tmp/my_patch.png", 3), "my_patch")
        self.assertEqual(_default_image_layer_name("   .png", 3), "ImageLayer 3")
        self.assertEqual(_default_text_layer_name("  Hello\n  World  ", 1), "Hello World")
        self.assertEqual(_default_text_layer_name("   \n\t ", 2), "TextLayer 2")
        long_name = _default_text_layer_name("A" * 30, 1)
        self.assertEqual(len(long_name), 24)
        self.assertTrue(long_name.endswith("…"))

        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        state = State()
        win._create_document(state)

        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, "flower_patch.png")
            img = QImage(4, 4, QImage.Format.Format_ARGB32)
            img.fill(QColor("#cc3300"))
            img.save(img_path, "PNG")

            with patch.object(
                QFileDialog,
                "getOpenFileName",
                autospec=True,
                return_value=(img_path, "Images (*.png)"),
            ):
                win._on_layer_add_image()

            deadline = time.monotonic() + 3.0
            while len(state.layers) < 1 and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.01)

            self.assertEqual(state.layers[0].name, "flower_patch")

        with patch.object(main_window_mod, "FontDialog", autospec=True) as mock_font_dialog:
            mock_font_dialog.return_value.exec.return_value = QDialog.DialogCode.Accepted
            mock_font_dialog.return_value.get_data.return_value = (
                "  Pixel\t  Embroidery   Rocks Forever  ",
                ":/fonts/petscii-charset.bin",
                "#ffffff",
            )
            win._on_layer_add_text()

        deadline = time.monotonic() + 3.0
        while len(state.layers) < 2 and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.01)

        self.assertEqual(state.layers[1].name, "Pixel Embroidery Rocks…")

    def test_file_dialogs_remember_last_project_and_image_dirs(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)

        with tempfile.TemporaryDirectory() as tmpdir:
            proj_dir = os.path.join(tmpdir, "proj_dir")
            img_dir = os.path.join(tmpdir, "img_dir")
            os.makedirs(proj_dir)
            os.makedirs(img_dir)

            proj_path = os.path.join(proj_dir, "design.pixemproj")
            sample_state = _make_sample_state()
            self.assertTrue(sample_state.save_to_filename(proj_path))

            img_path = os.path.join(img_dir, "badge.png")
            badge = QImage(4, 4, QImage.Format.Format_ARGB32)
            badge.fill(QColor("#00aa88"))
            badge.save(img_path, "PNG")

            # 1. Opening a project via _on_file_open records last_project_dir.
            with patch.object(
                QFileDialog,
                "getOpenFileName",
                autospec=True,
                return_value=(proj_path, "Pixem project (*.pixemproj)"),
            ) as mock_open:
                win._on_file_open()

            self.assertEqual(mock_open.call_args.args[2], "")
            self.assertEqual(self.prefs.get_last_project_dir(), proj_dir)

            # 2. _on_layer_add_image prefers last_image_dir, falling back to proj_dir when unset.
            with patch.object(
                QFileDialog,
                "getOpenFileName",
                autospec=True,
                return_value=(img_path, "Images (*.png)"),
            ) as mock_add_img:
                win._on_layer_add_image()

            self.assertEqual(mock_add_img.call_args.args[2], proj_dir)
            self.assertEqual(self.prefs.get_last_image_dir(), img_dir)

            deadline = time.monotonic() + 3.0
            while len(win._active_workers) > 0 and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.01)

            # Subsequent _on_layer_add_image starts in last_image_dir.
            with patch.object(
                QFileDialog,
                "getOpenFileName",
                autospec=True,
                return_value=("", ""),
            ) as mock_add_img_again:
                win._on_layer_add_image()
            self.assertEqual(mock_add_img_again.call_args.args[2], img_dir)

            # 3. _save_document_as on untitled doc starts in last_project_dir and updates it.
            new_proj_dir = os.path.join(tmpdir, "saved_dir")
            os.makedirs(new_proj_dir)
            saved_proj = os.path.join(new_proj_dir, "saved.pixemproj")
            untitled_doc = win._create_document(_make_sample_state(), None)
            with patch.object(
                QFileDialog,
                "getSaveFileName",
                autospec=True,
                return_value=(saved_proj, "Pixem files (*.pixemproj)"),
            ) as mock_save:
                self.assertTrue(win._save_document_as(untitled_doc))

            self.assertEqual(mock_save.call_args.args[2], proj_dir)
            self.assertEqual(self.prefs.get_last_project_dir(), new_proj_dir)

            # 4. _on_file_open with image updates last_image_dir, and starts in proj_dir.
            with patch.object(
                QFileDialog,
                "getOpenFileName",
                autospec=True,
                return_value=(img_path, "All Supported Files (*)"),
            ) as mock_open_img:
                win._on_file_open()
            self.assertEqual(mock_open_img.call_args.args[2], new_proj_dir)
            self.assertEqual(self.prefs.get_last_image_dir(), img_dir)
            deadline = time.monotonic() + 3.0
            while len(win._active_workers) > 0 and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.01)

    def test_delete_backspace_shortcuts_and_selection_aware_qactions(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        state = State()
        state.hoop_size = (5.0, 7.0)
        img = QImage(4, 2, QImage.Format.Format_ARGB32)
        img.fill(QColor("#00000000"))
        for x in range(4):
            img.setPixelColor(x, 0, QColor("#ff0000"))
            img.setPixelColor(x, 1, QColor("#0044ff"))
        img_layer = ImageLayer(img)
        img_layer.properties = LayerProperties(
            name="Hero", position=(20.0, 20.0), pixel_size=(3.0, 3.0)
        )
        img_layer.create_partitions(QColor(0, 0, 0, 0))
        state.add_layer(img_layer)
        state.undo_stack.clear()
        doc = win._create_document(state)
        QApplication.processEvents()

        # Verify no window-wide Delete/Backspace shortcut is attached to delete actions.
        self.assertTrue(win._delete_layer_action.shortcut().isEmpty())
        self.assertTrue(win._delete_partition_action.shortcut().isEmpty())

        # With an ImageLayer selected but no partition selected yet:
        self.assertTrue(win._delete_layer_action.isEnabled())
        self.assertTrue(win._duplicate_layer_action.isEnabled())
        self.assertTrue(win._fit_to_hoop_action.isEnabled())
        self.assertTrue(win._flip_horizontal_action.isEnabled())
        self.assertTrue(win._flip_vertical_action.isEnabled())
        self.assertTrue(win._edit_layer_pixels_action.isEnabled())
        self.assertTrue(win._reorder_partitions_action.isEnabled())
        self.assertFalse(win._edit_partition_action.isEnabled())
        self.assertFalse(win._delete_partition_action.isEnabled())
        self.assertTrue(all(a.isEnabled() for a in win._align_actions.values()))

        # Selecting a partition enables edit/delete partition actions.
        win._partition_list.setCurrentRow(0)
        QApplication.processEvents()
        self.assertTrue(win._edit_partition_action.isEnabled())
        self.assertTrue(win._delete_partition_action.isEnabled())

        # Deselecting partition disables edit/delete partition while reorder stays enabled.
        win._partition_list.setCurrentItem(None)
        QApplication.processEvents()
        self.assertTrue(win._reorder_partitions_action.isEnabled())
        self.assertFalse(win._edit_partition_action.isEnabled())
        self.assertFalse(win._delete_partition_action.isEnabled())

        # Re-select partition and delete it with Backspace on _partition_list (undoable).
        win._partition_list.setCurrentRow(0)
        QApplication.processEvents()
        self.assertTrue(win._delete_partition_action.isEnabled())
        before_parts = len(state.layers[0].partitions)
        _send_key(win._partition_list, QKeyEvent.Type.KeyPress, Qt.Key.Key_Backspace)
        self.assertEqual(len(state.layers[0].partitions), before_parts - 1)
        state.undo_stack.undo()
        self.assertEqual(len(state.layers[0].partitions), before_parts)

        # Delete selected layer via Canvas Delete key & undo; modifier skips deletion.
        _send_key(
            doc.canvas,
            QKeyEvent.Type.KeyPress,
            Qt.Key.Key_Delete,
            Qt.KeyboardModifier.ControlModifier,
        )
        self.assertEqual(len(state.layers), 1)
        _send_key(doc.canvas, QKeyEvent.Type.KeyPress, Qt.Key.Key_Delete)
        self.assertEqual(len(state.layers), 0)
        self.assertFalse(win._delete_layer_action.isEnabled())
        self.assertFalse(win._duplicate_layer_action.isEnabled())
        self.assertFalse(win._fit_to_hoop_action.isEnabled())
        self.assertFalse(win._flip_horizontal_action.isEnabled())
        self.assertFalse(win._flip_vertical_action.isEnabled())
        self.assertFalse(win._edit_layer_pixels_action.isEnabled())
        self.assertFalse(win._reorder_partitions_action.isEnabled())
        self.assertFalse(win._edit_partition_action.isEnabled())
        self.assertFalse(win._delete_partition_action.isEnabled())
        self.assertFalse(win._property_editor.isEnabled())
        self.assertFalse(win._embroidery_params_editor.isEnabled())
        self.assertFalse(any(a.isEnabled() for a in win._align_actions.values()))

        state.undo_stack.undo()
        self.assertEqual(len(state.layers), 1)

        # Delete selected layer via _layer_list Backspace & undo; TextLayer disables pixel edit.
        win._layer_list.setCurrentRow(0)
        _send_key(win._layer_list, QKeyEvent.Type.KeyPress, Qt.Key.Key_Backspace)
        self.assertEqual(len(state.layers), 0)
        state.undo_stack.undo()
        self.assertEqual(len(state.layers), 1)

        text_layer = TextLayer("HI", ":/fonts/petscii-charset.bin", "#ffffff")
        state.add_layer(text_layer)
        QApplication.processEvents()
        self.assertTrue(win._delete_layer_action.isEnabled())
        self.assertFalse(win._edit_layer_pixels_action.isEnabled())

        # Backspace inside _name_edit edits text instead of deleting the selected layer.
        win._name_edit.setText("Banner")
        win._name_edit.setCursorPosition(len("Banner"))
        _send_key(win._name_edit, QKeyEvent.Type.KeyPress, Qt.Key.Key_Backspace)
        self.assertEqual(win._name_edit.text(), "Banne")
        self.assertEqual(len(state.layers), 2)

    def test_png_export_statusbar_feedback_and_recent_menu_disambiguation(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        state = _make_sample_state()
        win._create_document(state)

        with tempfile.TemporaryDirectory() as tmpdir:
            png_target = os.path.join(tmpdir, "preview_out.png")
            with patch.object(
                QFileDialog,
                "getSaveFileName",
                autospec=True,
                return_value=(png_target, "PNG (*.png)"),
            ):
                win._on_export_to_png_as()
            self.assertTrue(os.path.exists(png_target))
            self.assertIn("Exported PNG to", win.statusBar().currentMessage())
            self.assertIn(png_target, win.statusBar().currentMessage())

        # Recent menu disambiguation & tooltips.
        recent_paths = [
            "/alpha/logo.pixemproj",
            "/beta/logo.pixemproj",
            "/one/shared/patch.pixemproj",
            "/two/shared/patch.pixemproj",
            "/gamma/unique.pixemproj",
        ]
        with patch.object(self.prefs, "get_recent_files", return_value=recent_paths):
            win._populate_recent_menu()

        self.assertTrue(win._recent_menu.toolTipsVisible())
        file_actions = [a for a in win._recent_menu.actions() if isinstance(a.data(), str)]
        self.assertEqual(
            [a.text() for a in file_actions],
            [
                "logo.pixemproj — alpha",
                "logo.pixemproj — beta",
                "patch.pixemproj — /one/shared",
                "patch.pixemproj — /two/shared",
                "unique.pixemproj",
            ],
        )
        for action, full_path in zip(file_actions, recent_paths, strict=True):
            self.assertEqual(action.toolTip(), full_path)
            self.assertEqual(action.statusTip(), full_path)


if __name__ == "__main__":
    unittest.main()
