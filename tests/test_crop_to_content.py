# Pixem
# Copyright 2026 - Ricardo Quesada
"""Tests for GIMP-style Crop to Content across import, Layer menu, and MCP."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from concurrent.futures import Future
from contextlib import ExitStack
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QMimeData, QPointF, QRect, Qt, QUrl
from PySide6.QtGui import QColor, QDropEvent, QImage
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog
from test_helpers import FakePreferences, isolated_preferences

import project_io_controller
from image_import_dialog import ImageImportOptionsDialog
from layer import ImageLayer, TextLayer
from main_window import MainWindow
from mcp_controller import McpCommandController
from partition import Partition
from res import rc_resources  # noqa: F401
from shape import Path, Point, Rect
from state import State


def _cleanup_window(win: MainWindow) -> None:
    tabs = win._tab_widget
    for idx in range(tabs.count()):
        doc = tabs.widget(idx)
        if hasattr(doc, "state") and doc.state is not None:
            doc.state.undo_stack.setClean()
    win._io_controller.cancel_active_workers()
    win.close()
    QApplication.processEvents()


def _wait_for_workers(win: MainWindow, timeout_s: float = 4.0) -> None:
    deadline = time.monotonic() + timeout_s
    while len(win._active_workers) > 0 and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)


def _make_padded_image() -> QImage:
    """Returns a 6x6 image with 1px/2px transparent borders and a 3x3 content block."""
    img = QImage(6, 6, QImage.Format.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    for y in range(1, 4):
        for x in range(2, 5):
            img.setPixelColor(x, y, QColor("#cc2244"))
    return img


def _make_solid_border_image() -> QImage:
    """Returns a 6x6 opaque white-bordered image with a 2x2 blue center."""
    img = QImage(6, 6, QImage.Format.Format_ARGB32)
    img.fill(QColor("#ffffff"))
    for y in range(2, 4):
        for x in range(2, 4):
            img.setPixelColor(x, y, QColor("#0055ff"))
    return img


class TestImageImportOptionsDialog(unittest.TestCase):
    """Unit tests for ImageImportOptionsDialog preview and result selection."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_dialog_toggles_preview_dimensions_and_result_image(self) -> None:
        padded = _make_padded_image()
        dlg = ImageImportOptionsDialog(
            padded,
            filename="/tmp/sprite_sheet.png",
            default_crop_to_content=False,
        )
        try:
            self.assertTrue(dlg.has_croppable_border)
            self.assertEqual(dlg.crop_rect, QRect(2, 1, 3, 3))
            self.assertFalse(dlg.crop_to_content)
            self.assertEqual(dlg.result_image().size(), padded.size())
            self.assertIn("can trim to 3 \u00d7 3 px", dlg._import_size_label.text())
            self.assertFalse(dlg._status_note_label.isVisible())

            dlg._crop_checkbox.setChecked(True)
            QApplication.processEvents()
            self.assertTrue(dlg.crop_to_content)
            self.assertEqual(dlg.result_image().width(), 3)
            self.assertEqual(dlg.result_image().height(), 3)
            self.assertIn("trimmed 3 \u00d7 3 px", dlg._import_size_label.text())
        finally:
            dlg.close()

    def test_dialog_on_tightly_cropped_image_keeps_preference_checkbox_enabled(self) -> None:
        tight = QImage(3, 3, QImage.Format.Format_ARGB32)
        tight.fill(QColor("#112233"))
        tight.setPixelColor(0, 0, QColor("#ff0000"))
        tight.setPixelColor(2, 0, QColor("#00ff00"))
        tight.setPixelColor(0, 2, QColor("#0000ff"))
        tight.setPixelColor(2, 2, QColor("#ffff00"))

        dlg = ImageImportOptionsDialog(tight, default_crop_to_content=True)
        try:
            self.assertFalse(dlg.has_croppable_border)
            self.assertTrue(dlg._crop_checkbox.isEnabled())
            self.assertTrue(dlg.crop_to_content)
            self.assertEqual(dlg.result_image().size(), tight.size())
            self.assertEqual(dlg._import_size_label.text(), "3 \u00d7 3 px")
            self.assertFalse(dlg._status_note_label.isHidden())
        finally:
            dlg.close()


class TestCropToContentWorkflows(unittest.TestCase):
    """Integration tests for import dialogs, Layer > Crop to Content, undo/redo, and MCP."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._stack = ExitStack()
        self.addCleanup(self._stack.close)
        self.prefs = FakePreferences()
        self._stack.enter_context(isolated_preferences(self.prefs))

    def test_file_open_dialog_crops_persists_preference_and_skips_project_files(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)

        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, "padded_icon.png")
            _make_padded_image().save(img_path, "PNG")

            proj_path = os.path.join(tmpdir, "saved.pixemproj")
            State().save_to_filename(proj_path)

            created_dialogs: list[ImageImportOptionsDialog] = []

            def make_dialog(*args, **kwargs) -> ImageImportOptionsDialog:
                dlg = ImageImportOptionsDialog(*args, **kwargs)
                created_dialogs.append(dlg)
                return dlg

            def accept_with_crop() -> int:
                created_dialogs[-1]._crop_checkbox.setChecked(True)
                return int(QDialog.DialogCode.Accepted)

            with (
                patch.object(
                    QFileDialog,
                    "getOpenFileName",
                    autospec=True,
                    return_value=(img_path, "All Supported Files (*)"),
                ),
                patch.object(
                    project_io_controller,
                    "ImageImportOptionsDialog",
                    side_effect=make_dialog,
                ),
                patch.object(
                    ImageImportOptionsDialog,
                    "exec",
                    autospec=True,
                    side_effect=accept_with_crop,
                ),
            ):
                win._on_file_open()

            _wait_for_workers(win)
            self.assertTrue(self.prefs.get_crop_to_content_on_import())
            self.assertIsNotNone(win.state)
            assert win.state is not None
            self.assertEqual(len(win.state.layers), 1)
            layer = win.state.layers[0]
            self.assertEqual(layer.image.width(), 3)
            self.assertEqual(layer.image.height(), 3)
            self.assertEqual(layer.image_file_name, img_path)

            # Opening a .pixemproj file must NOT invoke ImageImportOptionsDialog.
            with (
                patch.object(
                    QFileDialog,
                    "getOpenFileName",
                    autospec=True,
                    return_value=(proj_path, "Pixem project (*.pixemproj)"),
                ),
                patch.object(ImageImportOptionsDialog, "exec", autospec=True) as mock_dlg,
            ):
                win._on_file_open()
            mock_dlg.assert_not_called()

    def test_cancel_import_creates_no_tab_and_adds_no_layer(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)

        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, "padded_cancel.png")
            _make_padded_image().save(img_path, "PNG")

            with (
                patch.object(
                    QFileDialog,
                    "getOpenFileName",
                    autospec=True,
                    return_value=(img_path, "All Supported Files (*)"),
                ),
                patch.object(
                    ImageImportOptionsDialog,
                    "exec",
                    autospec=True,
                    return_value=QDialog.DialogCode.Rejected,
                ),
            ):
                win._on_file_open()
            self.assertEqual(win._tab_widget.count(), 0)

            state = State()
            win._create_document(state, None)
            with (
                patch.object(
                    QFileDialog,
                    "getOpenFileName",
                    autospec=True,
                    return_value=(img_path, "Images (*.png)"),
                ),
                patch.object(
                    ImageImportOptionsDialog,
                    "exec",
                    autospec=True,
                    return_value=QDialog.DialogCode.Rejected,
                ),
            ):
                win._on_layer_add_image()
            self.assertEqual(len(state.layers), 0)

    def test_add_image_layer_and_drag_drop_respect_crop_preference_and_dialog(self) -> None:
        self.prefs.set_crop_to_content_on_import(True)
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)

        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, "solid_border.png")
            _make_solid_border_image().save(img_path, "PNG")

            # Drop onto empty window creates document with cropped image using remembered True.
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(img_path)])
            drop_empty = QDropEvent(
                QPointF(100.0, 100.0),
                Qt.DropAction.CopyAction,
                mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            with patch.object(
                ImageImportOptionsDialog,
                "exec",
                autospec=True,
                return_value=QDialog.DialogCode.Accepted,
            ):
                win.dropEvent(drop_empty)
            _wait_for_workers(win)

            self.assertEqual(win._tab_widget.count(), 1)
            assert win.state is not None
            self.assertEqual(win.state.layers[0].image.width(), 2)
            self.assertEqual(win.state.layers[0].image.height(), 2)

            # Layer > Add Image Layer with user unchecking Crop to Content keeps original 6x6
            # and updates preference back to False.
            created_dialogs: list[ImageImportOptionsDialog] = []

            def make_dialog(*args, **kwargs) -> ImageImportOptionsDialog:
                dlg = ImageImportOptionsDialog(*args, **kwargs)
                created_dialogs.append(dlg)
                return dlg

            def accept_without_crop() -> int:
                self.assertTrue(created_dialogs[-1].crop_to_content)
                created_dialogs[-1]._crop_checkbox.setChecked(False)
                return int(QDialog.DialogCode.Accepted)

            with (
                patch.object(
                    QFileDialog,
                    "getOpenFileName",
                    autospec=True,
                    return_value=(img_path, "Images (*.png)"),
                ),
                patch.object(
                    project_io_controller,
                    "ImageImportOptionsDialog",
                    side_effect=make_dialog,
                ),
                patch.object(
                    ImageImportOptionsDialog,
                    "exec",
                    autospec=True,
                    side_effect=accept_without_crop,
                ),
            ):
                win._on_layer_add_image()
            _wait_for_workers(win)

            self.assertFalse(self.prefs.get_crop_to_content_on_import())
            self.assertEqual(len(win.state.layers), 2)
            self.assertEqual(win.state.layers[1].image.width(), 6)
            self.assertEqual(win.state.layers[1].image.height(), 6)

    def test_layer_crop_to_content_transparent_preserves_routing_rotation_and_undoes(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        state = State()
        win._create_document(state, None)

        padded = _make_padded_image()  # 6x6, content at (2, 1)..(4, 3), size 3x3
        layer = ImageLayer(padded)
        layer.properties.position = (10.0, 20.0)
        layer.properties.pixel_size = (2.0, 4.0)
        layer.properties.rotation = 90
        part = Partition(
            [
                Rect(2, 1),
                Path([Point(2, 1), Point(3, 2)]),
                Rect(4, 3),
            ],
            "#cc2244_0",
            "#cc2244",
        )
        layer.partitions = {"p1": part}
        layer.has_custom_routing = True
        state.add_layer(layer)
        state.selected_layer_uuid = layer.uuid
        state.undo_stack.clear()

        expected_pos = layer.calculate_cropped_position(QRect(2, 1, 3, 3))
        self.assertTrue(win._crop_to_content_action.isEnabled())

        win._crop_to_content_action.trigger()

        self.assertEqual(layer.image.width(), 3)
        self.assertEqual(layer.image.height(), 3)
        self.assertTrue(layer.has_custom_routing)
        self.assertAlmostEqual(layer.properties.position[0], expected_pos[0], places=6)
        self.assertAlmostEqual(layer.properties.position[1], expected_pos[1], places=6)
        shifted_route = layer.partitions["p1"].route
        self.assertEqual(shifted_route[0], Rect(0, 0))
        self.assertEqual(shifted_route[1], Path([Point(0, 0), Point(1, 1)]))
        self.assertEqual(shifted_route[2], Rect(2, 2))

        # Atomic undo restores image, route coordinates, custom routing flag, and position.
        state.undo_stack.undo()
        self.assertEqual(layer.image.width(), 6)
        self.assertEqual(layer.image.height(), 6)
        self.assertTrue(layer.has_custom_routing)
        self.assertEqual(layer.properties.position, (10.0, 20.0))
        self.assertEqual(layer.partitions["p1"].route[0], Rect(2, 1))

        # Redo re-applies the crop cleanly.
        state.undo_stack.redo()
        self.assertEqual(layer.image.width(), 3)
        self.assertEqual(layer.image.height(), 3)
        self.assertAlmostEqual(layer.properties.position[0], expected_pos[0], places=6)
        self.assertAlmostEqual(layer.properties.position[1], expected_pos[1], places=6)

        # Triggering again when already cropped is a clean no-op with no undo entry.
        count_before = state.undo_stack.count()
        win._crop_to_content_action.trigger()
        self.assertEqual(state.undo_stack.count(), count_before)
        self.assertIn("already cropped", win.statusBar().currentMessage().lower())

    def test_layer_crop_to_content_solid_border_reparses_and_action_enablement(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        state = State()
        win._create_document(state, None)

        # Disabled when no layer is selected.
        self.assertFalse(win._crop_to_content_action.isEnabled())

        # Disabled when a TextLayer is selected.
        text_layer = TextLayer("HI", ":/fonts/petscii-charset.bin", "#ffffff")
        state.add_layer(text_layer)
        state.selected_layer_uuid = text_layer.uuid
        self.assertFalse(win._crop_to_content_action.isEnabled())

        # Enabled for ImageLayer with solid border; removes border partition and re-parses.
        solid = _make_solid_border_image()  # 6x6 with white border and 2x2 blue center
        img_layer = ImageLayer(solid)
        img_layer.properties.position = (0.0, 0.0)
        img_layer.properties.pixel_size = (2.5, 2.5)
        img_layer.create_partitions(QColor(state.canvas_background_color))
        self.assertEqual(len(img_layer.partitions), 2)
        state.add_layer(img_layer)
        state.selected_layer_uuid = img_layer.uuid
        state.undo_stack.clear()

        self.assertTrue(win._crop_to_content_action.isEnabled())
        menu, _ = win._build_layer_context_menu(img_layer)
        self.assertIn("Crop to Content", [a.text() for a in menu.actions() if not a.isSeparator()])

        win._crop_to_content_action.trigger()
        _wait_for_workers(win)

        self.assertEqual(img_layer.image.width(), 2)
        self.assertEqual(img_layer.image.height(), 2)
        self.assertEqual(len(img_layer.partitions), 1)
        self.assertEqual(img_layer.properties.position, (5.0, 5.0))

        state.undo_stack.undo()
        self.assertEqual(img_layer.image.width(), 6)
        self.assertEqual(img_layer.image.height(), 6)
        self.assertEqual(len(img_layer.partitions), 2)
        self.assertEqual(img_layer.properties.position, (0.0, 0.0))

    def test_mcp_add_layer_crop_to_content(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        state = State()
        win._create_document(state, None)
        ctrl = McpCommandController(win)

        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, "mcp_padded.png")
            _make_padded_image().save(img_path, "PNG")

            bad_layer, bad_err = McpCommandController.build_mcp_layer(
                {"filepath": img_path, "crop_to_content": "yes"}
            )
            self.assertIsNone(bad_layer)
            self.assertEqual(
                bad_err, {"success": False, "error": "crop_to_content must be a boolean"}
            )

            fut: Future = Future()
            ctrl.on_add_layer({"filepath": img_path, "crop_to_content": True}, fut)
            _wait_for_workers(win)
            result = fut.result(timeout=2.0)

            self.assertTrue(result["success"])
            self.assertEqual(len(state.layers), 1)
            added = state.layers[0]
            assert isinstance(added, ImageLayer)
            self.assertEqual(added.image.width(), 3)
            self.assertEqual(added.image.height(), 3)
            self.assertEqual(added.image_file_name, img_path)


if __name__ == "__main__":
    unittest.main()
