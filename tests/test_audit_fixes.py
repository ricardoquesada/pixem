# Pixem
# Copyright 2026 - Ricardo Quesada
"""Regression tests for ponytail audit fixes and untested MainWindow MCP handlers."""

from __future__ import annotations

import asyncio
import copy
import os
import sys
import tempfile
import unittest
from concurrent.futures import Future
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QBuffer, QEvent, QFile, QIODevice, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QPainter, QPdfWriter
from PySide6.QtWidgets import QApplication

import state as state_mod
from canvas import Canvas, ViewMode
from deselectable_list_widget import DeselectableListWidget
from document import Document
from embroidery import (
    ColorBlock,
    EmbroideryExportError,
    ReportOptions,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchPlanner,
    StitchRun,
    ThreadSpec,
    build_report_data,
)
from embroidery.threads import hex_to_rgb
from layer import EmbroideryParameters, Layer, LayerProperties
from main_window import MainWindow
from mcp_controller import MAX_MCP_TEXT_LENGTH, McpCommandController
from mcp_server import McpBridge
from partition import Partition
from partition_dialog import PartitionDialog
from path_finder import PathFinder
from pixel_editor_dialog import PixelEditorDialog
from report_renderer import EmbroideryReportRenderer
from res import rc_resources  # noqa: F401
from shape import Rect
from state import State
from stitch_inspector import inspect_stitch_at
from tests.test_helpers import FakePreferences, isolated_preferences
from undo_commands import DeleteLayerCommand
from welcome_widget import WelcomeWidget


def _cleanup_window(win: MainWindow) -> None:
    for i in range(win._tab_widget.count()):
        w = win._tab_widget.widget(i)
        if isinstance(w, Document):
            w.state.undo_stack.setClean()
    win.close()


class TestAuditFixes(unittest.TestCase):
    """Covers Findings #1-#16 and all previously untested MainWindow MCP handlers."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.prefs = FakePreferences()
        self._prefs_cm = isolated_preferences(self.prefs)
        self._prefs_cm.__enter__()
        self.addCleanup(self._prefs_cm.__exit__, None, None, None)

    def _new_populated_window(self) -> tuple[MainWindow, State, Layer, str]:
        win = MainWindow()
        self.addCleanup(lambda: _cleanup_window(win))
        state = State()
        img = QImage(6, 4, QImage.Format.Format_ARGB32)
        img.fill(QColor("#00000000"))
        for x in range(4):
            img.setPixelColor(x, 0, QColor("#ff0000"))
            img.setPixelColor(x, 1, QColor("#0000ff"))
        layer = Layer(img)
        layer.name = "Hero"
        layer.create_partitions(QColor("#000000"))
        state.add_layer(layer)
        win._create_document(state)
        part_uuid = next(iter(layer.partitions.keys()))
        return win, state, layer, part_uuid

    # Finding #1: MCP input & path validation guards
    def test_mcp_security_guards_and_find_auto_path_none_color(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            real_png = os.path.join(tmpdir, "small.png")
            img = QImage(4, 4, QImage.Format.Format_ARGB32)
            img.fill(QColor("#ff0000"))
            img.save(real_png)

            sym_png = os.path.join(tmpdir, "sym.png")
            try:
                os.symlink(real_png, sym_png)
            except (OSError, NotImplementedError):
                sym_png = ""

            big_png = os.path.join(tmpdir, "big.png")
            big_img = QImage(2049, 4, QImage.Format.Format_ARGB32)
            big_img.fill(QColor("#ff0000"))
            big_img.save(big_png)

            if sym_png:
                _, err_sym = McpCommandController.build_mcp_layer({"filepath": sym_png})
                self.assertIsNotNone(err_sym)
                self.assertFalse(err_sym["success"])

            _, err_missing = McpCommandController.build_mcp_layer({"filepath": tmpdir})
            self.assertIsNotNone(err_missing)
            self.assertFalse(err_missing["success"])

            _, err_big = McpCommandController.build_mcp_layer({"filepath": big_png})
            self.assertIsNotNone(err_big)
            self.assertFalse(err_big["success"])

            _, err_font = McpCommandController.build_mcp_layer(
                {"text": "OK", "font_name": "/etc/passwd"}
            )
            self.assertIsNotNone(err_font)
            self.assertFalse(err_font["success"])

            _, err_len = McpCommandController.build_mcp_layer(
                {"text": "A" * (MAX_MCP_TEXT_LENGTH + 1)}
            )
            self.assertIsNotNone(err_len)
            self.assertFalse(err_len["success"])

            base_layer = Layer(img)
            _, ps_err = McpCommandController.validate_mcp_layer_properties(
                base_layer, {"pixel_size": (0.05, 1.0)}
            )
            self.assertIsNotNone(ps_err)
            _, pos_err = McpCommandController.validate_mcp_layer_properties(
                base_layer, {"position": (6000.0, 0.0)}
            )
            self.assertIsNotNone(pos_err)

        # Partition with color=None must not crash find_auto_path
        win, _state, layer, _ = self._new_populated_window()
        none_part = Partition([Rect(0, 0)], name="NoColor", color=None)
        layer.partitions = {"none-uuid": none_part}
        fut: Future = Future()
        win._on_mcp_find_auto_path(layer.uuid, "none-uuid", 0, 0, 1, 0, False, True, fut)
        res = fut.result(timeout=2.0)
        self.assertFalse(res["success"])
        self.assertIn("color", str(res["error"]).lower())

    # Findings #2-#4: McpBridge cancellation, Partition duplicate names, from_dict validation
    def test_bridge_cancel_pending_duplicate_partition_names_and_from_dict_guards(self) -> None:
        bridge = McpBridge()
        captured: list[Future] = []
        bridge.get_project_info_requested.connect(captured.append)

        async def run_cancelled_dispatch() -> None:
            task = asyncio.create_task(
                bridge.call_main_thread(bridge.get_project_info_requested, timeout_s=5.0)
            )
            await asyncio.sleep(0.02)
            self.assertEqual(len(captured), 1)
            bridge.cancel_pending()
            with self.assertRaisesRegex(RuntimeError, "shutting down"):
                await task
            # Rejected immediately while shutting down
            with self.assertRaisesRegex(RuntimeError, "shutting down"):
                await bridge.call_main_thread(bridge.get_project_info_requested, timeout_s=5.0)
            bridge.reset()

        asyncio.run(run_cancelled_dispatch())

        # Duplicate & None partition names preserved across populate_from_dict
        img = QImage(4, 4, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        layer = Layer(img)
        p1 = Partition([Rect(0, 0)], name="Same", color="#ff0000")
        p2 = Partition([Rect(1, 0)], name="Same", color="#ff0000")
        p3 = Partition([Rect(2, 0)], name=None, color="#00ff00")
        layer.partitions = {"u1": p1, "u2": p2, "u3": p3}
        restored = Layer.from_dict(layer.to_dict())
        self.assertEqual(set(restored.partitions.keys()), {"u1", "u2", "u3"})

        with self.assertRaises((TypeError, ValueError)):
            Partition.from_dict("bad")  # type: ignore[arg-type]
        with self.assertRaises((TypeError, ValueError)):
            Layer.from_dict({"image": "not-valid-image-data"})
        with self.assertRaises((TypeError, ValueError)):
            State.from_dict({"layers": "not-a-mapping"})

    # Findings #5-#7: SVG zero-opacity skip, DeleteLayerCommand z-order, property delta, tab cleanup
    def test_svg_opacity_delete_z_index_single_field_delta_and_tab_cleanup(self) -> None:
        state = State()
        img = QImage(2, 2, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        layers = [Layer(img), Layer(img), Layer(img)]
        for idx, lyr in enumerate(layers):
            lyr.name = f"L{idx}"
            state.add_layer(lyr)

        # Delete middle layer (index 1) and undo -> restored at exact index 1
        cmd = DeleteLayerCommand(state, layers[1], None)
        cmd.redo()
        self.assertEqual([lyr.name for lyr in state.layers], ["L0", "L2"])
        cmd.undo()
        self.assertEqual([lyr.name for lyr in state.layers], ["L0", "L1", "L2"])

        # export_to_svg skips opacity <= 0.0
        layers[1].opacity = 0.0
        with tempfile.TemporaryDirectory() as tmpdir:
            svg_path = os.path.join(tmpdir, "out.svg")
            self.assertTrue(state.export_to_svg(svg_path))
            with open(svg_path, encoding="utf-8") as fh:
                svg_text = fh.read()
            self.assertIn("L0", svg_text)
            self.assertNotIn("L1", svg_text)
            self.assertEqual(sorted(os.listdir(tmpdir)), ["out.svg"])

        # Property panel single-field rename preserves out-of-range pixel_size without clobbering
        win, w_state, w_layer, _ = self._new_populated_window()
        out_of_range = LayerProperties(
            name="Initial",
            pixel_size=(0.05, 0.05),
            position=(0.0, 0.0),
        )
        w_state.set_layer_properties(w_layer, out_of_range)
        win._name_edit.setText("Renamed")
        win._name_edit.editingFinished.emit()
        self.assertEqual(w_layer.name, "Renamed")
        self.assertEqual(w_layer.pixel_size.width(), 0.05)

        # Closing tab removes stack from _last_stack_indexes
        stack = w_state.undo_stack
        w_state.selected_layer.name = "Dirty"
        win._on_undo_stack_index_changed(stack.index())
        self.assertIn(stack, win._last_stack_indexes)
        stack.setClean()
        win._on_tab_close_requested(0)
        self.assertNotIn(stack, win._last_stack_indexes)

    # Findings #8-#10: contour_fill diagonal seam, PathFinder without networkx/PIL, stitch_inspector
    def test_contour_diagonal_seam_pathfinder_no_deps_and_inspector_jump_reset(self) -> None:
        img = QImage(3, 3, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        img.setPixelColor(0, 0, QColor("#ff0000"))
        img.setPixelColor(1, 1, QColor("#ff0000"))
        layer = Layer(img)
        layer.properties = LayerProperties(pixel_size=(2.0, 2.0))
        layer.embroidery_params = EmbroideryParameters(
            fill_method="contour_fill", pull_compensation_mm=0.25, fill_underlay=False
        )
        layer.partitions = {"p1": Partition([Rect(0, 0), Rect(1, 1)], name="Diag", color="#ff0000")}
        plan = StitchPlanner().digitize_local_layer(layer)
        jumps = [s for run in plan.runs for s in run.stitches if s.command == StitchCommand.JUMP]
        self.assertEqual(jumps, [])

        # PathFinder runs with networkx and PIL blocked in sys.modules
        img2 = QImage(4, 2, QImage.Format.Format_ARGB32)
        img2.fill(Qt.GlobalColor.transparent)
        img2.setPixelColor(0, 0, QColor("#ff0000"))
        img2.setPixelColor(3, 0, QColor("#ff0000"))
        with patch.dict(sys.modules, {"networkx": None, "PIL": None}):
            pf = PathFinder(img2)
            self.assertEqual(
                pf.optimize_route(-1, [Rect(0, 0), Rect(3, 0)]),
                [Rect(0, 0), Rect(3, 0)],
            )
            self.assertEqual(
                pf.remove_redundant_points_from_start_and_end_nodes([(1, 1)]),
                [(1, 1)],
            )
            route = pf.optimize_route(0xFF0000, [Rect(0, 0), Rect(3, 0)])
            self.assertEqual({(r.x, r.y) for r in route if isinstance(r, Rect)}, {(0, 0), (3, 0)})

        # inspect_stitch_at skips phantom jump inside a run broken by JUMP
        jump_plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=ThreadSpec("#ff0000", hex_to_rgb("#ff0000"), "Red"),
                    runs=[
                        StitchRun(
                            stitches=[
                                Stitch(0.0, 0.0, StitchCommand.STITCH),
                                Stitch(10.0, 0.0, StitchCommand.JUMP),
                                Stitch(20.0, 0.0, StitchCommand.STITCH),
                            ]
                        )
                    ],
                )
            ],
        )
        # Midpoint between (0, 0) STITCH and (10, 0) JUMP is (5.0, 0.0) -> not a sewn segment!
        self.assertIsNone(inspect_stitch_at(jump_plan, 5.0, 0.0, 1.0))

    # Findings #11-#16: Canvas sizeHint, Space pan release, DeselectableList, Welcome, has_edits, cache, report
    def test_ui_editor_cache_and_report_fixes(self) -> None:
        # 1. Rotated layer expands Canvas.sizeHint outward (not shrunk!)
        st_rot = State()
        rect_img = QImage(20, 4, QImage.Format.Format_ARGB32)
        rect_img.fill(QColor("#ff0000"))
        lyr_rot = Layer(rect_img)
        lyr_rot.properties = LayerProperties(
            position=(50.0, 50.0), pixel_size=(1.0, 1.0), rotation=90
        )
        st_rot.add_layer(lyr_rot)
        c_rot = Canvas(st_rot)
        self.addCleanup(c_rot.cleanup)
        # 90deg rotated 20x4 centered at (60, 52) spans y from 42..62 => bottom is 62 vs unrotated 54
        hint_rot = c_rot.sizeHint()
        lyr_rot.properties = LayerProperties(
            position=(50.0, 50.0), pixel_size=(1.0, 1.0), rotation=0
        )
        hint_flat = c_rot.sizeHint()
        self.assertGreaterEqual(hint_rot.height(), hint_flat.height())

        # 2. Space-before-Left pan release keeps OpenHandCursor in Canvas, PartitionDialog, PixelEditorDialog
        c_rot.keyPressEvent(
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
        )
        c_rot.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(10.0, 10.0),
                QPointF(10.0, 10.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        c_rot.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                QPointF(20.0, 20.0),
                QPointF(20.0, 20.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        self.assertEqual(c_rot.cursor().shape(), Qt.CursorShape.OpenHandCursor)

        part = Partition([Rect(0, 0)], name="R", color="#ff0000")
        small_img = QImage(4, 4, QImage.Format.Format_ARGB32)
        small_img.fill(QColor("#ff0000"))
        for dlg in (PartitionDialog(small_img, part), PixelEditorDialog(small_img)):
            self.addCleanup(dlg.close)
            cam = dlg._image_widget
            cam.keyPressEvent(
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
            )
            cam.mousePressEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    QPointF(10.0, 10.0),
                    QPointF(10.0, 10.0),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            cam.mouseReleaseEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    QPointF(20.0, 20.0),
                    QPointF(20.0, 20.0),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertEqual(cam.cursor().shape(), Qt.CursorShape.OpenHandCursor)

        # 3. PixelEditorDialog.has_edits() is False when opened cleanly
        ped = PixelEditorDialog(small_img)
        self.addCleanup(ped.close)
        self.assertFalse(ped.has_edits())

        # 4. DeselectableListWidget stops timer when clicking a different item
        lw = DeselectableListWidget()
        lw.addItems(["One", "Two"])
        lw.resize(150, 100)
        lw.show()
        QApplication.processEvents()
        lw.setCurrentRow(0)
        rect0 = lw.visualItemRect(lw.item(0)).center()
        rect1 = lw.visualItemRect(lw.item(1)).center()
        lw.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(rect0),
                QPointF(rect0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        self.assertTrue(lw._deselection_timer.isActive())
        lw.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(rect1),
                QPointF(rect1),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        self.assertFalse(lw._deselection_timer.isActive())
        lw.close()

        # 5. WelcomeWidget emits recent_file_selected once even when clicked + double-clicked
        welcome = WelcomeWidget()
        emitted_paths: list[str] = []
        welcome.recent_file_selected.connect(emitted_paths.append)
        welcome.set_recent_files(["/tmp/a.pixemproj"])
        item = welcome._recent_list.item(0)
        welcome._recent_list.itemClicked.emit(item)
        welcome._recent_list.itemDoubleClicked.emit(item)
        self.assertEqual(emitted_paths, ["/tmp/a.pixemproj"])

        # 6. StitchPlanCache preserves Tier-2 cache across layer rename and non-zero opacity change
        st_cache = State()
        lyr_c = Layer(small_img)
        lyr_c.create_partitions(QColor("#000000"))
        st_cache.add_layer(lyr_c)
        c_tile = Canvas(st_cache)
        self.addCleanup(c_tile.cleanup)
        c_tile.render_stitch_preview_qimage(ViewMode.REALISTIC_STITCH, show_hoop=False)
        initial_keys = set(c_tile.stitch_cache._tier2_cache.keys())
        self.assertTrue(initial_keys)
        props_c = copy.deepcopy(lyr_c.properties)
        props_c.name = "NewName"
        props_c.opacity = 0.6
        st_cache.set_layer_properties(lyr_c, props_c)
        c_tile.stitch_cache.request_plan(st_cache, allow_async=True)
        self.assertEqual(set(c_tile.stitch_cache._tier2_cache.keys()), initial_keys)

        # 7. EmbroideryReportRenderer.render raises on painter.end() returning False
        opts = ReportOptions(project_title="Test")
        report_data = build_report_data(
            c_tile.stitch_cache.ensure_up_to_date(st_cache),
            opts,
        )
        renderer = EmbroideryReportRenderer(data=report_data, options=opts)
        buf = QBuffer()
        self.assertTrue(buf.open(QIODevice.OpenModeFlag.WriteOnly))
        pdf: QPdfWriter | None = None
        try:
            pdf = QPdfWriter(buf)
            with (
                patch.object(QPainter, "end", autospec=True, return_value=False),
                self.assertRaisesRegex(EmbroideryExportError, "finalize"),
            ):
                renderer.render(pdf)
        finally:
            pdf = None
            buf.close()

    # All 14 previously untested MainWindow MCP handlers
    def test_all_remaining_main_window_mcp_handlers(self) -> None:
        win, state, layer, part_uuid = self._new_populated_window()

        def call(fn, *args):
            fut: Future = Future()
            fn(*args, fut)
            return fut.result(timeout=5.0)

        info = call(win._on_mcp_get_project_info)
        self.assertTrue(info["success"])
        self.assertEqual(len(info["layers"]), 1)

        details = call(win._on_mcp_get_layer_details, layer.uuid)
        self.assertTrue(details["success"])
        self.assertEqual(details["name"], "Hero")

        img_res = call(win._on_mcp_get_layer_image, layer.uuid)
        self.assertTrue(img_res["success"])
        self.assertEqual((img_res["width"], img_res["height"]), (6, 4))

        route_res = call(win._on_mcp_get_partition_route, layer.uuid, part_uuid)
        self.assertTrue(route_res["success"])
        self.assertGreater(len(route_res["shapes"]), 0)

        # Auto path between red pixels (0, 0) and (3, 0)
        red_uuid = next(k for k, p in layer.partitions.items() if p.color == "#ff0000")
        path_res = call(win._on_mcp_find_auto_path, layer.uuid, red_uuid, 0, 0, 3, 0, True, True)
        self.assertTrue(path_res["success"])
        self.assertGreaterEqual(len(path_res["points"]), 2)

        opt_res = call(win._on_mcp_optimize_partition_route, layer.uuid, red_uuid, True, False)
        self.assertTrue(opt_res["success"])

        fit_res = call(win._on_mcp_fit_layer_to_hoop, layer.uuid)
        self.assertTrue(fit_res["success"])

        dup_res = call(win._on_mcp_duplicate_layer, layer.uuid)
        self.assertTrue(dup_res["success"])
        dup_uuid = dup_res["layer_uuid"]
        self.assertEqual(len(state.layers), 2)

        del_res = call(win._on_mcp_delete_layer, dup_uuid)
        self.assertTrue(del_res["success"])
        self.assertEqual(len(state.layers), 1)

        # Reorder & delete partition
        part_uuids = list(layer.partitions.keys())
        reord_res = call(
            win._on_mcp_update_layer_partitions, layer.uuid, list(reversed(part_uuids))
        )
        self.assertTrue(reord_res["success"])
        self.assertEqual(list(layer.partitions.keys()), list(reversed(part_uuids)))

        del_p_res = call(win._on_mcp_delete_partition, layer.uuid, red_uuid)
        self.assertTrue(del_p_res["success"])
        self.assertNotIn(red_uuid, layer.partitions)

        # Undo restores deleted partition, Redo removes it again
        self.assertTrue(call(win._on_mcp_undo)["success"])
        self.assertIn(red_uuid, layer.partitions)
        self.assertTrue(call(win._on_mcp_redo)["success"])
        self.assertNotIn(red_uuid, layer.partitions)

        # Render stitch preview
        preview_res = call(win._on_mcp_render_stitch_preview, "pixel", None, False)
        self.assertTrue(preview_res["success"])
        self.assertTrue(preview_res["image_base64"])

    def test_export_to_png_closes_qfile_before_atomic_replace(self) -> None:
        state = State()
        img = QImage(4, 4, QImage.Format.Format_ARGB32)
        img.fill(QColor("#336699"))

        opened_qfiles: list[QFile] = []
        replace_open_states: list[bool] = []
        orig_qfile = state_mod.QFile
        orig_replace = os.replace

        def _spy_qfile(*args, **kwargs):
            qf = orig_qfile(*args, **kwargs)
            opened_qfiles.append(qf)
            return qf

        def _spy_replace(src, dst):
            replace_open_states.extend(qf.isOpen() for qf in opened_qfiles)
            return orig_replace(src, dst)

        with tempfile.TemporaryDirectory() as tmpdir:
            png_path = os.path.join(tmpdir, "out.png")
            with (
                patch.object(state_mod, "QFile", new=_spy_qfile),
                patch.object(os, "replace", new=_spy_replace),
            ):
                self.assertTrue(state.export_to_png(png_path, img))

            self.assertEqual(len(opened_qfiles), 1)
            self.assertEqual(replace_open_states, [False])
            self.assertEqual(sorted(os.listdir(tmpdir)), ["out.png"])
            loaded = QImage(png_path)
            self.assertFalse(loaded.isNull())
            self.assertEqual((loaded.width(), loaded.height()), (4, 4))


if __name__ == "__main__":
    unittest.main()
