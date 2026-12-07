# Pixem
# Copyright 2026 - Ricardo Quesada
"""Tests for touchpad pinch-to-zoom, cursor anchoring, non-undoable zoom, and zoom pill."""

from __future__ import annotations

import math
import os
import sys
import unittest
from concurrent.futures import Future
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QObject, QPoint, QPointF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QNativeGestureEvent,
    QPointingDevice,
    QWheelEvent,
)
from PySide6.QtPrintSupport import QPrintPreviewWidget
from PySide6.QtWidgets import QApplication

import canvas as canvas_mod
import main_window as main_window_mod
import partition_dialog as partition_dialog_mod
import state as state_mod
import viewport_zoom
from canvas import DEFAULT_SCALE_FACTOR, MAX_ZOOM_FACTOR, MIN_ZOOM_FACTOR, Canvas, ViewMode
from document import Document
from layer import Layer, LayerProperties
from main_window import MainWindow
from partition import Partition
from partition_dialog import PAINT_SCALE_FACTOR, PartitionDialog
from pixel_editor_dialog import PixelEditorDialog
from report_dialog import EmbroideryReportDialog
from res import rc_resources  # noqa: F401
from shape import Rect
from state import State
from state_properties import StatePropertyFlags
from stitch_cache import StitchPlanCache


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

    def get_report_settings(self) -> dict[str, object]:
        return {}

    def set_report_settings(self, settings: dict[str, object]) -> None:
        pass


def _make_sample_state() -> State:
    state = State()
    state.hoop_size = (5.0, 7.0)
    img = QImage(4, 4, QImage.Format.Format_ARGB32)
    img.fill(QColor("#ff3300"))
    layer = Layer(img)
    layer.name = "Sample"
    layer.properties = LayerProperties(position=(20.0, 20.0), pixel_size=(3.0, 3.0))
    layer.create_partitions(QColor(0, 0, 0, 0))
    state.add_layer(layer)
    state.undo_stack.clear()
    return state


def _send_native_gesture(
    target,
    gesture_type: Qt.NativeGestureType,
    local_pos: QPointF,
    value: float = 0.0,
) -> None:
    dev = QPointingDevice.primaryPointingDevice()
    event = QNativeGestureEvent(
        gesture_type,
        dev,
        2,
        local_pos,
        local_pos,
        local_pos,
        value,
        QPointF(0.0, 0.0),
        0,
    )
    QApplication.sendEvent(target, event)


def _send_ctrl_wheel(target, local_pos: QPointF, angle_y: int) -> None:
    event = QWheelEvent(
        local_pos,
        local_pos,
        QPoint(0, 0),
        QPoint(0, angle_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.ControlModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(target, event)


class TestViewportZoomMath(unittest.TestCase):
    """Pure math checks for native gesture and wheel zoom multipliers."""

    def test_native_zoom_multiplier_bounds_and_symmetry(self) -> None:
        self.assertEqual(viewport_zoom.compute_native_zoom_multiplier(0.0), 1.0)
        self.assertEqual(viewport_zoom.compute_native_zoom_multiplier(float("nan")), 1.0)
        self.assertEqual(viewport_zoom.compute_native_zoom_multiplier(float("inf")), 1.0)
        up = viewport_zoom.compute_native_zoom_multiplier(0.25)
        down = viewport_zoom.compute_native_zoom_multiplier(-0.25)
        self.assertAlmostEqual(up * down, 1.0, places=9)
        self.assertAlmostEqual(viewport_zoom.compute_native_zoom_multiplier(5.0), math.exp(1.0))

    def test_wheel_zoom_multiplier_steps(self) -> None:
        self.assertEqual(viewport_zoom.compute_wheel_zoom_multiplier(0), 1.0)
        self.assertAlmostEqual(viewport_zoom.compute_wheel_zoom_multiplier(120), 1.25)
        self.assertAlmostEqual(viewport_zoom.compute_wheel_zoom_multiplier(-120), 1.0 / 1.25)
        self.assertLess(viewport_zoom.compute_wheel_zoom_multiplier(30), 1.25)
        self.assertGreater(viewport_zoom.compute_wheel_zoom_multiplier(30), 1.0)


class TestCanvasZoomAndGestures(unittest.TestCase):
    """Tests non-undoable zoom, ceiling, cursor anchoring, and two-phase caching."""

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
        for p in self._patchers:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patchers):
            p.stop()

    def test_zoom_is_non_undoable_and_does_not_dirty_state(self) -> None:
        state = _make_sample_state()
        self.assertTrue(state.undo_stack.isClean())
        self.assertEqual(state.undo_stack.count(), 0)

        emitted: list[StatePropertyFlags] = []
        state.state_property_changed.connect(lambda flags, _props: emitted.append(flags))

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        canvas.zoom_in()
        canvas.zoom_out()
        canvas.set_zoom_factor(3.5)

        self.assertAlmostEqual(state.zoom_factor, 3.5)
        self.assertTrue(state.undo_stack.isClean())
        self.assertEqual(state.undo_stack.count(), 0)
        self.assertTrue(any(f == StatePropertyFlags.ZOOM_FACTOR for f in emitted))

        with self.assertRaisesRegex(ValueError, r"finite positive number"):
            state.zoom_factor = 0.0
        with self.assertRaisesRegex(ValueError, r"finite positive number"):
            state.zoom_factor = float("nan")

    def test_zoom_ceiling_and_fit_bounds(self) -> None:
        state = _make_sample_state()
        doc = Document(state)
        doc.resize(600, 500)
        doc.show()
        self.addCleanup(doc.cleanup)
        self.addCleanup(doc.close)
        QApplication.processEvents()

        doc.canvas.set_zoom_factor(12.0)
        self.assertAlmostEqual(state.zoom_factor, MAX_ZOOM_FACTOR)

        doc.canvas.set_zoom_factor(99.0)
        self.assertAlmostEqual(state.zoom_factor, MAX_ZOOM_FACTOR)

        doc.canvas.set_zoom_factor(0.01)
        self.assertAlmostEqual(state.zoom_factor, MIN_ZOOM_FACTOR)

        # Repeated zoom_in reaches 12.0x.
        for _ in range(30):
            doc.canvas.zoom_in()
        self.assertAlmostEqual(state.zoom_factor, MAX_ZOOM_FACTOR)

        doc.canvas.zoom_fit()
        self.assertGreaterEqual(state.zoom_factor, MIN_ZOOM_FACTOR)
        self.assertLessEqual(state.zoom_factor, 4.0)

    def test_cursor_anchored_pinch_and_ctrl_wheel_across_all_canvas_modes(self) -> None:
        state = _make_sample_state()
        doc = Document(state)
        doc.resize(400, 320)
        doc.show()
        self.addCleanup(doc.cleanup)
        self.addCleanup(doc.close)
        QApplication.processEvents()

        # Ensure initial zoom is large enough to have scrollbars, then center on a point.
        doc.canvas.set_zoom_factor(2.0)
        QApplication.processEvents()

        scroll_area = doc._scroll_area
        viewport = scroll_area.viewport()
        h_bar = scroll_area.horizontalScrollBar()
        v_bar = scroll_area.verticalScrollBar()
        self.assertGreater(h_bar.maximum(), 0)
        self.assertGreater(v_bar.maximum(), 0)

        modes = (
            (ViewMode.PIXEL, False),
            (ViewMode.REALISTIC_STITCH, False),
            (ViewMode.TECHNICAL_STITCH, False),
            (ViewMode.REALISTIC_STITCH, True),  # Stitch Simulator view
        )

        for view_mode, sim_visible in modes:
            doc.view_mode = view_mode
            doc.set_stitch_player_visible(sim_visible)
            doc.canvas.set_zoom_factor(2.0)
            h_bar.setValue(40)
            v_bar.setValue(30)
            QApplication.processEvents()

            vp_anchor = QPointF(160.0, 110.0)
            canvas_anchor = vp_anchor - QPointF(doc.canvas.pos())
            old_scale = state.zoom_factor * DEFAULT_SCALE_FACTOR
            world_before_x = canvas_anchor.x() / old_scale
            world_before_y = canvas_anchor.y() / old_scale

            # Native pinch zoom in
            _send_native_gesture(viewport, Qt.NativeGestureType.BeginNativeGesture, vp_anchor, 0.0)
            _send_native_gesture(viewport, Qt.NativeGestureType.ZoomNativeGesture, vp_anchor, 0.35)
            _send_native_gesture(viewport, Qt.NativeGestureType.EndNativeGesture, vp_anchor, 0.0)
            QApplication.processEvents()

            self.assertGreater(state.zoom_factor, 2.0)
            new_scale = state.zoom_factor * DEFAULT_SCALE_FACTOR
            canvas_after = vp_anchor - QPointF(doc.canvas.pos())
            world_after_x = canvas_after.x() / new_scale
            world_after_y = canvas_after.y() / new_scale

            self.assertLess(
                abs((world_after_x - world_before_x) * new_scale),
                2.0,
                msg=f"X drift in mode={view_mode}, sim={sim_visible}",
            )
            self.assertLess(
                abs((world_after_y - world_before_y) * new_scale),
                2.0,
                msg=f"Y drift in mode={view_mode}, sim={sim_visible}",
            )

            # Ctrl+Wheel zoom out at a different cursor point
            vp_anchor2 = QPointF(210.0, 140.0)
            canvas_anchor2 = vp_anchor2 - QPointF(doc.canvas.pos())
            scale_before_wheel = state.zoom_factor * DEFAULT_SCALE_FACTOR
            wheel_world_x = canvas_anchor2.x() / scale_before_wheel
            wheel_world_y = canvas_anchor2.y() / scale_before_wheel

            _send_ctrl_wheel(doc.canvas, canvas_anchor2, -120)
            QApplication.processEvents()

            scale_after_wheel = state.zoom_factor * DEFAULT_SCALE_FACTOR
            canvas_after_wheel = vp_anchor2 - QPointF(doc.canvas.pos())
            self.assertLess(
                abs(
                    (canvas_after_wheel.x() / scale_after_wheel - wheel_world_x) * scale_after_wheel
                ),
                2.0,
            )
            self.assertLess(
                abs(
                    (canvas_after_wheel.y() / scale_after_wheel - wheel_world_y) * scale_after_wheel
                ),
                2.0,
            )

    def test_smart_zoom_toggles_between_fit_and_closeup(self) -> None:
        state = _make_sample_state()
        doc = Document(state)
        doc.resize(600, 500)
        doc.show()
        self.addCleanup(doc.cleanup)
        self.addCleanup(doc.close)
        QApplication.processEvents()

        doc.canvas.zoom_fit()
        fit_zoom = state.zoom_factor
        anchor = QPointF(200.0, 180.0)

        _send_native_gesture(
            doc._scroll_area.viewport(),
            Qt.NativeGestureType.SmartZoomNativeGesture,
            anchor,
        )
        self.assertGreater(state.zoom_factor, fit_zoom)

        _send_native_gesture(
            doc._scroll_area.viewport(),
            Qt.NativeGestureType.SmartZoomNativeGesture,
            anchor,
        )
        self.assertAlmostEqual(state.zoom_factor, fit_zoom, places=3)

    def test_two_phase_tier2_cache_avoids_churn_during_pinch(self) -> None:
        state = _make_sample_state()
        doc = Document(state)
        doc.resize(500, 400)
        doc.view_mode = ViewMode.REALISTIC_STITCH
        doc.show()
        self.addCleanup(doc.cleanup)
        self.addCleanup(doc.close)

        doc.stitch_cache.ensure_up_to_date(state)
        doc.canvas.repaint()
        QApplication.processEvents()

        initial_keys = set(doc.stitch_cache._tier2_cache.keys())
        self.assertEqual(len(initial_keys), 1)

        viewport = doc._scroll_area.viewport()
        anchor = QPointF(150.0, 150.0)
        _send_native_gesture(viewport, Qt.NativeGestureType.BeginNativeGesture, anchor, 0.0)
        for delta in (0.1, 0.12, 0.08):
            _send_native_gesture(viewport, Qt.NativeGestureType.ZoomNativeGesture, anchor, delta)
            doc.canvas.repaint()

        # Active pinch frames reuse nearest Tier-2 tile without inserting intermediate zoom keys.
        self.assertEqual(set(doc.stitch_cache._tier2_cache.keys()), initial_keys)
        final_zoom = state.zoom_factor
        self.assertGreater(final_zoom, 1.2)

        _send_native_gesture(viewport, Qt.NativeGestureType.EndNativeGesture, anchor, 0.0)
        doc.canvas.repaint()

        # After settling, exact final zoom tile is rasterized and cached.
        after_keys = set(doc.stitch_cache._tier2_cache.keys())
        self.assertEqual(len(after_keys), 2)
        self.assertTrue(any(abs(k.zoom - final_zoom) < 1e-4 for k in after_keys))


class TestDialogZoomAndMainWindowPill(unittest.TestCase):
    """Tests PartitionDialog, PixelEditorDialog, ReportDialog, and MainWindow zoom pill."""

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
        for p in self._patchers:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patchers):
            p.stop()

    def test_partition_dialog_pinch_and_smart_zoom(self) -> None:
        img = QImage(32, 32, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        partition = Partition([Rect(0, 0), Rect(1, 0)], name="Red", color="#ff0000")
        dialog = PartitionDialog(img, partition)
        dialog.resize(400, 350)
        dialog.show()
        self.addCleanup(dialog.close)
        QApplication.processEvents()

        viewport = dialog._scroll_area.viewport()
        anchor = QPointF(140.0, 120.0)
        old_zoom = dialog._image_widget._zoom_factor
        self.assertEqual(old_zoom, PAINT_SCALE_FACTOR)

        widget_anchor_before = anchor - QPointF(dialog._image_widget.pos())
        px_before = widget_anchor_before.x() / old_zoom
        py_before = widget_anchor_before.y() / old_zoom

        _send_native_gesture(viewport, Qt.NativeGestureType.BeginNativeGesture, anchor, 0.0)
        _send_native_gesture(viewport, Qt.NativeGestureType.ZoomNativeGesture, anchor, 0.4)
        _send_native_gesture(viewport, Qt.NativeGestureType.EndNativeGesture, anchor, 0.0)
        QApplication.processEvents()

        new_zoom = dialog._image_widget._zoom_factor
        self.assertGreater(new_zoom, old_zoom)
        widget_anchor_after = anchor - QPointF(dialog._image_widget.pos())
        self.assertLess(abs((widget_anchor_after.x() / new_zoom - px_before) * new_zoom), 2.0)
        self.assertLess(abs((widget_anchor_after.y() / new_zoom - py_before) * new_zoom), 2.0)

        # SmartZoom resets back to PAINT_SCALE_FACTOR
        _send_native_gesture(viewport, Qt.NativeGestureType.SmartZoomNativeGesture, anchor)
        self.assertAlmostEqual(dialog._image_widget._zoom_factor, PAINT_SCALE_FACTOR)

    def test_pixel_editor_dialog_pinch_and_ctrl_wheel(self) -> None:
        img = QImage(32, 32, QImage.Format.Format_ARGB32)
        img.fill(QColor("#00aa44"))
        dialog = PixelEditorDialog(img)
        dialog.resize(450, 380)
        dialog.show()
        self.addCleanup(dialog.close)
        QApplication.processEvents()

        viewport = dialog._scroll_area.viewport()
        anchor = QPointF(130.0, 110.0)
        old_zoom = dialog._image_widget._zoom_factor
        self.assertEqual(old_zoom, 16.0)

        widget_anchor_before = anchor - QPointF(dialog._image_widget.pos())
        px_before = widget_anchor_before.x() / old_zoom

        _send_native_gesture(viewport, Qt.NativeGestureType.ZoomNativeGesture, anchor, 0.35)
        QApplication.processEvents()
        new_zoom = dialog._image_widget._zoom_factor
        self.assertGreater(new_zoom, old_zoom)
        widget_anchor_after = anchor - QPointF(dialog._image_widget.pos())
        self.assertLess(abs((widget_anchor_after.x() / new_zoom - px_before) * new_zoom), 2.0)

        _send_ctrl_wheel(dialog._image_widget, widget_anchor_after, -120)
        self.assertLess(dialog._image_widget._zoom_factor, new_zoom)

    def test_report_dialog_preview_pinch_and_smart_zoom(self) -> None:
        state = _make_sample_state()
        cache = StitchPlanCache(state)
        self.addCleanup(cache.cleanup)
        plan = cache.ensure_up_to_date(state)
        self.assertIsNotNone(plan)
        dialog = EmbroideryReportDialog(plan, preferences=self.prefs)
        dialog.show()
        self.addCleanup(dialog.close)
        QApplication.processEvents()

        preview = dialog._preview
        target = dialog._preview_view.viewport() if dialog._preview_view is not None else preview
        anchor = QPointF(120.0, 120.0)

        preview.setZoomFactor(1.0)
        _send_native_gesture(target, Qt.NativeGestureType.ZoomNativeGesture, anchor, 0.4)
        self.assertGreater(preview.zoomFactor(), 1.1)

        _send_ctrl_wheel(target, anchor, -120)
        self.assertLess(preview.zoomFactor(), 1.5)

        _send_native_gesture(target, Qt.NativeGestureType.SmartZoomNativeGesture, anchor)
        self.assertEqual(preview.zoomMode(), QPrintPreviewWidget.ZoomMode.FitInView)
        _send_native_gesture(target, Qt.NativeGestureType.SmartZoomNativeGesture, anchor)
        self.assertAlmostEqual(preview.zoomFactor(), 1.0, places=3)

    def test_main_window_status_bar_zoom_pill(self) -> None:
        win = MainWindow()
        self.addCleanup(win.close)
        win.resize(900, 650)

        # No document open -> disabled "—"
        self.assertEqual(win._zoom_status_button.text(), "—")
        self.assertFalse(win._zoom_status_button.isEnabled())

        state1 = _make_sample_state()
        doc1 = win._create_document(state1)
        self.addCleanup(doc1.cleanup)
        QApplication.processEvents()

        self.assertTrue(win._zoom_status_button.isEnabled())
        self.assertEqual(win._zoom_status_button.text(), "100%")

        win._on_zoom_in()
        self.assertEqual(win._zoom_status_button.text(), "125%")
        self.assertTrue(state1.undo_stack.isClean())

        # Preset menu action updates zoom without dirtying undo stack.
        preset_400 = next(a for f, a in win._zoom_preset_actions if f == 4.0)
        preset_400.trigger()
        self.assertAlmostEqual(state1.zoom_factor, 4.0)
        self.assertEqual(win._zoom_status_button.text(), "400%")
        self.assertTrue(state1.undo_stack.isClean())

        # Tab switch syncs zoom pill to the active document.
        state2 = _make_sample_state()
        state2.zoom_factor = 0.5
        doc2 = win._create_document(state2)
        self.addCleanup(doc2.cleanup)
        QApplication.processEvents()
        self.assertEqual(win._zoom_status_button.text(), "50%")

        # MCP property update syncs zoom pill.
        fut: Future = Future()
        win._on_mcp_set_project_properties({"zoom_factor": 2.5}, fut)
        res = fut.result()
        self.assertTrue(res["success"])
        self.assertEqual(win._zoom_status_button.text(), "250%")
        self.assertTrue(state2.undo_stack.isClean())


if __name__ == "__main__":
    unittest.main()
