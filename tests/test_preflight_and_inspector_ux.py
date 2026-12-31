# Pixem
# Copyright 2026 - Ricardo Quesada

"""Offscreen Qt UI and state integration tests for pre-flight checks and inspector tools.

Covers Layer Lock, Basting Box state/rendering/playback, Fabric Presets UI,
Density Map overlay, Pre-Flight Issues Pill + Spotlight + Fixes, Find Stitch
navigation, and MCP Status Chip lifecycle telemetry.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent, QPixmap
from PySide6.QtWidgets import QApplication
from test_helpers import isolated_preferences

from canvas import ViewMode
from canvas_stitch_renderer import needle_position_at_limit
from embroidery import (
    BASTING_BOX_LAYER_UUID,
    IssueKind,
    match_fabric_preset,
)
from find_stitch_dialog import FindStitchDialog
from layer import ImageLayer
from main_window import MainWindow
from mcp_status_widget import McpCallRecord, McpServerState
from preference_dialog import PreferenceDialog
from state import State


def _make_solid_layer(
    width: int = 4,
    height: int = 4,
    color: str = "#ed171f",
    name: str = "Sprite",
    position: tuple[float, float] = (20.0, 20.0),
) -> ImageLayer:
    img = QImage(width, height, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    layer = ImageLayer(img)
    layer.name = name
    layer.properties.position = position
    layer.create_partitions()
    return layer


class TestPreflightAndInspectorUx(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def _create_window_with_layer(
        self,
        *,
        width: int = 4,
        height: int = 4,
        position: tuple[float, float] = (20.0, 20.0),
        name: str = "Sprite",
    ) -> tuple[MainWindow, ImageLayer]:
        window = MainWindow()
        window.resize(1100, 800)
        window._on_new_project()
        layer = _make_solid_layer(width=width, height=height, position=position, name=name)
        assert window.state is not None
        window.state.add_layer(layer)
        QApplication.processEvents()
        return window, layer

    @staticmethod
    def _close_window_cleanly(window: MainWindow) -> None:
        for idx in range(window._tab_widget.count()):
            doc = window._tab_widget.widget(idx)
            if hasattr(doc, "state") and doc.state is not None:
                doc.state.undo_stack.setClean()
        window.close()

    def test_layer_lock_undo_serialization_and_canvas_guards(self):
        with isolated_preferences():
            window, layer = self._create_window_with_layer()
            try:
                state = window.state
                assert state is not None
                canvas = window.canvas
                assert canvas is not None

                self.assertFalse(layer.locked)
                state.set_layer_locked(layer, True)
                QApplication.processEvents()
                self.assertTrue(layer.locked)
                self.assertTrue(window._locked_checkbox.isChecked())
                self.assertFalse(window._position_x_spinbox.isEnabled())
                self.assertTrue(window._visible_checkbox.isEnabled())
                self.assertTrue(window._locked_checkbox.isEnabled())
                self.assertFalse(window._delete_layer_action.isEnabled())
                self.assertFalse(window._flip_horizontal_action.isEnabled())
                self.assertIn("🔒", window._layer_list.item(0).text())

                # Locked layer blocks arrow nudge and Delete on canvas.
                orig_pos = (layer.position.x(), layer.position.y())
                nudge_evt = QKeyEvent(
                    QKeyEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier
                )
                canvas.keyPressEvent(nudge_evt)
                self.assertEqual((layer.position.x(), layer.position.y()), orig_pos)

                del_evt = QKeyEvent(
                    QKeyEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier
                )
                canvas.keyPressEvent(del_evt)
                self.assertEqual(len(state.layers), 1)

                # Serialization round-trip preserves locked=True.
                with tempfile.TemporaryDirectory() as tmpdir:
                    proj_path = os.path.join(tmpdir, "locked.pixemproj")
                    self.assertTrue(state.save_to_filename(proj_path))
                    reloaded = State.load_from_filename(proj_path)
                    self.assertIsNotNone(reloaded)
                    assert reloaded is not None
                    self.assertTrue(reloaded.layers[0].locked)

                # Unlock All Layers is atomic and undoable.
                unlocked = state.unlock_all_layers()
                self.assertEqual(unlocked, 1)
                self.assertFalse(layer.locked)
                state.undo_stack.undo()
                self.assertTrue(layer.locked)
            finally:
                self._close_window_cleanly(window)

    def test_fabric_preset_panel_apply_and_document_properties(self):
        with isolated_preferences():
            window, layer1 = self._create_window_with_layer(name="Sprite1")
            try:
                state = window.state
                assert state is not None
                layer2 = _make_solid_layer(name="Sprite2", position=(40.0, 40.0))
                state.add_layer(layer2)
                QApplication.processEvents()

                # Apply Knit preset via State and verify EmbroideryParamsPanel syncs.
                changed = state.apply_fabric_preset_to_all_layers("knit")
                self.assertEqual(changed, 2)
                QApplication.processEvents()
                self.assertEqual(state.fabric_preset, "knit")
                self.assertEqual(match_fabric_preset(layer1.embroidery_params), "knit")
                self.assertEqual(match_fabric_preset(layer2.embroidery_params), "knit")
                self.assertEqual(window._fabric_preset_combo.currentData(), "knit")

                # Single undo reverts both layers and document preset cleanly.
                state.undo_stack.undo()
                QApplication.processEvents()
                self.assertEqual(state.fabric_preset, "custom")
                self.assertEqual(layer1.embroidery_params.pull_compensation_mm, 0.0)

                # Document Properties dialog reads/writes fabric preset and basting settings.
                dialog = PreferenceDialog(state)
                try:
                    knit_idx = dialog._doc_fabric_combo.findData("leather")
                    self.assertGreater(knit_idx, 0)
                    dialog._doc_fabric_combo.setCurrentIndex(knit_idx)
                    dialog._basting_enabled_checkbox.setChecked(True)
                    dialog._basting_margin_spinbox.setValue(7.5)
                    dialog._basting_length_spinbox.setValue(8.0)
                    dialog._apply()
                finally:
                    dialog.close()

                self.assertEqual(state.fabric_preset, "leather")
                self.assertTrue(state.basting_box_enabled)
                self.assertAlmostEqual(state.basting_box_margin_mm, 7.5)
                self.assertAlmostEqual(state.basting_box_stitch_length_mm, 8.0)
            finally:
                self._close_window_cleanly(window)

    def test_basting_box_rendering_playback_and_serialization(self):
        with isolated_preferences():
            window, _layer = self._create_window_with_layer()
            try:
                state = window.state
                doc = window.active_document
                assert state is not None and doc is not None

                state.set_basting_box_settings(enabled=True, margin_mm=5.0, stitch_length_mm=6.0)
                plan = doc.stitch_cache.ensure_up_to_date(state)
                self.assertGreaterEqual(len(plan.blocks), 2)
                self.assertTrue(plan.blocks[0].is_basting)
                self.assertEqual(plan.blocks[0].layer_uuid, BASTING_BOX_LAYER_UUID)

                # First needle position lands on the basting perimeter.
                first_pt = needle_position_at_limit(plan, state, 1)
                self.assertIsNotNone(first_pt)

                # Paint directly via _paint_to_qimage (raises immediately on any paint bug)
                # across Pixel View, full Realistic/Technical Stitch View, and partial playback.
                target_img = QImage(300, 300, QImage.Format.Format_ARGB32)
                doc.view_mode = ViewMode.PIXEL
                doc.canvas._paint_to_qimage(target_img, True, True, True)
                doc.view_mode = ViewMode.REALISTIC_STITCH
                doc.canvas._paint_to_qimage(target_img, True, True, True)
                doc.view_mode = ViewMode.TECHNICAL_STITCH
                doc.canvas._paint_to_qimage(target_img, True, True, True)
                doc.view_mode = ViewMode.REALISTIC_STITCH
                doc.set_stitch_player_visible(True)
                doc.stitch_player.seek(5)
                doc.canvas._paint_to_qimage(target_img, True, True, True)

                # Round-trip save/load preserves basting settings.
                with tempfile.TemporaryDirectory() as tmpdir:
                    proj_path = os.path.join(tmpdir, "basting.pixemproj")
                    self.assertTrue(state.save_to_filename(proj_path))
                    reloaded = State.load_from_filename(proj_path)
                    self.assertIsNotNone(reloaded)
                    assert reloaded is not None
                    self.assertTrue(reloaded.basting_box_enabled)
                    self.assertAlmostEqual(reloaded.basting_box_margin_mm, 5.0)
                    self.assertAlmostEqual(reloaded.basting_box_stitch_length_mm, 6.0)
            finally:
                self._close_window_cleanly(window)

    def test_preflight_issues_spotlight_fix_and_density_map(self):
        with isolated_preferences():
            # Place sprite outside the hoop so EXCEEDS_HOOP triggers immediately.
            window, layer = self._create_window_with_layer(position=(-10.0, 20.0))
            try:
                state = window.state
                doc = window.active_document
                assert state is not None and doc is not None

                doc.stitch_cache.ensure_up_to_date(state)
                window._update_stitch_telemetry_label()
                report = doc.stitch_cache.preflight_report
                self.assertGreaterEqual(report.error_count, 1)
                self.assertIn("✕", window._issues_status_button.text())

                hoop_issue = next(i for i in report.issues if i.kind == IssueKind.EXCEEDS_HOOP)
                window._on_issue_spotlight_selected(hoop_issue)
                self.assertEqual(doc.canvas.spotlight_issue, hoop_issue)
                self.assertEqual(doc.view_mode, ViewMode.REALISTIC_STITCH)

                # Toggle Density Map and paint directly so any rendering bug raises.
                window._on_toggle_density_map(True)
                self.assertTrue(doc.show_density_map)
                target_img = QImage(300, 300, QImage.Format.Format_ARGB32)
                doc.canvas._paint_to_qimage(target_img, True, True, True)
                target_pixmap = QPixmap(300, 300)
                doc.canvas._paint_to_qimage(target_pixmap, True, True, True)

                # Pressing Escape dismisses spotlight.
                esc_evt = QKeyEvent(
                    QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier
                )
                doc.canvas.keyPressEvent(esc_evt)
                self.assertIsNone(doc.canvas.spotlight_issue)

                # Applying the one-click fix centers the design inside the hoop and clears the error.
                window._on_apply_preflight_fix(hoop_issue)
                doc.stitch_cache.ensure_up_to_date(state)
                window._update_stitch_telemetry_label()
                fixed_report = doc.stitch_cache.preflight_report
                self.assertEqual(fixed_report.error_count, 0)
                self.assertGreaterEqual(layer.position.x(), 0.0)
            finally:
                self._close_window_cleanly(window)

    def test_find_stitch_dialog_and_jump_to_stitch(self):
        with isolated_preferences():
            window, _layer = self._create_window_with_layer()
            try:
                state = window.state
                doc = window.active_document
                assert state is not None and doc is not None

                plan = doc.stitch_cache.ensure_up_to_date(state)
                total = plan.compute_stats().total_stitches
                self.assertGreater(total, 10)

                dialog = FindStitchDialog(plan, initial_stitch=7, parent=window)
                try:
                    self.assertEqual(dialog.stitch_number, 7)
                    self.assertIn("Color Stop 1/", dialog._context_label.text())
                finally:
                    dialog.close()

                self.assertEqual(doc.view_mode, ViewMode.PIXEL)
                self.assertTrue(doc.jump_to_stitch(7))
                self.assertEqual(doc.view_mode, ViewMode.REALISTIC_STITCH)
                self.assertTrue(doc.stitch_player_visible)
                self.assertEqual(doc.stitch_player.current_stitch, 7)
                self.assertEqual(doc.canvas.stitch_limit, 7)
            finally:
                self._close_window_cleanly(window)

    def test_mcp_status_chip_lifecycle_and_call_history(self):
        with isolated_preferences():
            window, _layer = self._create_window_with_layer()
            try:
                self.assertEqual(window._mcp_status_button.server_state, McpServerState.DISABLED)

                window.on_mcp_status_changed(McpServerState.LISTENING, port=9123)
                self.assertEqual(window._mcp_status_button.server_state, McpServerState.LISTENING)
                self.assertEqual(window._mcp_status_button.port, 9123)
                self.assertEqual(
                    window._mcp_status_popover.endpoint_url(), "http://127.0.0.1:9123/mcp"
                )

                rec = McpCallRecord(
                    timestamp_str="12:00:00",
                    tool_name="pixem_get_project_info",
                    args_preview="",
                    elapsed_ms=4.2,
                    success=True,
                )
                window.on_mcp_tool_called(rec)
                self.assertEqual(window._mcp_status_button.server_state, McpServerState.ACTIVE)
                self.assertEqual(len(window._mcp_status_popover.call_history), 1)
                self.assertEqual(
                    window._mcp_status_popover.call_history[0].tool_name,
                    "pixem_get_project_info",
                )

                window.on_mcp_status_changed(McpServerState.ERROR, error_message="Port in use")
                self.assertEqual(window._mcp_status_button.server_state, McpServerState.ERROR)
                self.assertIn("Port in use", window._mcp_status_button.toolTip())
            finally:
                self._close_window_cleanly(window)


if __name__ == "__main__":
    unittest.main()
