# Pixem
# Copyright 2026 - Ricardo Quesada

import asyncio
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from contextlib import contextmanager
from unittest.mock import create_autospec, patch

# Ensure src is in path
sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QCoreApplication, QSettings
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QMessageBox

import canvas
import main_window
import partition_dialog
import preference_dialog
import preferences
import state as state_mod
from layer import Layer
from main_window import MainWindow
from mcp_server import McpBridge, McpServerThread
from partition import Partition
from shape import Path as ShapePath
from shape import Rect
from state import State


@contextmanager
def _isolated_preferences():
    """Provide ephemeral Preferences backed by a temporary INI file."""
    with tempfile.TemporaryDirectory() as tmpdir:
        ini_path = os.path.join(tmpdir, "pixem_test_prefs.ini")
        with patch.object(
            preferences,
            "QSettings",
            autospec=True,
            side_effect=lambda *args, **kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
        ):
            prefs = preferences.Preferences()
        with (
            patch.object(preferences, "get_global_preferences", return_value=prefs, autospec=True),
            patch.object(main_window, "get_global_preferences", return_value=prefs, autospec=True),
            patch.object(state_mod, "get_global_preferences", return_value=prefs, autospec=True),
            patch.object(canvas, "get_global_preferences", return_value=prefs, autospec=True),
            patch.object(
                partition_dialog, "get_global_preferences", return_value=prefs, autospec=True
            ),
            patch.object(
                preference_dialog, "get_global_preferences", return_value=prefs, autospec=True
            ),
        ):
            yield prefs


class TestMcpServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Create QApplication instance if it doesn't exist (needed for MainWindow)
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.bridge = McpBridge()
        # Use a test port
        self.port = 8125
        self.server_thread = McpServerThread(self.bridge, port=self.port)

    def tearDown(self):
        pass

    def _run_tool_with_loop(self, tool_name, arguments=None):
        """Runs a tool call in a background thread and pumps Qt events on main."""
        if arguments is None:
            arguments = {}
        result_future = Future()

        def run_async():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                res = loop.run_until_complete(
                    self.server_thread.mcp.call_tool(tool_name, arguments=arguments)
                )
                result_future.set_result(res)
            except Exception as e:  # noqa: BLE001 - forward loop thread failures to Future
                result_future.set_exception(e)
            finally:
                loop.close()

        t = threading.Thread(target=run_async)
        t.start()

        start_time = time.time()
        while not result_future.done():
            QCoreApplication.processEvents()
            time.sleep(0.01)
            if time.time() - start_time > 2.0:
                self.fail(f"Timeout waiting for tool '{tool_name}' result")

        t.join()
        return result_future.result()

    def test_get_project_info_tool(self):
        mock_data = {
            "success": True,
            "project_filename": "test_project.pixem",
            "layers": [{"uuid": "123", "name": "Layer 1", "type": "image", "visible": True}],
        }
        self.bridge.get_project_info_requested.connect(lambda fut: fut.set_result(mock_data))

        res = self._run_tool_with_loop("pixem_get_project_info")
        self.assertGreater(len(res[0]), 0)
        self.assertIn("test_project.pixem", res[0][0].text)

    def test_get_layer_details_tool(self):
        received_uuid = None

        def handle_details(layer_uuid, future):
            nonlocal received_uuid
            received_uuid = layer_uuid
            future.set_result(
                {
                    "success": True,
                    "uuid": layer_uuid,
                    "partitions": [{"uuid": "p1", "name": "P1", "color": "#ff0000"}],
                }
            )

        self.bridge.get_layer_details_requested.connect(handle_details)

        res = self._run_tool_with_loop("pixem_get_layer_details", {"layer_uuid": "layer-123"})
        self.assertEqual(received_uuid, "layer-123")
        self.assertGreater(len(res[0]), 0)
        self.assertIn("layer-123", res[0][0].text)
        self.assertIn("#ff0000", res[0][0].text)

    def test_get_layer_image_tool(self):
        received_layer_uuid = None

        def handle_get_image(layer_uuid, future):
            nonlocal received_layer_uuid
            received_layer_uuid = layer_uuid
            future.set_result(
                {
                    "success": True,
                    "image_base64": "fake_base64_data",
                    "width": 10,
                    "height": 20,
                }
            )

        self.bridge.get_layer_image_requested.connect(handle_get_image)

        res = self._run_tool_with_loop("pixem_get_layer_image", {"layer_uuid": "layer-1"})
        self.assertEqual(received_layer_uuid, "layer-1")
        self.assertGreater(len(res[0]), 0)
        self.assertIn("image_base64", res[0][0].text)
        self.assertIn("fake_base64_data", res[0][0].text)

    def test_get_partition_route_tool(self):
        received_layer_uuid = None
        received_partition_uuid = None

        def handle_get_route(layer_uuid, partition_uuid, future):
            nonlocal received_layer_uuid, received_partition_uuid
            received_layer_uuid = layer_uuid
            received_partition_uuid = partition_uuid
            future.set_result(
                {
                    "success": True,
                    "shapes": [{"type": "rect", "x": 5, "y": 6}],
                }
            )

        self.bridge.get_partition_route_requested.connect(handle_get_route)

        res = self._run_tool_with_loop(
            "pixem_get_partition_route", {"layer_uuid": "layer-1", "partition_uuid": "part-2"}
        )
        self.assertEqual(received_layer_uuid, "layer-1")
        self.assertEqual(received_partition_uuid, "part-2")
        self.assertGreater(len(res[0]), 0)
        self.assertIn("shapes", res[0][0].text)
        self.assertIn("rect", res[0][0].text)

    def test_add_layer_tool(self):
        received_args = None

        def handle_add(args, future):
            nonlocal received_args
            received_args = args
            future.set_result({"success": True, "layer_uuid": "new-layer-uuid"})

        self.bridge.add_layer_requested.connect(handle_add)

        res = self._run_tool_with_loop(
            "pixem_add_layer",
            {
                "filepath": "image.png",
                "text": "hello",
                "font_name": "Arial",
                "color_name": "#ff0000",
            },
        )
        self.assertEqual(received_args["filepath"], "image.png")
        self.assertEqual(received_args["text"], "hello")
        self.assertGreater(len(res[0]), 0)
        self.assertIn("new-layer-uuid", res[0][0].text)

    def test_delete_layer_tool(self):
        received_uuid = None

        def handle_delete(layer_uuid, future):
            nonlocal received_uuid
            received_uuid = layer_uuid
            future.set_result({"success": True})

        self.bridge.delete_layer_requested.connect(handle_delete)

        res = self._run_tool_with_loop("pixem_delete_layer", {"layer_uuid": "layer-to-delete"})
        self.assertEqual(received_uuid, "layer-to-delete")
        self.assertIn("true", res[0][0].text)

    def test_duplicate_layer_tool(self):
        received_uuid = None

        def handle_duplicate(layer_uuid, future):
            nonlocal received_uuid
            received_uuid = layer_uuid
            future.set_result({"success": True, "layer_uuid": "duplicate-uuid"})

        self.bridge.duplicate_layer_requested.connect(handle_duplicate)

        res = self._run_tool_with_loop("pixem_duplicate_layer", {"layer_uuid": "layer-to-dup"})
        self.assertEqual(received_uuid, "layer-to-dup")
        self.assertIn("duplicate-uuid", res[0][0].text)

    def test_fit_layer_to_hoop_tool(self):
        received_uuid = None

        def handle_fit(layer_uuid, future):
            nonlocal received_uuid
            received_uuid = layer_uuid
            future.set_result({"success": True})

        self.bridge.fit_layer_to_hoop_requested.connect(handle_fit)

        res = self._run_tool_with_loop("pixem_fit_layer_to_hoop", {"layer_uuid": "layer-to-fit"})
        self.assertEqual(received_uuid, "layer-to-fit")
        self.assertIn("true", res[0][0].text)

    def test_set_layer_properties_tool(self):
        received_uuid = None
        received_props = None

        def handle_set_props(layer_uuid, props, future):
            nonlocal received_uuid, received_props
            received_uuid = layer_uuid
            received_props = props
            future.set_result({"success": True})

        self.bridge.set_layer_properties_requested.connect(handle_set_props)

        res = self._run_tool_with_loop(
            "pixem_set_layer_properties",
            arguments={
                "layer_uuid": "layer-111",
                "position_x": 10.5,
                "position_y": 20.0,
                "rotation": 90,
                "visible": False,
            },
        )
        self.assertEqual(received_uuid, "layer-111")
        self.assertEqual(received_props["position"], (10.5, 20.0))
        self.assertEqual(received_props["rotation"], 90)
        self.assertEqual(received_props["visible"], False)
        self.assertGreater(len(res[0]), 0)
        self.assertIn("success", res[0][0].text)

    def test_set_partition_route_tool(self):
        received_layer_uuid = None
        received_partition_uuid = None
        received_route = None

        def handle_set_route(layer_uuid, partition_uuid, route, future):
            nonlocal received_layer_uuid, received_partition_uuid, received_route
            received_layer_uuid = layer_uuid
            received_partition_uuid = partition_uuid
            received_route = route
            future.set_result({"success": True})

        self.bridge.set_partition_route_requested.connect(handle_set_route)

        res = self._run_tool_with_loop(
            "pixem_set_partition_route",
            {
                "layer_uuid": "layer-1",
                "partition_uuid": "part-2",
                "route_json": '[{"type": "rect", "x": 1, "y": 2}]',
            },
        )
        self.assertEqual(received_layer_uuid, "layer-1")
        self.assertEqual(received_partition_uuid, "part-2")
        self.assertEqual(len(received_route), 1)
        self.assertEqual(received_route[0]["type"], "rect")
        self.assertEqual(received_route[0]["x"], 1)
        self.assertEqual(received_route[0]["y"], 2)
        self.assertIn("true", res[0][0].text)

    def test_delete_partition_tool(self):
        received_layer_uuid = None
        received_partition_uuid = None

        def handle_delete_part(layer_uuid, partition_uuid, future):
            nonlocal received_layer_uuid, received_partition_uuid
            received_layer_uuid = layer_uuid
            received_partition_uuid = partition_uuid
            future.set_result({"success": True})

        self.bridge.delete_partition_requested.connect(handle_delete_part)

        res = self._run_tool_with_loop(
            "pixem_delete_partition", {"layer_uuid": "layer-1", "partition_uuid": "part-2"}
        )
        self.assertEqual(received_layer_uuid, "layer-1")
        self.assertEqual(received_partition_uuid, "part-2")
        self.assertIn("true", res[0][0].text)

    def test_update_layer_partitions_tool(self):
        received_layer_uuid = None
        received_partition_uuids = None

        def handle_update_parts(layer_uuid, partition_uuids, future):
            nonlocal received_layer_uuid, received_partition_uuids
            received_layer_uuid = layer_uuid
            received_partition_uuids = partition_uuids
            future.set_result({"success": True})

        self.bridge.update_layer_partitions_requested.connect(handle_update_parts)

        res = self._run_tool_with_loop(
            "pixem_update_layer_partitions",
            {"layer_uuid": "layer-1", "partition_uuids": ["part-2", "part-3"]},
        )
        self.assertEqual(received_layer_uuid, "layer-1")
        self.assertEqual(received_partition_uuids, ["part-2", "part-3"])
        self.assertIn("true", res[0][0].text)

    def test_undo_redo_tools(self):
        undo_called = False
        redo_called = False

        def handle_undo(future):
            nonlocal undo_called
            undo_called = True
            future.set_result({"success": True})

        def handle_redo(future):
            nonlocal redo_called
            redo_called = True
            future.set_result({"success": True})

        self.bridge.undo_requested.connect(handle_undo)
        self.bridge.redo_requested.connect(handle_redo)

        res_undo = self._run_tool_with_loop("pixem_undo")
        res_redo = self._run_tool_with_loop("pixem_redo")

        self.assertTrue(undo_called)
        self.assertTrue(redo_called)
        self.assertIn("true", res_undo[0][0].text)
        self.assertIn("true", res_redo[0][0].text)

    def test_set_project_properties_tool(self):
        received_props = None

        def handle_set_project_props(props, future):
            nonlocal received_props
            received_props = props
            future.set_result({"success": True})

        self.bridge.set_project_properties_requested.connect(handle_set_project_props)

        res = self._run_tool_with_loop(
            "pixem_set_project_properties",
            {
                "hoop_size_x": 100.0,
                "hoop_size_y": 150.0,
                "hoop_visible": True,
                "hoop_color": "#ffffff",
                "canvas_background_color": "#000000",
                "zoom_factor": 2.0,
            },
        )
        self.assertEqual(received_props["hoop_size"], (100.0, 150.0))
        self.assertEqual(received_props["hoop_visible"], True)
        self.assertEqual(received_props["hoop_color"], "#ffffff")
        self.assertEqual(received_props["canvas_background_color"], "#000000")
        self.assertEqual(received_props["zoom_factor"], 2.0)
        self.assertIn("true", res[0][0].text)

    def test_find_auto_path_tool(self):
        received_args = {}

        def handle_find_path(layer_uuid, partition_uuid, sx, sy, ex, ey, w, s, future):
            received_args["layer_uuid"] = layer_uuid
            received_args["partition_uuid"] = partition_uuid
            received_args["start"] = (sx, sy)
            received_args["end"] = (ex, ey)
            received_args["weights"] = w
            received_args["simplify"] = s
            future.set_result(
                {
                    "success": True,
                    "points": [{"x": sx, "y": sy}, {"x": ex, "y": ey}],
                }
            )

        self.bridge.find_auto_path_requested.connect(handle_find_path)

        res = self._run_tool_with_loop(
            "pixem_find_auto_path",
            {
                "layer_uuid": "layer-1",
                "partition_uuid": "part-2",
                "start_x": 0,
                "start_y": 0,
                "end_x": 10,
                "end_y": 10,
                "use_weights": True,
                "simplify": False,
            },
        )
        self.assertEqual(received_args["layer_uuid"], "layer-1")
        self.assertEqual(received_args["partition_uuid"], "part-2")
        self.assertEqual(received_args["start"], (0, 0))
        self.assertEqual(received_args["end"], (10, 10))
        self.assertEqual(received_args["weights"], True)
        self.assertEqual(received_args["simplify"], False)

        self.assertGreater(len(res[0]), 0)
        self.assertIn("points", res[0][0].text)

    def test_optimize_partition_route_tool(self):
        received_calls = []

        def handle_optimize(layer_uuid, partition_uuid, use_covered, allow_foreign, future):
            received_calls.append((layer_uuid, partition_uuid, use_covered, allow_foreign))
            future.set_result(
                {
                    "success": True,
                    "changed": True,
                    "rect_count": 4,
                    "path_count": 1,
                    "shape_count": 5,
                    "covered_colors_count": 1,
                }
            )

        self.bridge.optimize_partition_route_requested.connect(handle_optimize)

        # Explicit arguments
        res_explicit = self._run_tool_with_loop(
            "pixem_optimize_partition_route",
            {
                "layer_uuid": "layer-1",
                "partition_uuid": "part-2",
                "use_covered_colors": False,
                "allow_foreign_bridges": True,
            },
        )
        # Default optional arguments
        res_defaults = self._run_tool_with_loop(
            "pixem_optimize_partition_route",
            {
                "layer_uuid": "layer-2",
                "partition_uuid": "part-3",
            },
        )

        self.assertEqual(
            received_calls,
            [
                ("layer-1", "part-2", False, True),
                ("layer-2", "part-3", True, False),
            ],
        )
        self.assertEqual(json.loads(res_explicit[0][0].text)["changed"], True)
        self.assertEqual(json.loads(res_defaults[0][0].text)["path_count"], 1)

    def test_optimize_partition_route_integration(self):
        with _isolated_preferences():
            window = MainWindow()
            try:
                state = State()
                window._create_document(state)
                window.setup_mcp_bridge(self.bridge)

                # 5x1 image: two disconnected red islands separated by later-stitched blue pixels.
                image = QImage(5, 1, QImage.Format.Format_ARGB32)
                image.fill(QColor("#0000ff"))
                image.setPixelColor(0, 0, QColor("#ff0000"))
                image.setPixelColor(4, 0, QColor("#ff0000"))

                layer = Layer(image)
                red_part = Partition([Rect(4, 0), Rect(0, 0)], name="#ff0000_0", color="#ff0000")
                blue_part = Partition(
                    [Rect(1, 0), Rect(2, 0), Rect(3, 0)], name="#0000ff_0", color="#0000ff"
                )
                empty_part = Partition([], name="empty", color=None)
                layer._partitions = {
                    "red": red_part,
                    "blue": blue_part,
                    "empty": empty_part,
                }
                state.add_layer(layer)

                initial_undo_count = state.undo_stack.count()

                # 1. Optimize red partition with covered_colors enabled -> bridges under blue.
                res = self._run_tool_with_loop(
                    "pixem_optimize_partition_route",
                    {
                        "layer_uuid": layer.uuid,
                        "partition_uuid": "red",
                        "use_covered_colors": True,
                        "allow_foreign_bridges": False,
                    },
                )
                payload = json.loads(res[0][0].text)
                self.assertTrue(payload["success"])
                self.assertTrue(payload["changed"])
                self.assertEqual(payload["rect_count"], 2)
                self.assertGreaterEqual(payload["path_count"], 1)
                self.assertEqual(payload["covered_colors_count"], 1)
                self.assertEqual(state.undo_stack.count(), initial_undo_count + 1)
                self.assertEqual(
                    {(s.x, s.y) for s in red_part.route if isinstance(s, Rect)},
                    {(0, 0), (4, 0)},
                )
                self.assertTrue(any(isinstance(s, ShapePath) for s in red_part.route))

                # 2. Re-running on an already-optimal route is a no-op and adds no undo entry.
                res_noop = self._run_tool_with_loop(
                    "pixem_optimize_partition_route",
                    {"layer_uuid": layer.uuid, "partition_uuid": "red"},
                )
                noop_payload = json.loads(res_noop[0][0].text)
                self.assertTrue(noop_payload["success"])
                self.assertFalse(noop_payload["changed"])
                self.assertEqual(state.undo_stack.count(), initial_undo_count + 1)

                # 3. Undo restores original unoptimized route.
                undo_res = json.loads(self._run_tool_with_loop("pixem_undo")[0][0].text)
                self.assertTrue(undo_res["success"])
                self.assertEqual(red_part.route, [Rect(4, 0), Rect(0, 0)])

                # 4. Disabling covered_colors & foreign bridges prevents bridging across blue.
                res_no_cov = self._run_tool_with_loop(
                    "pixem_optimize_partition_route",
                    {
                        "layer_uuid": layer.uuid,
                        "partition_uuid": "red",
                        "use_covered_colors": False,
                        "allow_foreign_bridges": False,
                    },
                )
                no_cov_payload = json.loads(res_no_cov[0][0].text)
                self.assertTrue(no_cov_payload["success"])
                self.assertEqual(no_cov_payload["covered_colors_count"], 0)
                self.assertEqual(no_cov_payload["path_count"], 0)

                # 5. Empty-rect partition succeeds as a no-op without pushing an undo command.
                undo_before_empty = state.undo_stack.count()
                res_empty = self._run_tool_with_loop(
                    "pixem_optimize_partition_route",
                    {"layer_uuid": layer.uuid, "partition_uuid": "empty"},
                )
                empty_payload = json.loads(res_empty[0][0].text)
                self.assertTrue(empty_payload["success"])
                self.assertFalse(empty_payload["changed"])
                self.assertEqual(empty_payload["rect_count"], 0)
                self.assertEqual(state.undo_stack.count(), undo_before_empty)

                # 6. Invalid partition UUID returns structured error.
                res_bad = self._run_tool_with_loop(
                    "pixem_optimize_partition_route",
                    {"layer_uuid": layer.uuid, "partition_uuid": "missing-part"},
                )
                bad_payload = json.loads(res_bad[0][0].text)
                self.assertFalse(bad_payload["success"])
                self.assertIn("not found", bad_payload["error"])
            finally:
                for i in range(window._tab_widget.count()):
                    doc = window._tab_widget.widget(i)
                    if hasattr(doc, "state") and hasattr(doc.state, "undo_stack"):
                        doc.state.undo_stack.setClean()
                window.close()
                QApplication.processEvents()

    def test_find_auto_path_integration(self):
        with _isolated_preferences():
            # 1. Create MainWindow and State
            window = MainWindow()
            try:
                state = State()
                window._create_document(state)

                # 2. Create a simple 3x3 image (red)
                image = QImage(3, 3, QImage.Format_ARGB32)
                image.fill(QColor("red"))
                layer = Layer(image)
                layer.create_partitions(QColor(state.canvas_background_color))
                state.add_layer(layer)

                # Get the partition created for red
                self.assertEqual(len(layer.partitions), 1)
                partition_uuid = next(iter(layer.partitions.keys()))

                # 3. Set up the bridge and link to window
                window.setup_mcp_bridge(self.bridge)

                # 4. Call the tool via the bridge (which will trigger the window's slot)
                res = self._run_tool_with_loop(
                    "pixem_find_auto_path",
                    {
                        "layer_uuid": layer.uuid,
                        "partition_uuid": partition_uuid,
                        "start_x": 0,
                        "start_y": 0,
                        "end_x": 2,
                        "end_y": 2,
                        "use_weights": True,
                        "simplify": False,
                    },
                )

                # 5. Verify the result
                self.assertGreater(len(res[0]), 0)
                result_dict = json.loads(res[0][0].text)
                self.assertTrue(result_dict["success"])
                points = result_dict["points"]
                self.assertGreaterEqual(len(points), 2)

                # Verify the first point is one of the start pixel's vertices:
                # (0, 0), (1, 0), (0, 1), (1, 1).
                start_pixel_vertices = [
                    {"x": 0, "y": 0},
                    {"x": 1, "y": 0},
                    {"x": 0, "y": 1},
                    {"x": 1, "y": 1},
                ]
                self.assertIn(points[0], start_pixel_vertices)

                # Verify the last point is one of the end pixel's vertices:
                # (2, 2), (3, 2), (2, 3), (3, 3).
                end_pixel_vertices = [
                    {"x": 2, "y": 2},
                    {"x": 3, "y": 2},
                    {"x": 2, "y": 3},
                    {"x": 3, "y": 3},
                ]
                self.assertIn(points[-1], end_pixel_vertices)
            finally:
                for i in range(window._tab_widget.count()):
                    doc = window._tab_widget.widget(i)
                    if hasattr(doc, "state") and hasattr(doc.state, "undo_stack"):
                        doc.state.undo_stack.setClean()
                window.close()
                QApplication.processEvents()

    def test_mcp_server_thread_starts_and_stops_cleanly(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            free_port = sock.getsockname()[1]

        server_thread = McpServerThread(McpBridge(), port=free_port)
        self.addCleanup(server_thread.stop)
        server_thread.start()

        deadline = time.time() + 5.0
        while server_thread._uvicorn_server is None and time.time() < deadline:
            time.sleep(0.02)

        self.assertTrue(server_thread.isRunning())
        self.assertTrue(server_thread.stop(timeout_ms=3000))
        self.assertFalse(server_thread.isRunning())

    def test_main_window_close_event_stops_mcp_server_thread(self):
        with _isolated_preferences():
            window = MainWindow()
            try:
                mock_thread = create_autospec(McpServerThread, instance=True)
                mock_thread.server_error = McpServerThread(McpBridge(), port=8126).server_error
                window.set_mcp_server_thread(mock_thread)
            finally:
                window.close()
                QApplication.processEvents()

        mock_thread.stop.assert_called_once_with()
        self.assertIsNone(window._mcp_server_thread)

    def test_mcp_server_thread_emits_error_when_port_already_in_use(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen(1)
            busy_port = occupied.getsockname()[1]

            server_thread = McpServerThread(McpBridge(), port=busy_port)
            self.addCleanup(server_thread.stop)
            errors: list[str] = []
            server_thread.server_error.connect(errors.append)

            server_thread.start()
            deadline = time.time() + 5.0
            while server_thread.isRunning() and time.time() < deadline:
                QCoreApplication.processEvents()
                time.sleep(0.02)
            QCoreApplication.processEvents()

            self.assertFalse(server_thread.isRunning())
            self.assertEqual(len(errors), 1)
            self.assertIn(str(busy_port), errors[0])

    def test_main_window_shows_warning_on_mcp_server_error(self):
        with (
            _isolated_preferences(),
            patch.object(QMessageBox, "warning", autospec=True) as mock_warning,
        ):
            window = MainWindow()
            try:
                mock_thread = create_autospec(McpServerThread, instance=True)
                mock_thread.server_error = McpServerThread(McpBridge(), port=8126).server_error
                window.set_mcp_server_thread(mock_thread)

                window._on_mcp_server_error("port busy")
                mock_warning.assert_called_once()
                self.assertIsNone(window._mcp_server_thread)
            finally:
                window.close()
                QApplication.processEvents()


if __name__ == "__main__":
    unittest.main()
