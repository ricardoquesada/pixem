# Pixem
# Copyright 2026 - Ricardo Quesada

"""Tests PM-01..PM-05 and Section 4 security checks for Stitch Player, UI, and MCP tools."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

import pystitch
from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal
from PySide6.QtGui import QColor, QImage, QKeyEvent
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QFileDialog, QMessageBox

import canvas as canvas_mod
import main_window as main_window_mod
import state as state_mod
from canvas import ViewMode
from document import Document
from embroidery.model import (
    ColorBlock,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchRun,
    ThreadSpec,
)
from embroidery.threads import hex_to_rgb
from embroidery_export_dialog import PES_MAX_COLOR_STOPS, EmbroideryExportOptionsDialog
from layer import EmbroideryParameters, ImageLayer, Layer, LayerProperties, TextLayer
from main_window import MainWindow
from mcp_server import McpBridge, McpServerThread
from partition import Partition
from res import rc_resources  # noqa: F401
from shape import Path as ShapePath
from shape import Point, Rect
from state import State
from stitch_player_widget import ColorTimelineSlider, StitchPlayerWidget


class _HermeticPrefs(QObject):
    """Isolated preferences double so GUI tests never mutate host QSettings."""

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
        return (4.0, 4.0)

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

    def get_last_project_dir(self) -> str:
        return ""

    def set_last_project_dir(self, directory: str) -> None:
        pass

    def get_last_image_dir(self) -> str:
        return ""

    def set_last_image_dir(self, directory: str) -> None:
        pass


def _make_two_color_state() -> tuple[State, Layer]:
    """Create a 4x2 State with two 4-pixel partitions (Red & Blue) inside a 4x4 in hoop."""
    state = State()
    state.hoop_size = (4.0, 4.0)
    img = QImage(4, 2, QImage.Format.Format_ARGB32)
    img.fill(QColor("#00000000"))
    for x in range(4):
        img.setPixelColor(x, 0, QColor("#ff0000"))
        img.setPixelColor(x, 1, QColor("#0000ff"))
    layer = Layer(img)
    layer.name = "BiColor"
    layer.properties = LayerProperties(position=(10.0, 10.0), pixel_size=(2.5, 2.5))
    layer.create_partitions(QColor(0, 0, 0, 0))
    state.add_layer(layer)
    state.undo_stack.clear()
    return state, layer


def _make_synthetic_plan(
    block_specs: list[tuple[str, str, int]],
    hoop_size_mm: tuple[float, float] = (100.0, 100.0),
) -> StitchPlan:
    """Build a StitchPlan from (hex, thread_name, stitch_count) specs."""
    blocks: list[ColorBlock] = []
    x_cursor = 0.0
    for color_hex, name, count in block_specs:
        stitches = [Stitch(x_cursor + idx * 0.5, 0.0, StitchCommand.STITCH) for idx in range(count)]
        x_cursor += count * 0.5
        blocks.append(
            ColorBlock(
                color_hex=color_hex,
                thread=ThreadSpec(hex_color=color_hex, rgb=hex_to_rgb(color_hex), name=name),
                runs=[StitchRun(stitches=stitches)],
            )
        )
    return StitchPlan(hoop_size_mm=hoop_size_mm, blocks=blocks)


def _cleanup_window(win: MainWindow) -> None:
    """Marks all open document tabs clean and closes a MainWindow headlessly."""
    for idx in range(win._tab_widget.count()):
        w = win._tab_widget.widget(idx)
        if isinstance(w, Document):
            w.state.undo_stack.setClean()
    win.close()


class TestStitchPlayerAndMcp(unittest.TestCase):
    """End-to-end tests for StitchPlayerWidget, MainWindow, Export Dialog, and MCP."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._prefs = _HermeticPrefs()
        self._patches = [
            patch.object(
                main_window_mod, "get_global_preferences", return_value=self._prefs, autospec=True
            ),
            patch.object(
                state_mod, "get_global_preferences", return_value=self._prefs, autospec=True
            ),
            patch.object(
                canvas_mod, "get_global_preferences", return_value=self._prefs, autospec=True
            ),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def _new_window(self) -> MainWindow:
        win = MainWindow()
        self.addCleanup(lambda: _cleanup_window(win))
        return win

    def _run_mcp_tool(
        self,
        server_thread: McpServerThread,
        tool_name: str,
        arguments: dict | None = None,
    ) -> dict:
        args = arguments or {}
        result_future: Future = Future()

        def worker() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                res = loop.run_until_complete(
                    server_thread.mcp.call_tool(tool_name, arguments=args)
                )
                result_future.set_result(res)
            except Exception as exc:  # noqa: BLE001 - surface loop exceptions on test Future
                result_future.set_exception(exc)
            finally:
                loop.close()

        thread = threading.Thread(target=worker)
        thread.start()
        deadline = time.monotonic() + 5.0
        while not result_future.done():
            QCoreApplication.processEvents()
            time.sleep(0.01)
            if time.monotonic() > deadline:
                self.fail(f"Timed out waiting for MCP tool '{tool_name}'")
        thread.join()

        content_list, _meta = result_future.result()
        self.assertGreater(len(content_list), 0)
        return json.loads(content_list[0].text)

    # ------------------------------------------------------------------
    # PM-01: StitchPlayerWidget transport, coalesced color stops, speeds, K key
    # ------------------------------------------------------------------
    def test_pm01_stitch_player_transport_coalescing_clamping_and_space_preservation(self) -> None:
        player = StitchPlayerWidget()
        self.addCleanup(player.cleanup)

        # Adjacent equal-color blocks (#ff0000 + #ff0000) coalesce into 1 color stop!
        plan = _make_synthetic_plan(
            [
                ("#ff0000", "Crimson Part A", 40),
                ("#ff0000", "Crimson Part B", 60),
                ("#0000ff", "Cobalt Blue", 50),
                ("#00aa00", "Forest Green", 50),
            ]
        )
        observed_limits: list[int | None] = []
        player.stitch_limit_changed.connect(observed_limits.append)

        player.set_plan(plan)
        self.assertEqual(player.total_stitches, 200)
        self.assertEqual(player.color_block_count, 3)  # coalesced, NOT 4
        self.assertEqual(player.current_stitch, 0)
        self.assertEqual(player.current_color_index, 1)
        self.assertTrue(player._play_pause_btn.isEnabled())
        self.assertTrue(player._slider.isEnabled())

        # Color stop jumps align with coalesced boundaries: 0 -> 100 -> 150 -> 200
        player.next_color()
        self.assertEqual(player.current_stitch, 100)
        self.assertEqual(player.current_color_index, 2)
        self.assertEqual(player._thread_label.text(), "Cobalt Blue")

        player.next_color()
        self.assertEqual(player.current_stitch, 150)
        self.assertEqual(player.current_color_index, 3)
        self.assertIn("Stitch 150 / 200 · Color 3 / 3", player._readout_label.text())

        player.prev_color()
        self.assertEqual(player.current_stitch, 100)
        player.prev_color()
        self.assertEqual(player.current_stitch, 0)

        # Single stitch step and boundary jump
        player.step_forward(5)
        self.assertEqual(player.current_stitch, 5)
        player.step_backward(2)
        self.assertEqual(player.current_stitch, 3)
        player.step_to_end()
        self.assertEqual(player.current_stitch, 200)
        player.step_to_start()
        self.assertEqual(player.current_stitch, 0)

        # 16x speed playback via ticks (and 0.25x accumulation)
        player.set_speed_multiplier(16.0)
        player.play()
        self.assertTrue(player.is_playing)
        for _ in range(10):
            player._on_playback_tick()
        self.assertGreater(player.current_stitch, 25)
        player.pause()
        self.assertFalse(player.is_playing)

        # Slow 0.25x speed still advances via fractional accumulator
        before_slow = player.current_stitch
        player.set_speed_multiplier(0.25)
        player.play()
        for _ in range(25):
            player._on_playback_tick()
        self.assertGreater(player.current_stitch, before_slow)
        player.pause()

        # Render custom segmented slider smoke check
        pixmap = player._slider.grab()
        self.assertFalse(pixmap.isNull())

        # Mid-edit clamping when plan shrinks below current_stitch
        player.seek(160)
        self.assertEqual(player.current_stitch, 160)
        shorter_plan = _make_synthetic_plan([("#ff0000", "Crimson", 80)])
        player.set_plan(shorter_plan)
        self.assertEqual(player.total_stitches, 80)
        self.assertEqual(player.current_stitch, 80)

        # Empty plan disables playback controls
        empty_plan = _make_synthetic_plan([])
        player.set_plan(empty_plan)
        self.assertEqual(player.total_stitches, 0)
        self.assertFalse(player.is_playing)
        self.assertFalse(player._play_pause_btn.isEnabled())
        self.assertFalse(player._slider.isEnabled())
        player.play()
        self.assertFalse(player.is_playing)

    def test_pm01b_window_k_shortcut_vs_canvas_space_pan_and_tab_switch_pause(self) -> None:
        win = self._new_window()
        s1, _ = _make_two_color_state()
        s2, _ = _make_two_color_state()
        doc1 = win._create_document(s1)
        doc1.stitch_cache.ensure_up_to_date(s1)

        # Global Play/Pause is bound to K (NOT Space)
        self.assertEqual(win._play_pause_stitch_action.shortcut().toString(), "K")
        win._play_pause_stitch_action.trigger()
        self.assertTrue(doc1.stitch_player_visible)
        self.assertTrue(doc1.stitch_player.is_playing)
        self.assertEqual(doc1.view_mode, ViewMode.REALISTIC_STITCH)

        # Triggering K again pauses cleanly
        win._play_pause_stitch_action.trigger()
        self.assertFalse(doc1.stitch_player.is_playing)

        # Start playback again and verify switching to doc2 auto-pauses doc1
        win._play_pause_stitch_action.trigger()
        self.assertTrue(doc1.stitch_player.is_playing)
        doc2 = win._create_document(s2)
        self.assertIs(win.active_document, doc2)
        self.assertFalse(doc1.stitch_player.is_playing)

        # Canvas Space key must stay bound to canvas panning, not stitch playback!
        win._tab_widget.setCurrentWidget(doc1)
        self.assertFalse(doc1.stitch_player.is_playing)
        space_press = QKeyEvent(
            QKeyEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier
        )
        QApplication.sendEvent(doc1.canvas, space_press)
        self.assertTrue(doc1.canvas._space_held)
        self.assertFalse(doc1.stitch_player.is_playing)
        space_release = QKeyEvent(
            QKeyEvent.Type.KeyRelease, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier
        )
        QApplication.sendEvent(doc1.canvas, space_release)
        self.assertFalse(doc1.canvas._space_held)

    # ------------------------------------------------------------------
    # PM-02: View modes, toggle flags, tab sync, and rich status bar
    # ------------------------------------------------------------------
    def test_pm02_view_mode_sync_across_tabs_and_status_bar_telemetry(self) -> None:
        win = self._new_window()
        # No document open disables view actions
        self.assertFalse(win._pixel_view_action.isEnabled())
        self.assertFalse(win._export_action.isEnabled())

        s1, _ = _make_two_color_state()
        s2, _ = _make_two_color_state()
        doc1 = win._create_document(s1)
        doc2 = win._create_document(s2)

        # Switch doc2 to Technical Stitch View, disable jumps, enable underlay
        win._technical_stitch_view_action.trigger()
        win._show_jump_stitches_action.trigger()
        win._show_pixel_underlay_action.trigger()

        self.assertEqual(doc2.view_mode, ViewMode.TECHNICAL_STITCH)
        self.assertFalse(doc2.show_jump_stitches)
        self.assertTrue(doc2.show_pixel_underlay_in_stitch_view)

        # doc1 must remain untouched in its own defaults!
        self.assertEqual(doc1.view_mode, ViewMode.PIXEL)
        self.assertTrue(doc1.show_jump_stitches)
        self.assertFalse(doc1.show_pixel_underlay_in_stitch_view)

        # Switching back to doc1 syncs QActions WITHOUT altering doc1 or doc2
        win._tab_widget.setCurrentWidget(doc1)
        self.assertTrue(win._pixel_view_action.isChecked())
        self.assertTrue(win._show_jump_stitches_action.isChecked())
        self.assertFalse(win._show_pixel_underlay_action.isChecked())
        self.assertEqual(doc2.view_mode, ViewMode.TECHNICAL_STITCH)

        # Status bar reflects live stitch telemetry and hoop warning state
        plan = doc1.stitch_cache.ensure_up_to_date(s1)
        self.assertGreater(plan.compute_stats().total_stitches, 0)
        QCoreApplication.processEvents()
        self.assertIn("Stitches:", win._stitch_telemetry_label.text())
        self.assertNotIn("Hoop Exceeded", win._stitch_telemetry_label.text())

        # Shrink hoop so stats.exceeds_hoop turns True -> warning indicator appears
        s1.hoop_size = (0.1, 0.1)
        doc1.stitch_cache.ensure_up_to_date(s1)
        QCoreApplication.processEvents()
        self.assertIn("Hoop Exceeded", win._stitch_telemetry_label.text())

    # ------------------------------------------------------------------
    # PM-03: Export dialog defaults, warnings, and export_filename separation
    # ------------------------------------------------------------------
    def test_pm03_export_options_dialog_and_export_path_separation(self) -> None:
        state, _ = _make_two_color_state()
        win = self._new_window()
        doc = win._create_document(state)
        plan = doc.stitch_cache.ensure_up_to_date(state)

        dlg = EmbroideryExportOptionsDialog(plan=plan, hoop_size_mm=plan.hoop_size_mm, parent=win)
        self.assertEqual(dlg.origin_mode, "design_center")
        self.assertFalse(dlg.snap_to_pec)
        self.assertEqual(dlg.warnings, [])

        # Exceeding hoop + >127 color stops emit non-blocking warnings
        many_blocks = [("#ff0000" if i % 2 == 0 else "#0000ff", f"C{i}", 1) for i in range(130)]
        warn_plan = _make_synthetic_plan(many_blocks, hoop_size_mm=(5.0, 5.0))
        warn_dlg = EmbroideryExportOptionsDialog(
            plan=warn_plan, hoop_size_mm=(5.0, 5.0), parent=win
        )
        self.assertGreaterEqual(len(warn_dlg.warnings), 2)
        self.assertGreater(len(warn_dlg.warnings), 0)
        self.assertEqual(PES_MAX_COLOR_STOPS, 127)
        self.assertTrue(any("exceeds" in w.lower() for w in warn_dlg.warnings))
        self.assertTrue(any("127" in w for w in warn_dlg.warnings))

        # Selecting hoop_center and snap_to_pec propagates cleanly
        hoop_idx = warn_dlg._origin_combo.findData("hoop_center")
        warn_dlg._origin_combo.setCurrentIndex(hoop_idx)
        warn_dlg._snap_pec_checkbox.setChecked(True)
        self.assertEqual(warn_dlg.origin_mode, "hoop_center")
        self.assertTrue(warn_dlg.snap_to_pec)

        # Exporting embroidery leaves SVG export_filename untouched; legacy SVG keeps working
        state.properties.export_filename = "/legacy/path.svg"
        with tempfile.TemporaryDirectory() as tmpdir:
            pes_path = os.path.join(tmpdir, "out.pes")
            with (
                patch.object(
                    EmbroideryExportOptionsDialog,
                    "exec",
                    autospec=True,
                    return_value=QDialog.DialogCode.Accepted,
                ),
                patch.object(
                    QFileDialog,
                    "getSaveFileName",
                    autospec=True,
                    return_value=(pes_path, "Brother PES (*.pes)"),
                ),
            ):
                win._on_export_embroidery_as()

            self.assertTrue(os.path.exists(pes_path))
            self.assertEqual(state.properties.embroidery_export_filename, pes_path)
            self.assertEqual(state.properties.export_filename, "/legacy/path.svg")

            # Legacy SVG action remains intact & marked Temporary
            self.assertIn("Temporary", win._export_legacy_svg_action.text())
            svg_path = os.path.join(tmpdir, "legacy.svg")
            with patch.object(
                QFileDialog,
                "getSaveFileName",
                autospec=True,
                return_value=(svg_path, "SVG (*.svg)"),
            ):
                win._on_export_legacy_svg()
            self.assertTrue(os.path.exists(svg_path))

    # ------------------------------------------------------------------
    # PM-04 & Section 4 Security: MCP Tools + Validation + Localhost + Stateless
    # ------------------------------------------------------------------
    def test_pm04_mcp_embroidery_tools_parity_undo_and_headless_export(self) -> None:
        state, layer = _make_two_color_state()
        win = self._new_window()
        doc = win._create_document(state)
        bridge = McpBridge()
        server_thread = McpServerThread(bridge, port=8144)
        win.setup_mcp_bridge(bridge)

        # Sec-01: Localhost-only server host binding
        self.assertEqual(server_thread.mcp.settings.host, "127.0.0.1")

        # 1. pixem_get_layer_details exposes all 9 embroidery_params keys
        details = self._run_mcp_tool(
            server_thread, "pixem_get_layer_details", {"layer_uuid": layer.uuid}
        )
        self.assertTrue(details["success"])
        self.assertIn("embroidery_params", details)
        self.assertEqual(details["embroidery_params"]["fill_method"], "contour_fill")
        self.assertAlmostEqual(details["embroidery_params"]["row_spacing_mm"], 0.35)
        self.assertEqual(details["embroidery_params"]["cross_stitch_passes"], 1)

        # 2. pixem_set_layer_embroidery_params commits via undo stack
        upd = self._run_mcp_tool(
            server_thread,
            "pixem_set_layer_embroidery_params",
            {
                "layer_uuid": layer.uuid,
                "fill_method": "cross_stitch",
                "cross_stitch_passes": 2,
                "row_spacing_mm": 0.4,
            },
        )
        self.assertTrue(upd["success"])
        self.assertEqual(layer.embroidery_params.fill_method, "cross_stitch")
        self.assertEqual(layer.embroidery_params.cross_stitch_passes, 2)
        self.assertTrue(state.undo_stack.canUndo())

        undo_res = self._run_mcp_tool(server_thread, "pixem_undo")
        self.assertTrue(undo_res["success"])
        self.assertEqual(layer.embroidery_params.fill_method, "contour_fill")

        # 3. pixem_get_stitch_plan_summary returns complete stats & coalesced blocks
        summary = self._run_mcp_tool(server_thread, "pixem_get_stitch_plan_summary")
        self.assertTrue(summary["success"])
        self.assertGreater(summary["total_stitches"], 0)
        self.assertEqual(summary["color_stops"], 2)
        self.assertEqual(summary["color_changes"], 1)
        self.assertEqual(len(summary["blocks"]), 2)
        self.assertEqual(summary["warnings"], [])

        # Exceeding hoop returns a single deduplicated hoop warning in MCP summary
        state.hoop_size = (0.1, 0.1)
        oob_summary = self._run_mcp_tool(server_thread, "pixem_get_stitch_plan_summary")
        self.assertTrue(oob_summary["success"])
        self.assertTrue(oob_summary["exceeds_hoop"])
        self.assertEqual(len(oob_summary["warnings"]), 1)
        self.assertIn("exceeds hoop", oob_summary["warnings"][0].lower())
        state.hoop_size = (4.0, 4.0)

        # 4. pixem_render_stitch_preview is 100% stateless & returns valid PNGs
        self.assertEqual(doc.view_mode, ViewMode.PIXEL)
        self.assertIsNone(doc.canvas.stitch_limit)
        for mode in ("pixel", "realistic", "technical"):
            preview = self._run_mcp_tool(
                server_thread,
                "pixem_render_stitch_preview",
                {"view_mode": mode, "max_stitches": 12 if mode != "pixel" else None},
            )
            self.assertTrue(preview["success"])
            raw_bytes = base64.b64decode(preview["image_base64"])
            decoded = QImage.fromData(raw_bytes, "PNG")
            self.assertFalse(decoded.isNull())
        self.assertEqual(doc.view_mode, ViewMode.PIXEL)
        self.assertIsNone(doc.canvas.stitch_limit)

        # 5. pixem_export_embroidery runs strictly headlessly (zero dialogs!)
        with tempfile.TemporaryDirectory() as tmpdir:
            pes_out = os.path.join(tmpdir, "mcp_design.pes")
            dst_out = os.path.join(tmpdir, "mcp_design.dst")
            with (
                patch.object(
                    QDialog,
                    "exec",
                    autospec=True,
                    side_effect=AssertionError("No modal QDialog allowed"),
                ),
                patch.object(
                    QMessageBox,
                    "warning",
                    autospec=True,
                    side_effect=AssertionError("No QMessageBox allowed"),
                ),
                patch.object(
                    QFileDialog,
                    "getSaveFileName",
                    autospec=True,
                    side_effect=AssertionError("No QFileDialog allowed"),
                ),
            ):
                res_pes = self._run_mcp_tool(
                    server_thread,
                    "pixem_export_embroidery",
                    {"filepath": pes_out, "origin_mode": "design_center", "snap_to_pec": False},
                )
                res_dst = self._run_mcp_tool(
                    server_thread,
                    "pixem_export_embroidery",
                    {"filepath": dst_out, "origin_mode": "hoop_center", "snap_to_pec": True},
                )

            self.assertTrue(res_pes["success"])
            self.assertTrue(res_dst["success"])
            self.assertTrue(os.path.exists(pes_out))
            self.assertTrue(os.path.exists(dst_out))

            readback = pystitch.read(pes_out)
            self.assertGreater(len(readback.stitches), 0)

    def test_pm05_security_validation_and_clean_close(self) -> None:
        """Section 4 security checks: strict MCP bounds/type/path rejection & clean teardown."""
        state, layer = _make_two_color_state()
        win = self._new_window()
        doc = win._create_document(state)
        bridge = McpBridge()
        server_thread = McpServerThread(bridge, port=8145)
        win.setup_mcp_bridge(bridge)

        # Invalid embroidery parameter payloads MUST fail cleanly without mutating state
        invalid_param_cases = [
            {"row_spacing_mm": 0.0},
            {"row_spacing_mm": 0.0001},
            {"row_spacing_mm": -0.5},
            {"row_spacing_mm": 5.0},
            {"cross_stitch_passes": 0},
            {"cross_stitch_passes": 99},
            {"cross_stitch_passes": True},
            {"fill_method": "unknown_fill"},
            {"pull_compensation_mm": -1.0},
            {"max_stitch_length_mm": 0.0},
            {"params": {"unknown_key": 123}},
        ]
        initial_undo_count = state.undo_stack.count()
        for bad_args in invalid_param_cases:
            with self.subTest(bad_args=bad_args):
                payload = {"layer_uuid": layer.uuid, **bad_args}
                res = self._run_mcp_tool(
                    server_thread, "pixem_set_layer_embroidery_params", payload
                )
                self.assertFalse(res["success"])
                self.assertEqual(state.undo_stack.count(), initial_undo_count)

        # NaN / Inf and boolean-as-float direct slot validation check
        for bad_direct in (
            {"row_spacing_mm": float("nan")},
            {"row_spacing_mm": float("inf")},
            {"pull_compensation_mm": True},
            {"odd_pixel_angle_degrees": 361},
        ):
            fut: Future = Future()
            win._on_mcp_set_layer_embroidery_params(layer.uuid, bad_direct, fut)
            res = fut.result()
            self.assertFalse(res["success"])

        # Invalid export paths & options MUST fail headlessly without creating files
        with tempfile.TemporaryDirectory() as tmpdir:
            nonexistent_dir = os.path.join(tmpdir, "missing_dir", "design.pes")
            invalid_exports = [
                {"filepath": ""},
                {"filepath": "   "},
                {"filepath": os.path.join(tmpdir, "bad\x00.pes")},
                {"filepath": os.path.join(tmpdir, "bad.txt")},
                {"filepath": os.path.join(tmpdir, "../evil.exe")},
                {"filepath": tmpdir},
                {"filepath": nonexistent_dir},
                {"filepath": os.path.join(tmpdir, "ok.pes"), "origin_mode": "invalid_origin"},
            ]
            with (
                patch.object(
                    QDialog, "exec", autospec=True, side_effect=AssertionError("No QDialog")
                ),
                patch.object(
                    QMessageBox,
                    "warning",
                    autospec=True,
                    side_effect=AssertionError("No QMessageBox"),
                ),
            ):
                for bad_export in invalid_exports:
                    with self.subTest(bad_export=bad_export):
                        res = self._run_mcp_tool(
                            server_thread, "pixem_export_embroidery", bad_export
                        )
                        self.assertFalse(res["success"])

        # Invalid render preview arguments fail cleanly
        for bad_preview in (
            {"view_mode": "wireframe"},
            {"view_mode": "realistic", "max_stitches": -1},
            {"view_mode": "realistic", "max_stitches": True},
        ):
            res = self._run_mcp_tool(server_thread, "pixem_render_stitch_preview", bad_preview)
            self.assertFalse(res["success"])

        # Closing tab cleans up stitch player & cache timers safely
        doc.stitch_player.play()
        win._tab_widget.tabCloseRequested.emit(0)
        QCoreApplication.processEvents()
        self.assertFalse(doc.stitch_player.is_playing)
        self.assertIsNone(win.active_document)

    def test_pm06_pixel_mode_live_telemetry_and_player_sync_across_mutations(self) -> None:
        """Layer/partition/route mutations keep telemetry & player live in PIXEL mode."""
        state, layer1 = _make_two_color_state()
        win = self._new_window()
        doc = win._create_document(state)
        self.assertEqual(doc.view_mode, ViewMode.PIXEL)

        initial_stitches = doc.stitch_player.total_stitches
        self.assertGreater(initial_stitches, 0)
        self.assertIn(f"Stitches: {initial_stitches:,}", win._stitch_telemetry_label.text())
        self.assertIn("Colors: 2", win._stitch_telemetry_label.text())

        # 1. Layer property change (pixel_size scaling) updates telemetry & player in PIXEL mode
        larger_props = LayerProperties(
            position=layer1.properties.position,
            rotation=layer1.properties.rotation,
            pixel_size=(5.0, 5.0),
            visible=True,
            opacity=1.0,
        )
        state.set_layer_properties(layer1, larger_props)
        scaled_stitches = doc.stitch_player.total_stitches
        self.assertGreater(scaled_stitches, initial_stitches)
        self.assertIn(f"Stitches: {scaled_stitches:,}", win._stitch_telemetry_label.text())

        # 2. Adding a second layer updates telemetry & player immediately
        img2 = QImage(3, 1, QImage.Format.Format_ARGB32)
        img2.fill(QColor("#00ff00"))
        layer2 = Layer(img2)
        layer2.name = "GreenAccent"
        layer2.properties = LayerProperties(position=(25.0, 25.0), pixel_size=(3.0, 3.0))
        layer2.create_partitions(QColor(0, 0, 0, 0))
        state.add_layer(layer2)
        self.assertIs(state.selected_layer, layer2)
        two_layer_stitches = doc.stitch_player.total_stitches
        self.assertGreater(two_layer_stitches, scaled_stitches)
        self.assertIn("Colors: 3", win._stitch_telemetry_label.text())
        self.assertIn(f"Stitches: {two_layer_stitches:,}", win._stitch_telemetry_label.text())

        # 3. Updating partition route on UNSELECTED layer1 refreshes telemetry & player
        l1_keys = list(layer1.partitions.keys())
        part1 = layer1.partitions[l1_keys[0]]
        extra_route = [
            *part1.route,
            Rect(0, 0),
            ShapePath([Point(0, 0), Point(3, 0)]),
        ]
        state.update_partition_route(layer1, part1, extra_route)
        routed_stitches = doc.stitch_player.total_stitches
        self.assertNotEqual(routed_stitches, two_layer_stitches)
        self.assertIn(f"Stitches: {routed_stitches:,}", win._stitch_telemetry_label.text())

        # 4. Reordering partitions on UNSELECTED layer1 syncs player blocks cleanly
        first_hex_before = doc.stitch_cache.plan.coalesced_export_blocks()[0].color_hex
        reversed_parts = {k: layer1.partitions[k] for k in reversed(l1_keys)}
        state.update_layer_partitions(layer1, reversed_parts)
        first_hex_after_part_reorder = doc.stitch_cache.plan.coalesced_export_blocks()[0].color_hex
        self.assertNotEqual(first_hex_before, first_hex_after_part_reorder)

        # 5. Reordering layers immediately updates stitch plan & telemetry
        state.reorder_layers([layer2, layer1])
        first_hex_after_layer_reorder = doc.stitch_cache.plan.coalesced_export_blocks()[0].color_hex
        self.assertEqual(first_hex_after_layer_reorder, "#00ff00")
        self.assertIn(
            f"Stitches: {doc.stitch_player.total_stitches:,}",
            win._stitch_telemetry_label.text(),
        )

        # 6. Updating layer pixels/partitions refreshes telemetry & player
        bigger_img = QImage(6, 2, QImage.Format.Format_ARGB32)
        bigger_img.fill(QColor("#00ff00"))
        tmp_layer = Layer(bigger_img)
        tmp_layer.create_partitions(QColor(0, 0, 0, 0))
        state.update_layer_image_and_partitions(layer2, bigger_img, tmp_layer.partitions)
        self.assertGreater(doc.stitch_player.total_stitches, routed_stitches)
        self.assertIn(
            f"Stitches: {doc.stitch_player.total_stitches:,}",
            win._stitch_telemetry_label.text(),
        )

        # 7. Synchronous flush clears stuck "Digitizing..." telemetry & updates player
        doc.stitch_cache._current_plan = None
        doc.stitch_cache._last_world_fingerprint = None
        doc.stitch_cache._is_digitizing = True
        win._update_stitch_telemetry_label()
        self.assertEqual(win._stitch_telemetry_label.text(), "Stitches: Digitizing...")

        fut: Future = Future()
        win._on_mcp_get_stitch_plan_summary(fut)
        summary = fut.result()
        self.assertTrue(summary["success"])
        self.assertNotEqual(win._stitch_telemetry_label.text(), "Stitches: Digitizing...")
        self.assertIn(
            f"Stitches: {summary['total_stitches']:,}", win._stitch_telemetry_label.text()
        )
        self.assertEqual(doc.stitch_player.total_stitches, summary["total_stitches"])

        # 8. Deleting all layers immediately clears telemetry & player (no stale stitch counts!)
        state.delete_layer(layer2)
        state.delete_layer(layer1)
        self.assertEqual(doc.stitch_player.total_stitches, 0)
        self.assertIn("Stitches: 0 ", win._stitch_telemetry_label.text())
        self.assertEqual(win._total_colors_label.text(), "Total Colors: 0")
        self.assertEqual(win._total_partitions_label.text(), "Total Partitions: 0")
        self.assertEqual(win._total_pixels_label.text(), "Total Pixels: 0")

    def test_mcp_schemas_bounds_dialog_empty_and_hardening(self) -> None:
        """Verify MCP numeric schemas, aligned bounds, validation, and empty export dialog."""
        # 1. Tool schemas omit "boolean" while runtime rejects True/False and out-of-range inputs.
        bridge = McpBridge()
        server = McpServerThread(bridge, port=8799)
        tools = {t.name: t.inputSchema for t in asyncio.run(server.mcp.list_tools())}
        for tool_name, keys in (
            ("pixem_set_layer_embroidery_params", ("pull_compensation_mm", "max_stitch_length_mm")),
            ("pixem_render_stitch_preview", ("max_stitches",)),
            ("pixem_set_layer_properties", ("position_x", "rotation", "opacity", "pixel_size_x")),
            ("pixem_set_project_properties", ("hoop_size_x", "zoom_factor")),
        ):
            props_schema = tools[tool_name]["properties"]
            for key in keys:
                schema_text = json.dumps(props_schema[key])
                self.assertNotIn('"boolean"', schema_text, msg=f"{tool_name}.{key} leaked bool")

        # 2. Empty stitch plan disables Export... button in EmbroideryExportOptionsDialog.
        empty_plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[])
        empty_dialog = EmbroideryExportOptionsDialog(empty_plan, (100.0, 100.0))
        ok_btn = empty_dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
        self.assertIsNotNone(ok_btn)
        self.assertFalse(ok_btn.isEnabled())

        # 3. Aligned bounds & MCP validation hardening in MainWindow slots.
        state = State()
        img = QImage(2, 2, QImage.Format.Format_ARGB32)
        img.fill(QColor("#fe0000"))
        img.setPixelColor(1, 0, QColor("#ff0101"))
        layer = Layer(img)
        layer.create_partitions(QColor(0, 0, 0, 0))
        state.add_layer(layer)

        win = self._new_window()
        win._create_document(state)

        for bad_emb in (
            {"pull_compensation_mm": True},
            {"pull_compensation_mm": 5.5},
            {"max_stitch_length_mm": 0.1},
        ):
            fut: Future = Future()
            win._on_mcp_set_layer_embroidery_params(layer.uuid, bad_emb, fut)
            res = fut.result()
            self.assertFalse(res["success"], msg=f"Should reject {bad_emb}")

        for bad_layer_props in (
            {"opacity": float("nan")},
            {"opacity": True},
            {"rotation": False},
            {"pixel_size": (0.0, 1.0)},
            {"pixel_aspect_ratio_mode": "invalid"},
        ):
            fut_lp: Future = Future()
            win._on_mcp_set_layer_properties(layer.uuid, bad_layer_props, fut_lp)
            self.assertFalse(fut_lp.result()["success"], msg=f"Should reject {bad_layer_props}")

        for bad_proj_props in (
            {"hoop_size": (0.0, 4.0)},
            {"zoom_factor": float("inf")},
            {"hoop_color": "not-a-color"},
            {"hoop_visible": "yes"},
        ):
            fut_pp: Future = Future()
            win._on_mcp_set_project_properties(bad_proj_props, fut_pp)
            self.assertFalse(fut_pp.result()["success"], msg=f"Should reject {bad_proj_props}")

        # 4. _on_mcp_add_layer creates ImageLayer for image files and uses default
        # PETSCII font for text.
        with tempfile.TemporaryDirectory() as tmpdir:
            png_path = os.path.join(tmpdir, "sample.png")
            img.save(png_path, "PNG")
            fut_img: Future = Future()
            win._on_mcp_add_layer({"filepath": png_path}, fut_img)
            deadline = time.monotonic() + 3.0
            while not fut_img.done() and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.01)
            res_img = fut_img.result()
            self.assertTrue(res_img["success"], msg=res_img)
            self.assertIsInstance(state.get_layer_for_uuid(res_img["layer_uuid"]), ImageLayer)

            fut_txt: Future = Future()
            win._on_mcp_add_layer({"text": "HI"}, fut_txt)
            deadline = time.monotonic() + 3.0
            while not fut_txt.done() and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.01)
            res_txt = fut_txt.result()
            self.assertTrue(res_txt["success"], msg=res_txt)
            self.assertIsInstance(state.get_layer_for_uuid(res_txt["layer_uuid"]), TextLayer)

            # Remove text/image extras before export test on the two near-red colors.
            state.delete_layer(state.get_layer_for_uuid(res_txt["layer_uuid"]))
            state.delete_layer(state.get_layer_for_uuid(res_img["layer_uuid"]))

            # 5. Leaf symlink rejection + post-snap color_changes on _on_mcp_export_embroidery.
            out_pes = os.path.join(tmpdir, "mcp_snap.pes")
            fut_exp: Future = Future()
            win._on_mcp_export_embroidery(out_pes, "design_center", True, fut_exp)
            exp_res = fut_exp.result()
            self.assertTrue(exp_res["success"], msg=exp_res)
            self.assertEqual(exp_res["color_changes"], 0)

            sym_pes = os.path.join(tmpdir, "mcp_link.pes")
            try:
                os.symlink(out_pes, sym_pes)
            except (OSError, NotImplementedError):
                sym_pes = ""
            if sym_pes:
                fut_sym: Future = Future()
                win._on_mcp_export_embroidery(sym_pes, "design_center", False, fut_sym)
                self.assertFalse(fut_sym.result()["success"])

    def test_regressions_export_dialog_mcp_validation_and_slider_split(self) -> None:
        """Verify live PEC-snap dialog telemetry, MCP validation guards, and slider split."""
        # 1. EmbroideryExportOptionsDialog live-recomputes stops & warnings on PEC snap toggle.
        t_a = ThreadSpec("Test", "1", "RedA", (254, 0, 0), "#fe0000")
        t_b = ThreadSpec("Test", "2", "RedB", (255, 1, 1), "#ff0101")
        blocks_257 = [
            ColorBlock(
                color_hex="#fe0000" if idx % 2 == 0 else "#ff0101",
                thread=t_a if idx % 2 == 0 else t_b,
                runs=[StitchRun(stitches=[Stitch(0.0, 0.0), Stitch(2.0, 0.0)])],
            )
            for idx in range(257)
        ]
        big_plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=blocks_257)
        dlg = EmbroideryExportOptionsDialog(
            plan=big_plan,
            hoop_size_mm=(100.0, 100.0),
            default_snap_to_pec=False,
        )
        self.assertTrue(any("257 color stops" in w for w in dlg.warnings))
        dlg._snap_pec_checkbox.setChecked(True)
        QApplication.processEvents()
        self.assertEqual(dlg.warnings, [])
        self.assertEqual(dlg._color_stops_label.text(), "1 (0 changes)")

        # 2. _on_mcp_export_embroidery clears >256 warning via snap_to_pec & skips undo dirtiness.
        snap_state = State()
        snap_img = QImage(17, 16, QImage.Format.Format_ARGB32)
        snap_img.fill(QColor(0, 0, 0, 0))
        for idx in range(257):
            snap_img.setPixelColor(
                idx % 17,
                idx // 17,
                QColor(1 + (idx % 6), 1 + ((idx // 6) % 6), 1 + (idx // 36)),
            )
        snap_layer = Layer(snap_img)
        snap_layer.create_partitions(QColor(0, 0, 0, 0))
        self.assertEqual(len(snap_layer.partitions), 257)
        snap_state.add_layer(snap_layer)
        snap_state.undo_stack.setClean()

        win = self._new_window()
        win._create_document(snap_state)
        bridge = McpBridge()
        bridge.set_layer_properties_requested.connect(win._on_mcp_set_layer_properties)
        bridge.set_partition_route_requested.connect(win._on_mcp_set_partition_route)
        server_thread = McpServerThread(bridge, port=8798)

        with tempfile.TemporaryDirectory() as tmpdir:
            snap_pes = os.path.join(tmpdir, "mcp_257_snapped.pes")
            fut_snap: Future = Future()
            win._on_mcp_export_embroidery(snap_pes, "design_center", True, fut_snap)
            res_snap = fut_snap.result()
            self.assertTrue(res_snap["success"], msg=res_snap)
            self.assertEqual(res_snap["color_changes"], 0)
            self.assertEqual(res_snap["warnings"], [])
            self.assertTrue(snap_state.undo_stack.isClean())
            self.assertIsNone(snap_state.properties.embroidery_export_filename)

            # 3. _on_mcp_add_layer sets image_file_name when adding from filepath.
            sample_img = QImage(2, 2, QImage.Format.Format_ARGB32)
            sample_img.fill(QColor("#ff0000"))
            png_path = os.path.join(tmpdir, "persisted.png")
            sample_img.save(png_path, "PNG")
            fut_img: Future = Future()
            win._on_mcp_add_layer({"filepath": png_path}, fut_img)
            deadline = time.monotonic() + 3.0
            while not fut_img.done() and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.01)
            res_img = fut_img.result()
            self.assertTrue(res_img["success"], msg=res_img)
            added = snap_state.get_layer_for_uuid(res_img["layer_uuid"])
            self.assertEqual(added.to_dict()["image_file_name"], png_path)

        # 4. MCP validation rejects float/out-of-range rotation and malformed partition routes.
        for bad_rot in (45.5, -1, 361):
            fut_rot: Future = Future()
            win._on_mcp_set_layer_properties(snap_layer.uuid, {"rotation": bad_rot}, fut_rot)
            self.assertFalse(fut_rot.result()["success"], msg=f"Should reject rotation={bad_rot}")

        part_uuid = next(iter(snap_layer.partitions))
        for bad_route in (
            "not-a-list",
            ["not-a-dict"],
            [{"type": "rect", "x": 1.5, "y": 0}],
            [{"type": "path", "points": []}],
            [{"type": "path", "points": [{"x": float("nan"), "y": 0}]}],
        ):
            fut_route: Future = Future()
            win._on_mcp_set_partition_route(snap_layer.uuid, part_uuid, bad_route, fut_route)
            self.assertFalse(fut_route.result()["success"], msg=f"Should reject route={bad_route}")

        tool_bad_route = self._run_mcp_tool(
            server_thread,
            "pixem_set_partition_route",
            {
                "layer_uuid": snap_layer.uuid,
                "partition_uuid": part_uuid,
                "route_json": '"not-a-list"',
            },
        )
        self.assertFalse(tool_bad_route["success"])

        # 5. ColorTimelineSlider dims unplayed portion within the active mid-playhead segment.
        slider = ColorTimelineSlider()
        slider.resize(240, 24)
        slider.setMinimum(0)
        slider.setMaximum(100)
        slider.set_segments([(0, 100, QColor("#ff0000"))], 100)
        slider.setValue(50)
        slider_img = QImage(slider.size(), QImage.Format.Format_ARGB32_Premultiplied)
        slider_img.fill(Qt.GlobalColor.black)
        slider.render(slider_img)

        mid_y = slider.rect().center().y()
        played_px = slider_img.pixelColor(40, mid_y)
        unplayed_px = slider_img.pixelColor(200, mid_y)
        self.assertNotEqual(played_px, unplayed_px)
        self.assertGreater(played_px.red(), unplayed_px.red() + 40)

    def test_pm07_min_jump_spinbox_auto_label_and_pixel_mode_jump_telemetry(self) -> None:
        """Spinbox shows Auto (3.0 mm) at 0.0 and updates Trims/Jumps live in Pixel View."""
        img = QImage(6, 2, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        img.setPixelColor(0, 0, QColor("#FF0000"))
        img.setPixelColor(3, 0, QColor("#FF0000"))

        state = State()
        state.hoop_size = (5.0, 7.0)
        layer = Layer(img)
        layer.properties = LayerProperties(pixel_size=(2.0, 2.0), position=(10.0, 10.0))
        layer.embroidery_params = EmbroideryParameters(
            fill_method="cross_stitch",
            min_jump_stitch_length_mm=0.0,
        )
        layer.partitions = {
            "p1": Partition(name="p1", color="#FF0000", route=[Rect(0, 0), Rect(3, 0)])
        }
        state.add_layer(layer)

        win = self._new_window()
        doc = win._create_document(state)
        self.assertEqual(doc.view_mode, ViewMode.PIXEL)

        spin = win._min_jump_stitch_length_spinbox
        self.assertEqual(spin.value(), 0.0)
        self.assertEqual(spin.specialValueText(), "Auto (3.0 mm)")
        self.assertEqual(spin.text(), "Auto (3.0 mm)")

        # ~4.24mm gap exceeds default 3.0mm -> Band-3 trim (1 trim, 0 jumps, 18 stitches)
        self.assertIn("Trims: 1", win._stitch_telemetry_label.text())
        self.assertIn("Jumps: 0", win._stitch_telemetry_label.text())
        self.assertEqual(doc.stitch_player.total_stitches, 18)

        # Raising threshold via spinbox in Pixel View immediately updates telemetry & player
        spin.setValue(10.0)
        self.assertIn("Trims: 0", win._stitch_telemetry_label.text())
        self.assertIn("Jumps: 1", win._stitch_telemetry_label.text())
        self.assertEqual(doc.stitch_player.total_stitches, 14)

        # Pull compensation is disabled for cross_stitch and enabled for all other fill methods
        self.assertFalse(win._pull_compensation_spinbox.isEnabled())
        for method in ("auto_fill", "legacy_fill", "contour_fill", "circular_fill"):
            idx = win._fill_method_combo.findData(method)
            self.assertNotEqual(idx, -1)
            win._fill_method_combo.setCurrentIndex(idx)
            self.assertTrue(
                win._pull_compensation_spinbox.isEnabled(),
                msg=f"pull_compensation should be enabled for {method}",
            )
        cross_idx = win._fill_method_combo.findData("cross_stitch")
        win._fill_method_combo.setCurrentIndex(cross_idx)
        self.assertFalse(win._pull_compensation_spinbox.isEnabled())


if __name__ == "__main__":
    unittest.main()
