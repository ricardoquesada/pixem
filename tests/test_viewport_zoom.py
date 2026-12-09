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
    QMouseEvent,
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

    def get_last_project_dir(self) -> str:
        return ""

    def set_last_project_dir(self, directory: str) -> None:
        pass

    def get_last_image_dir(self) -> str:
        return ""

    def set_last_image_dir(self, directory: str) -> None:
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
    delta: QPointF | None = None,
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
        delta if delta is not None else QPointF(0.0, 0.0),
        0,
    )
    QApplication.sendEvent(target, event)


def _send_wheel_pan(
    target,
    local_pos: QPointF,
    pixel_delta: QPoint,
    angle_delta: QPoint,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    phase: Qt.ScrollPhase = Qt.ScrollPhase.ScrollUpdate,
) -> None:
    event = QWheelEvent(
        local_pos,
        local_pos,
        pixel_delta,
        angle_delta,
        Qt.MouseButton.NoButton,
        modifiers,
        phase,
        False,
    )
    QApplication.sendEvent(target, event)


def _send_native_pan(target, local_pos: QPointF, delta: QPointF) -> None:
    dev = QPointingDevice.primaryPointingDevice()
    event = QNativeGestureEvent(
        Qt.NativeGestureType.PanNativeGesture,
        dev,
        2,
        local_pos,
        local_pos,
        local_pos,
        0.0,
        delta,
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
        doc.resize(520, 420)
        doc.show()
        self.addCleanup(doc.cleanup)
        self.addCleanup(doc.close)
        QApplication.processEvents()

        canvas = doc.canvas
        modes = (
            (ViewMode.PIXEL, False),
            (ViewMode.REALISTIC_STITCH, False),
            (ViewMode.TECHNICAL_STITCH, False),
            (ViewMode.REALISTIC_STITCH, True),  # Stitch Simulator view
        )

        for start_zoom in (0.35, 2.0):
            for view_mode, sim_visible in modes:
                with self.subTest(start_zoom=start_zoom, view_mode=view_mode, sim=sim_visible):
                    doc.view_mode = view_mode
                    doc.set_stitch_player_visible(sim_visible)
                    canvas.set_zoom_factor(start_zoom)
                    canvas.set_view_center_mm(QPointF(30.0, 25.0))
                    QApplication.processEvents()

                    vp_anchor = QPointF(160.0, 110.0)
                    world_before = canvas.screen_to_world(vp_anchor)

                    # Native pinch zoom in
                    _send_native_gesture(
                        canvas, Qt.NativeGestureType.BeginNativeGesture, vp_anchor, 0.0
                    )
                    _send_native_gesture(
                        canvas, Qt.NativeGestureType.ZoomNativeGesture, vp_anchor, 0.35
                    )
                    _send_native_gesture(
                        canvas, Qt.NativeGestureType.EndNativeGesture, vp_anchor, 0.0
                    )
                    QApplication.processEvents()

                    self.assertGreater(state.zoom_factor, start_zoom)
                    new_scale = state.zoom_factor * DEFAULT_SCALE_FACTOR
                    world_after = canvas.screen_to_world(vp_anchor)

                    self.assertLess(
                        abs((world_after.x() - world_before.x()) * new_scale),
                        1.0,
                    )
                    self.assertLess(
                        abs((world_after.y() - world_before.y()) * new_scale),
                        1.0,
                    )

                    # Ctrl+Wheel zoom out at a different cursor point
                    vp_anchor2 = QPointF(210.0, 140.0)
                    wheel_world_before = canvas.screen_to_world(vp_anchor2)

                    _send_ctrl_wheel(canvas, vp_anchor2, -120)
                    QApplication.processEvents()

                    scale_after_wheel = state.zoom_factor * DEFAULT_SCALE_FACTOR
                    wheel_world_after = canvas.screen_to_world(vp_anchor2)
                    self.assertLess(
                        abs((wheel_world_after.x() - wheel_world_before.x()) * scale_after_wheel),
                        1.0,
                    )
                    self.assertLess(
                        abs((wheel_world_after.y() - wheel_world_before.y()) * scale_after_wheel),
                        1.0,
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
            doc.canvas,
            Qt.NativeGestureType.SmartZoomNativeGesture,
            anchor,
        )
        self.assertGreater(state.zoom_factor, fit_zoom)

        _send_native_gesture(
            doc.canvas,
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

        canvas = doc.canvas
        anchor = QPointF(150.0, 150.0)
        _send_native_gesture(canvas, Qt.NativeGestureType.BeginNativeGesture, anchor, 0.0)
        for delta in (0.1, 0.12, 0.08):
            _send_native_gesture(canvas, Qt.NativeGestureType.ZoomNativeGesture, anchor, delta)
            canvas.repaint()

        # Active pinch frames reuse nearest Tier-2 tile without inserting intermediate zoom keys.
        self.assertEqual(set(doc.stitch_cache._tier2_cache.keys()), initial_keys)
        final_zoom = state.zoom_factor
        self.assertGreater(final_zoom, 1.2)

        _send_native_gesture(canvas, Qt.NativeGestureType.EndNativeGesture, anchor, 0.0)
        canvas.repaint()

        # After settling, exact final zoom tile is rasterized and cached.
        after_keys = set(doc.stitch_cache._tier2_cache.keys())
        self.assertEqual(len(after_keys), 2)
        self.assertTrue(any(abs(k.zoom - final_zoom) < 1e-4 for k in after_keys))

    def test_initial_hoop_centering_preserved_across_resizes(self) -> None:
        state = _make_sample_state()
        doc = Document(state)
        doc.resize(800, 600)
        doc.show()
        self.addCleanup(doc.cleanup)
        self.addCleanup(doc.close)
        QApplication.processEvents()

        canvas = doc.canvas
        hoop_center = QPointF(5.0 * 25.4 * 0.5, 7.0 * 25.4 * 0.5)
        screen_pt = canvas.world_to_screen(hoop_center)
        self.assertAlmostEqual(screen_pt.x(), canvas.width() * 0.5, places=3)
        self.assertAlmostEqual(screen_pt.y(), canvas.height() * 0.5, places=3)

        doc.resize(1100, 740)
        QApplication.processEvents()
        screen_pt_resized = canvas.world_to_screen(hoop_center)
        self.assertAlmostEqual(screen_pt_resized.x(), canvas.width() * 0.5, places=3)
        self.assertAlmostEqual(screen_pt_resized.y(), canvas.height() * 0.5, places=3)

    def test_two_finger_trackpad_pan_at_any_zoom_syncs_rulers(self) -> None:
        state = _make_sample_state()
        doc = Document(state)
        doc.resize(700, 560)
        doc.show()
        self.addCleanup(doc.cleanup)
        self.addCleanup(doc.close)
        QApplication.processEvents()

        canvas = doc.canvas
        for zoom in (0.25, 1.0, 4.0):
            with self.subTest(zoom=zoom):
                canvas.set_zoom_factor(zoom)
                canvas.center_on_hoop()
                before_center = canvas.view_center_mm
                scale = zoom * DEFAULT_SCALE_FACTOR

                _send_wheel_pan(
                    canvas,
                    QPointF(200.0, 180.0),
                    QPoint(40, -30),
                    QPoint(0, 0),
                )
                QApplication.processEvents()

                after_center = canvas.view_center_mm
                self.assertAlmostEqual(after_center.x(), before_center.x() - 40.0 / scale, places=4)
                self.assertAlmostEqual(after_center.y(), before_center.y() + 30.0 / scale, places=4)

                expected_off_x, expected_off_y, expected_scale = canvas.viewport_offsets_px()
                self.assertAlmostEqual(doc._h_ruler.scroll_offset_px, expected_off_x, places=4)
                self.assertAlmostEqual(doc._v_ruler.scroll_offset_px, expected_off_y, places=4)
                self.assertAlmostEqual(doc._h_ruler.scale_px_per_mm, expected_scale, places=4)
                self.assertAlmostEqual(doc._v_ruler.scale_px_per_mm, expected_scale, places=4)

        # Panning far right/down pushes world origin right/below viewport -> negative ruler offset.
        canvas.set_zoom_factor(0.25)
        canvas.pan_by_pixels(500.0, 400.0)
        QApplication.processEvents()
        self.assertLess(doc._h_ruler.scroll_offset_px, 0.0)
        self.assertLess(doc._v_ruler.scroll_offset_px, 0.0)
        doc._h_ruler.repaint()
        doc._v_ruler.repaint()

    def test_mouse_wheel_shift_wheel_and_native_pan_gesture(self) -> None:
        state = _make_sample_state()
        doc = Document(state)
        doc.resize(640, 480)
        doc.show()
        self.addCleanup(doc.cleanup)
        self.addCleanup(doc.close)
        QApplication.processEvents()

        canvas = doc.canvas
        scale = state.zoom_factor * DEFAULT_SCALE_FACTOR

        # Standard vertical mouse wheel (angleDelta)
        before = canvas.view_center_mm
        _send_wheel_pan(
            canvas,
            QPointF(150.0, 150.0),
            QPoint(0, 0),
            QPoint(0, 120),
            phase=Qt.ScrollPhase.NoScrollPhase,
        )
        self.assertAlmostEqual(
            canvas.view_center_mm.y(),
            before.y() - canvas_mod.WHEEL_PAN_PX_PER_STEP / scale,
            places=4,
        )

        # Shift+Wheel horizontal panning
        before_shift = canvas.view_center_mm
        _send_wheel_pan(
            canvas,
            QPointF(150.0, 150.0),
            QPoint(0, 0),
            QPoint(0, -120),
            modifiers=Qt.KeyboardModifier.ShiftModifier,
            phase=Qt.ScrollPhase.NoScrollPhase,
        )
        self.assertAlmostEqual(
            canvas.view_center_mm.x(),
            before_shift.x() + canvas_mod.WHEEL_PAN_PX_PER_STEP / scale,
            places=4,
        )
        self.assertAlmostEqual(canvas.view_center_mm.y(), before_shift.y(), places=4)

        # Native PanNativeGesture via ViewportZoomController
        before_native = canvas.view_center_mm
        _send_native_pan(canvas, QPointF(150.0, 150.0), QPointF(-25.0, 35.0))
        self.assertAlmostEqual(
            canvas.view_center_mm.x(), before_native.x() + 25.0 / scale, places=4
        )
        self.assertAlmostEqual(
            canvas.view_center_mm.y(), before_native.y() - 35.0 / scale, places=4
        )

    def test_space_drag_middle_drag_zoom_fit_and_offscreen_render_invariance(self) -> None:
        from PySide6.QtGui import QKeyEvent, QMouseEvent

        state = _make_sample_state()
        doc = Document(state)
        doc.resize(700, 560)
        doc.show()
        self.addCleanup(doc.cleanup)
        self.addCleanup(doc.close)
        QApplication.processEvents()

        canvas = doc.canvas
        canvas.set_zoom_factor(0.25)
        scale = 0.25 * DEFAULT_SCALE_FACTOR
        baseline_img = canvas.render_to_qimage()
        baseline_preview = canvas.render_stitch_preview_qimage(ViewMode.REALISTIC_STITCH)

        # Middle-mouse drag pans at low zoom (0.25x, smaller than viewport)
        before_mid = canvas.view_center_mm
        QApplication.sendEvent(
            canvas,
            QMouseEvent(
                QMouseEvent.Type.MouseButtonPress,
                QPointF(200.0, 200.0),
                QPointF(200.0, 200.0),
                Qt.MouseButton.MiddleButton,
                Qt.MouseButton.MiddleButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        QApplication.sendEvent(
            canvas,
            QMouseEvent(
                QMouseEvent.Type.MouseMove,
                QPointF(260.0, 170.0),
                QPointF(260.0, 170.0),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.MiddleButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        QApplication.sendEvent(
            canvas,
            QMouseEvent(
                QMouseEvent.Type.MouseButtonRelease,
                QPointF(260.0, 170.0),
                QPointF(260.0, 170.0),
                Qt.MouseButton.MiddleButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        self.assertAlmostEqual(canvas.view_center_mm.x(), before_mid.x() - 60.0 / scale, places=4)
        self.assertAlmostEqual(canvas.view_center_mm.y(), before_mid.y() + 30.0 / scale, places=4)

        # Space + Left drag pans at low zoom
        before_space = canvas.view_center_mm
        QApplication.sendEvent(
            canvas,
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier),
        )
        QApplication.sendEvent(
            canvas,
            QMouseEvent(
                QMouseEvent.Type.MouseButtonPress,
                QPointF(150.0, 150.0),
                QPointF(150.0, 150.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        QApplication.sendEvent(
            canvas,
            QMouseEvent(
                QMouseEvent.Type.MouseMove,
                QPointF(120.0, 195.0),
                QPointF(120.0, 195.0),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        QApplication.sendEvent(
            canvas,
            QMouseEvent(
                QMouseEvent.Type.MouseButtonRelease,
                QPointF(120.0, 195.0),
                QPointF(120.0, 195.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        QApplication.sendEvent(
            canvas,
            QKeyEvent(QKeyEvent.Type.KeyRelease, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier),
        )
        self.assertAlmostEqual(canvas.view_center_mm.x(), before_space.x() + 30.0 / scale, places=4)
        self.assertAlmostEqual(canvas.view_center_mm.y(), before_space.y() - 45.0 / scale, places=4)

        # Pan far away, verify offscreen renders are completely invariant to panning
        canvas.set_view_center_mm(QPointF(1200.0, -900.0))
        panned_img = canvas.render_to_qimage()
        panned_preview = canvas.render_stitch_preview_qimage(ViewMode.REALISTIC_STITCH)
        self.assertEqual(
            bytes(baseline_img.constBits())[: baseline_img.sizeInBytes()],
            bytes(panned_img.constBits())[: panned_img.sizeInBytes()],
        )
        self.assertEqual(
            bytes(baseline_preview.constBits())[: baseline_preview.sizeInBytes()],
            bytes(panned_preview.constBits())[: panned_preview.sizeInBytes()],
        )

        # zoom_fit() re-centers the hoop/layers in the viewport
        canvas.zoom_fit()
        hoop_center = QPointF(5.0 * 25.4 * 0.5, 7.0 * 25.4 * 0.5)
        self.assertAlmostEqual(canvas.view_center_mm.x(), hoop_center.x(), places=3)
        self.assertAlmostEqual(canvas.view_center_mm.y(), hoop_center.y(), places=3)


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

        viewport = dialog._image_widget
        anchor = QPointF(140.0, 120.0)
        old_zoom = viewport.zoom_factor
        self.assertEqual(old_zoom, PAINT_SCALE_FACTOR)

        img_anchor_before = viewport.screen_to_image(anchor)

        _send_native_gesture(viewport, Qt.NativeGestureType.BeginNativeGesture, anchor, 0.0)
        _send_native_gesture(viewport, Qt.NativeGestureType.ZoomNativeGesture, anchor, 0.4)
        _send_native_gesture(viewport, Qt.NativeGestureType.EndNativeGesture, anchor, 0.0)
        QApplication.processEvents()

        new_zoom = viewport.zoom_factor
        self.assertGreater(new_zoom, old_zoom)
        img_anchor_after = viewport.screen_to_image(anchor)
        self.assertLess(abs((img_anchor_after.x() - img_anchor_before.x()) * new_zoom), 2.0)
        self.assertLess(abs((img_anchor_after.y() - img_anchor_before.y()) * new_zoom), 2.0)

        # SmartZoom resets back to PAINT_SCALE_FACTOR while keeping anchor stable
        _send_native_gesture(viewport, Qt.NativeGestureType.SmartZoomNativeGesture, anchor)
        self.assertAlmostEqual(viewport.zoom_factor, PAINT_SCALE_FACTOR)

    def test_pixel_editor_dialog_pinch_and_ctrl_wheel(self) -> None:
        img = QImage(32, 32, QImage.Format.Format_ARGB32)
        img.fill(QColor("#00aa44"))
        dialog = PixelEditorDialog(img)
        dialog.resize(450, 380)
        dialog.show()
        self.addCleanup(dialog.close)
        QApplication.processEvents()

        viewport = dialog._image_widget
        anchor = QPointF(130.0, 110.0)
        old_zoom = viewport.zoom_factor
        self.assertEqual(old_zoom, 16.0)

        img_anchor_before = viewport.screen_to_image(anchor)

        _send_native_gesture(viewport, Qt.NativeGestureType.ZoomNativeGesture, anchor, 0.35)
        QApplication.processEvents()
        new_zoom = viewport.zoom_factor
        self.assertGreater(new_zoom, old_zoom)
        img_anchor_after = viewport.screen_to_image(anchor)
        self.assertLess(abs((img_anchor_after.x() - img_anchor_before.x()) * new_zoom), 2.0)
        self.assertLess(abs((img_anchor_after.y() - img_anchor_before.y()) * new_zoom), 2.0)

        _send_ctrl_wheel(viewport, anchor, -120)
        self.assertLess(viewport.zoom_factor, new_zoom)

    def test_editor_free_camera_pan_small_sprite_wheel_native_middle_and_recenter(self) -> None:
        small_img = QImage(8, 8, QImage.Format.Format_ARGB32)
        small_img.fill(QColor("#cc3311"))
        partition = Partition([Rect(0, 0)], name="Red", color="#cc3311")

        # Unit coverage for ViewportCamera2D and wheel_event_pan_delta
        cam = viewport_zoom.ViewportCamera2D(
            zoom=16.0, min_zoom=4.0, max_zoom=64.0, content_w=8.0, content_h=8.0
        )
        self.assertEqual(cam.view_center, QPointF(4.0, 4.0))
        cam.set_zoom(32.0, 400.0, 300.0, 8.0, 8.0, QPointF(120.0, 90.0))
        pinned = cam.screen_to_image(QPointF(120.0, 90.0), 400.0, 300.0)
        expected_before = viewport_zoom.ViewportCamera2D(16.0, 4.0, 64.0, 8.0, 8.0).screen_to_image(
            QPointF(120.0, 90.0), 400.0, 300.0
        )
        self.assertAlmostEqual(pinned.x(), expected_before.x(), places=6)
        self.assertAlmostEqual(pinned.y(), expected_before.y(), places=6)

        for dlg, widget in (
            (pd := PartitionDialog(small_img, partition), pd._image_widget),
            (ped := PixelEditorDialog(small_img), ped._image_widget),
        ):
            dlg.resize(500, 400)
            dlg.show()
            self.addCleanup(dlg.close)
            QApplication.processEvents()

            # Sprite starts centered at (w/2, h/2) even inside a huge viewport
            self.assertEqual(widget.view_center, QPointF(4.0, 4.0))

            # 1. Middle-drag from outside the sprite on the desk backdrop pans freely
            desk_pos = QPointF(10.0, 10.0)
            QApplication.sendEvent(
                widget,
                QMouseEvent(
                    QMouseEvent.Type.MouseButtonPress,
                    desk_pos,
                    desk_pos,
                    Qt.MouseButton.MiddleButton,
                    Qt.MouseButton.MiddleButton,
                    Qt.KeyboardModifier.NoModifier,
                ),
            )
            QApplication.sendEvent(
                widget,
                QMouseEvent(
                    QMouseEvent.Type.MouseMove,
                    QPointF(50.0, 30.0),
                    QPointF(50.0, 30.0),
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.MiddleButton,
                    Qt.KeyboardModifier.NoModifier,
                ),
            )
            QApplication.sendEvent(
                widget,
                QMouseEvent(
                    QMouseEvent.Type.MouseButtonRelease,
                    QPointF(50.0, 30.0),
                    QPointF(50.0, 30.0),
                    Qt.MouseButton.MiddleButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                ),
            )
            self.assertLess(widget.view_center.x(), 4.0)
            self.assertLess(widget.view_center.y(), 4.0)
            self.assertEqual(dlg.undo_stack.count(), 0)

            # 2. PanNativeGesture pans smoothly
            c_before = widget.view_center
            _send_native_gesture(
                widget,
                Qt.NativeGestureType.PanNativeGesture,
                QPointF(100.0, 100.0),
                0.0,
                delta=QPointF(-32.0, -16.0),
            )
            self.assertGreater(widget.view_center.x(), c_before.x())
            self.assertGreater(widget.view_center.y(), c_before.y())

            # 3. Wheel pan (and Shift+Wheel horizontal pan) moves camera without Ctrl
            c_before_wheel = widget.view_center
            wheel_ev = QWheelEvent(
                QPointF(widget.width() * 0.5, widget.height() * 0.5),
                QPointF(widget.width() * 0.5, widget.height() * 0.5),
                QPoint(0, 0),
                QPoint(0, -120),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            QApplication.sendEvent(widget, wheel_ev)
            self.assertGreater(widget.view_center.y(), c_before_wheel.y())

            # 4. Left click outside top-left edge in desk backdrop does NOT falsely paint/hit (0, 0)
            outside_pos = widget.image_to_screen(QPointF(-0.3, -0.3))
            QApplication.sendEvent(
                widget,
                QMouseEvent(
                    QMouseEvent.Type.MouseButtonPress,
                    outside_pos,
                    outside_pos,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                ),
            )
            QApplication.sendEvent(
                widget,
                QMouseEvent(
                    QMouseEvent.Type.MouseButtonRelease,
                    outside_pos,
                    outside_pos,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                ),
            )
            self.assertEqual(dlg.undo_stack.count(), 0)

            # 5. zoom_reset() & zoom_fit() recenter the camera on (4.0, 4.0)
            widget.zoom_in()
            widget.zoom_reset()
            self.assertEqual(widget.view_center, QPointF(4.0, 4.0))
            widget.pan_by_pixels(40.0, 20.0)
            widget.zoom_fit()
            self.assertEqual(widget.view_center, QPointF(4.0, 4.0))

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
