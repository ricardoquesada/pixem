# Pixem
# Copyright 2026 - Ricardo Quesada
"""Tests for image import progress updates and cancellation."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from contextlib import ExitStack
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
from test_helpers import FakePreferences, isolated_preferences

import project_io_controller
from image_parser import ImageParser, ParseCancelledError
from main_window import MainWindow
from mcp_controller import McpCommandController
from path_finder import PathFinder
from res import rc_resources  # noqa: F401
from shape import Rect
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


class TestParserProgressAndCancellation(unittest.TestCase):
    """Tests for cooperative cancellation and progress reporting in parser and pathfinder."""

    def test_image_parser_reports_pixel_weighted_progress_and_cancels(self) -> None:
        img = QImage(6, 2, QImage.Format.Format_ARGB32)
        for x in range(6):
            img.setPixelColor(x, 0, QColor("#112233"))
            img.setPixelColor(x, 1, QColor("#445566" if x < 4 else "#778899"))

        events: list[tuple[int, int, int, int, str]] = []
        parser = ImageParser(
            img,
            progress_callback=lambda d, t, i, n, h: events.append((d, t, i, n, h)),
        )
        self.assertEqual(len(parser.partitions), 3)
        self.assertEqual(len(events), 4)
        self.assertEqual(events[0][0], 0)
        self.assertEqual(events[-1], (12, 12, 3, 3, ""))
        done_values = [item[0] for item in events]
        self.assertEqual(done_values, sorted(done_values))

        preset = threading.Event()
        preset.set()
        with self.assertRaises(ParseCancelledError):
            ImageParser(img, cancel_event=preset)

        mid_cancel = threading.Event()

        def cancel_on_second_color(
            _done: int, _total: int, color_idx: int, _total_colors: int, _hex: str
        ) -> None:
            if color_idx >= 2:
                mid_cancel.set()

        with self.assertRaises(ParseCancelledError):
            ImageParser(img, cancel_event=mid_cancel, progress_callback=cancel_on_second_color)

    def test_path_finder_optimize_route_respects_cancel_event(self) -> None:
        img = QImage(4, 4, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        pf = PathFinder(img)
        rects = [Rect(x, y) for y in range(4) for x in range(4)]

        cancel_event = threading.Event()
        cancel_event.set()
        with self.assertRaises(ParseCancelledError):
            pf.optimize_route(0xFF0000, rects, cancel_event=cancel_event)


class TestProjectImportProgressDialogAndCancellation(unittest.TestCase):
    """Integration tests for delayed QProgressDialog and cancellation cleanup."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._stack = ExitStack()
        self.addCleanup(self._stack.close)
        self.prefs = FakePreferences()
        self._stack.enter_context(isolated_preferences(self.prefs))

    def test_cancel_during_open_file_leaves_no_tab_and_disposes_dialog(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)

        started = threading.Event()
        release = threading.Event()

        def slow_parser(image: QImage, bg_color: QColor | None, **kwargs):
            cancel_event = kwargs["cancel_event"]
            progress_cb = kwargs["progress_callback"]
            progress_cb(0, 4, 1, 2, "#ff0000")
            started.set()
            while not cancel_event.is_set():
                if release.wait(timeout=0.01):
                    break
            if cancel_event.is_set():
                raise ParseCancelledError("cancelled in test")
            return ImageParser(image, bg_color)

        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, "slow.png")
            img = QImage(4, 4, QImage.Format.Format_ARGB32)
            img.fill(QColor("#ff0000"))
            img.save(img_path, "PNG")

            try:
                with patch.object(
                    project_io_controller,
                    "ImageParser",
                    autospec=True,
                    side_effect=slow_parser,
                ):
                    win.open_file(img_path, interactive=False)
                    self.assertTrue(started.wait(timeout=2.0))
                    QApplication.processEvents()
                    self.assertIsNotNone(win._io_controller._progress_dialog)

                    win._io_controller._on_progress_canceled()
                    QApplication.processEvents()
            finally:
                release.set()

            _wait_for_workers(win)
            self.assertEqual(win._tab_widget.count(), 0)
            self.assertEqual(len(win._active_workers), 0)
            self.assertIsNone(win._io_controller._progress_dialog)
            self.assertIsNone(win._io_controller._progress_timer)

    def test_cancel_during_import_into_existing_doc_adds_no_layer(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        doc = win._create_document(State(), None)

        started = threading.Event()
        release = threading.Event()

        def slow_parser(image: QImage, bg_color: QColor | None, **kwargs):
            cancel_event = kwargs["cancel_event"]
            started.set()
            while not cancel_event.is_set():
                if release.wait(timeout=0.01):
                    break
            if cancel_event.is_set():
                raise ParseCancelledError("cancelled in test")
            return ImageParser(image, bg_color)

        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, "layer_cancel.png")
            img = QImage(4, 4, QImage.Format.Format_ARGB32)
            img.fill(QColor("#00ff00"))
            img.save(img_path, "PNG")

            try:
                with patch.object(
                    project_io_controller,
                    "ImageParser",
                    autospec=True,
                    side_effect=slow_parser,
                ):
                    started_import = win._io_controller.import_image_layer_into_doc(
                        doc, img_path, interactive=False
                    )
                    self.assertTrue(started_import)
                    self.assertTrue(started.wait(timeout=2.0))
                    QApplication.processEvents()

                    win._io_controller._on_progress_canceled()
                    QApplication.processEvents()
            finally:
                release.set()

            _wait_for_workers(win)
            self.assertEqual(len(doc.state.layers), 0)
            self.assertIsNone(win._io_controller._progress_dialog)

    def test_progress_updates_and_clean_disposal_on_completion(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)

        started = threading.Event()
        proceed = threading.Event()

        def controlled_parser(image: QImage, bg_color: QColor | None, **kwargs):
            progress_cb = kwargs["progress_callback"]
            progress_cb(2, 4, 1, 2, "#aa0000")
            started.set()
            proceed.wait(timeout=2.0)
            return ImageParser(image, bg_color)

        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, "ok.png")
            img = QImage(2, 2, QImage.Format.Format_ARGB32)
            img.fill(QColor("#aa0000"))
            img.save(img_path, "PNG")

            try:
                with patch.object(
                    project_io_controller,
                    "ImageParser",
                    autospec=True,
                    side_effect=controlled_parser,
                ):
                    win.open_file(img_path, interactive=False)
                    self.assertTrue(started.wait(timeout=2.0))
                    deadline = time.monotonic() + 2.0
                    dlg = win._io_controller._progress_dialog
                    while dlg is not None and dlg.value() < 500 and time.monotonic() < deadline:
                        QApplication.processEvents()
                        time.sleep(0.01)

                    dlg = win._io_controller._progress_dialog
                    self.assertIsNotNone(dlg)
                    assert dlg is not None
                    self.assertEqual(dlg.maximum(), project_io_controller.PROGRESS_SCALE)
                    self.assertEqual(dlg.value(), 500)
                    self.assertIn("#aa0000", dlg.labelText())
            finally:
                proceed.set()

            _wait_for_workers(win)
            self.assertEqual(win._tab_widget.count(), 1)
            self.assertIsNotNone(win.state)
            assert win.state is not None
            self.assertEqual(len(win.state.layers), 1)
            self.assertIsNone(win._io_controller._progress_dialog)
            self.assertIsNone(win._io_controller._progress_timer)

    def test_mcp_cancel_resolves_future_cleanly(self) -> None:
        win = MainWindow()
        self.addCleanup(_cleanup_window, win)
        win._create_document(State(), None)
        ctrl = McpCommandController(win)

        started = threading.Event()
        release = threading.Event()

        def slow_parser(image: QImage, bg_color: QColor | None, **kwargs):
            cancel_event = kwargs["cancel_event"]
            started.set()
            while not cancel_event.is_set():
                if release.wait(timeout=0.01):
                    break
            if cancel_event.is_set():
                raise ParseCancelledError("cancelled")
            return ImageParser(image, bg_color)

        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, "mcp.png")
            img = QImage(3, 3, QImage.Format.Format_ARGB32)
            img.fill(QColor("#336699"))
            img.save(img_path, "PNG")

            future: Future[dict[str, object]] = Future()
            try:
                with patch.object(
                    project_io_controller,
                    "ImageParser",
                    autospec=True,
                    side_effect=slow_parser,
                ):
                    ctrl.on_add_layer({"filepath": img_path}, future)
                    QApplication.processEvents()
                    self.assertTrue(started.wait(timeout=2.0))
                    win._io_controller._on_progress_canceled()
                    QApplication.processEvents()
            finally:
                release.set()

            self.assertTrue(future.done())
            self.assertEqual(
                future.result(timeout=1.0),
                {"success": False, "error": "Layer parsing cancelled"},
            )
            assert win.state is not None
            self.assertEqual(len(win.state.layers), 0)
