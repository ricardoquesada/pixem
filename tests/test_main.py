# Pixem
# Copyright 2026 - Ricardo Quesada

import io
import logging
import os
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack, contextmanager, redirect_stdout
from unittest.mock import create_autospec, patch

# Ensure src is in path
sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QCoreApplication, QSettings
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

import canvas
import main as app_main
import main_window
import partition_dialog
import preference_dialog
import preferences
import state
from about_dialog import VERSION
from document import Document
from layer import ImageLayer
from main import main
from main_window import MainWindow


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
            patch.object(state, "get_global_preferences", return_value=prefs, autospec=True),
            patch.object(canvas, "get_global_preferences", return_value=prefs, autospec=True),
            patch.object(
                partition_dialog, "get_global_preferences", return_value=prefs, autospec=True
            ),
            patch.object(
                preference_dialog, "get_global_preferences", return_value=prefs, autospec=True
            ),
        ):
            yield prefs


def _close_clean_window(window: MainWindow) -> None:
    """Marks all open document tabs clean and closes `window` headlessly."""
    for i in range(window._tab_widget.count()):
        doc = window._tab_widget.widget(i)
        if isinstance(doc, Document):
            doc.state.undo_stack.setClean()
    window.close()
    QApplication.processEvents()


class TestMainArgParsing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Create QApplication instance if it doesn't exist (needed for MainWindow)
        cls.app = QApplication.instance() or QApplication([])

    @patch.object(app_main, "QTranslator", autospec=True)
    @patch.object(app_main, "QApplication", autospec=True)
    @patch.object(app_main, "MainWindow", autospec=True)
    def test_main_no_args(self, mock_main_window, mock_qapp, mock_qtranslator):
        with patch.object(sys, "argv", ["main.py"]):
            mock_app_instance = create_autospec(QApplication, instance=True)
            mock_qapp.instance.return_value = mock_app_instance
            mock_qapp.return_value = mock_app_instance

            with self.assertRaises(SystemExit):
                main()

            mock_main_window.assert_called_once_with(filename=None)

    @patch.object(app_main, "QTranslator", autospec=True)
    @patch.object(app_main, "QApplication", autospec=True)
    @patch.object(app_main, "MainWindow", autospec=True)
    def test_main_with_file_arg(self, mock_main_window, mock_qapp, mock_qtranslator):
        test_file = "examples/guali_adidas.png"
        with patch.object(sys, "argv", ["main.py", test_file]):
            mock_app_instance = create_autospec(QApplication, instance=True)
            mock_qapp.instance.return_value = mock_app_instance
            mock_qapp.return_value = mock_app_instance

            with self.assertRaises(SystemExit):
                main()

            mock_main_window.assert_called_once_with(filename=test_file)

    def test_install_translators_parents_both_translators(self):
        mock_app = create_autospec(QApplication, instance=True)
        with patch.object(app_main, "QTranslator", autospec=True) as mock_qtranslator:
            mock_qtranslator.return_value.load.return_value = True
            app_main._install_translators(mock_app)

        self.assertEqual(mock_qtranslator.call_count, 2)
        for call in mock_qtranslator.call_args_list:
            self.assertEqual(call.args, (mock_app,))

    def test_configure_application_sets_desktop_name_and_version(self):
        mock_app = create_autospec(QApplication, instance=True)
        app_main._configure_application(mock_app)

        mock_app.setDesktopFileName.assert_called_once_with("pixem")
        mock_app.setApplicationVersion.assert_called_once_with(VERSION)

    def test_configure_logging_defaults_to_info_and_supports_debug(self):
        with patch.object(logging, "basicConfig", autospec=True) as mock_basic_config:
            app_main._configure_logging()
            self.assertEqual(mock_basic_config.call_args.kwargs["level"], logging.INFO)

            app_main._configure_logging(debug=True)
            self.assertEqual(mock_basic_config.call_args.kwargs["level"], logging.DEBUG)

    def test_version_flag_prints_version_and_exits_zero(self):
        stdout_buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["main.py", "--version"]),
            redirect_stdout(stdout_buf),
            self.assertRaises(SystemExit) as exc_ctx,
        ):
            app_main._parse_args()

        self.assertEqual(exc_ctx.exception.code, 0)
        self.assertEqual(stdout_buf.getvalue().strip(), f"Pixem {VERSION}")


class TestMainWindowOpenFile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._exit_stack = ExitStack()
        self.addCleanup(self._exit_stack.close)
        self._exit_stack.enter_context(_isolated_preferences())
        self.window = MainWindow()

    def tearDown(self):
        try:
            _close_clean_window(self.window)
        finally:
            self._exit_stack.close()

    def test_open_image_file_via_cli(self):
        test_file = os.path.join(os.path.dirname(__file__), "../examples/guali_adidas.png")
        self.assertTrue(os.path.exists(test_file), f"Test image not found at {test_file}")

        # Call open_file
        self.window.open_file(test_file)

        # Wait until background parsing finishes.
        start_time = time.time()
        while len(self.window._active_workers) > 0:
            QCoreApplication.processEvents()
            time.sleep(0.05)
            if time.time() - start_time > 15.0:
                self.fail("Timed out waiting for image parsing to complete")

        self.assertIsNotNone(self.window.active_document)
        self.assertIsNotNone(self.window.state)
        self.assertEqual(len(self.window.state.layers), 1)

        layer = self.window.state.layers[0]
        self.assertEqual(layer.name, "ImageLayer 1")
        self.assertGreater(len(layer.partitions), 0)

        # Mark state as clean to avoid "unsaved changes" dialog
        self.window.state.undo_stack.setClean()


class TestMainWindowTabs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._exit_stack = ExitStack()
        self.addCleanup(self._exit_stack.close)
        self._exit_stack.enter_context(_isolated_preferences())
        self.window = MainWindow()

    def tearDown(self):
        try:
            _close_clean_window(self.window)
        finally:
            self._exit_stack.close()

    def test_tab_dirty_indicator(self):
        # 1. Create a new project (should have 1 tab "Untitled")
        self.window._on_new_project()
        self.assertEqual(self.window._tab_widget.count(), 1)
        self.assertEqual(self.window._tab_widget.tabText(0), "Untitled")
        self.assertEqual(self.window.windowTitle(), "(untitled) - Pixem")

        layer = ImageLayer(QImage(10, 10, QImage.Format_ARGB32))
        self.window.state.add_layer(layer)

        # 3. Verify tab title has asterisk and window title has asterisk
        self.assertEqual(self.window._tab_widget.tabText(0), "Untitled*")
        self.assertEqual(self.window.windowTitle(), "(untitled)* - Pixem")

        # 4. Undo the change
        self.window.state.undo_stack.undo()

        # 5. Verify tab title and window title are clean again
        self.assertEqual(self.window._tab_widget.tabText(0), "Untitled")
        self.assertEqual(self.window.windowTitle(), "(untitled) - Pixem")

        # 6. Make it dirty again
        self.window.state.add_layer(layer)
        self.assertEqual(self.window._tab_widget.tabText(0), "Untitled*")

        with tempfile.NamedTemporaryFile(suffix=".pixemproj", delete=False) as tmp:
            temp_filename = tmp.name

        try:
            # We simulate save by calling save_to_filename on state.
            # This should trigger cleanChanged and update the tab.
            self.window.state.save_to_filename(temp_filename)

            # Verify tab title is now the filename and NOT dirty
            expected_title = os.path.basename(temp_filename)
            self.assertEqual(self.window._tab_widget.tabText(0), expected_title)
            self.assertEqual(self.window.windowTitle(), f"{expected_title} - Pixem")
        finally:
            if os.path.exists(temp_filename):
                os.remove(temp_filename)


if __name__ == "__main__":
    unittest.main()
