# Pixem
# Copyright 2026 - Ricardo Quesada
"""Unit tests for Preferences sanitization, clamping, and recent-files persistence."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

import preferences as prefs_mod


def _make_ini_preferences(ini_path: str) -> prefs_mod.Preferences:
    with patch.object(
        prefs_mod,
        "QSettings",
        autospec=True,
        side_effect=lambda *args, **kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
    ):
        return prefs_mod.Preferences()


class TestPreferences(unittest.TestCase):
    """Verifies QSettings sanitization, clamping, and singleton management."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_hoop_size_clamping_and_corrupt_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ini_path = os.path.join(tmpdir, "prefs_hoop.ini")
            prefs = _make_ini_preferences(ini_path)
            self.assertEqual(prefs.get_hoop_size(), (4.0, 4.0))

            raw = QSettings(ini_path, QSettings.Format.IniFormat)
            raw.setValue("hoop/size_x", -5.0)
            raw.setValue("hoop/size_y", 500.0)
            raw.sync()
            self.assertEqual(prefs.get_hoop_size(), (0.1, 100.0))

            for bad_x, bad_y in (("nan", "inf"), ("abc", True), (float("inf"), False)):
                raw.setValue("hoop/size_x", bad_x)
                raw.setValue("hoop/size_y", bad_y)
                raw.sync()
                self.assertEqual(prefs.get_hoop_size(), (4.0, 4.0))

    def test_grid_size_clamping_and_signal_emission(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ini_path = os.path.join(tmpdir, "prefs_grid.ini")
            prefs = _make_ini_preferences(ini_path)
            emitted: list[float] = []
            prefs.grid_size_changed.connect(emitted.append)

            prefs.set_grid_size_mm(0.01)
            self.assertEqual(prefs.get_grid_size_mm(), 0.5)
            self.assertEqual(emitted, [0.5])

            # Setting another out-of-range value that clamps to the same 0.5 does not emit again.
            prefs.set_grid_size_mm(0.2)
            self.assertEqual(emitted, [0.5])

            prefs.set_grid_size_mm(999.0)
            self.assertEqual(prefs.get_grid_size_mm(), 500.0)
            self.assertEqual(emitted, [0.5, 500.0])

            raw = QSettings(ini_path, QSettings.Format.IniFormat)
            raw.setValue("canvas/grid_size_mm", "not-a-float")
            raw.sync()
            self.assertEqual(prefs.get_grid_size_mm(), 10.0)

    def test_recent_files_persistence_and_missing_file_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ini_path = os.path.join(tmpdir, "prefs_recent.ini")
            file_a = os.path.join(tmpdir, "a.pixemproj")
            file_b = os.path.join(tmpdir, "b.pixemproj")
            with open(file_a, "w", encoding="utf-8") as fh:
                fh.write("a")
            with open(file_b, "w", encoding="utf-8") as fh:
                fh.write("b")

            prefs = _make_ini_preferences(ini_path)
            prefs.add_recent_file(file_a)
            prefs.add_recent_file(file_b)
            prefs.add_recent_file(file_a)
            self.assertEqual(list(prefs.get_recent_files()), [file_a, file_b])

            os.unlink(file_b)
            reloaded = _make_ini_preferences(ini_path)
            self.assertEqual(list(reloaded.get_recent_files()), [file_a])

            reloaded.clear_recent_files()
            self.assertEqual(list(reloaded.get_recent_files()), [])

    def test_set_global_preferences_replaces_and_restores_singleton(self) -> None:
        prev = prefs_mod._global_preferences
        with tempfile.TemporaryDirectory() as tmpdir:
            ini_path = os.path.join(tmpdir, "prefs_singleton.ini")
            custom = _make_ini_preferences(ini_path)
            try:
                prefs_mod.set_global_preferences(custom)
                self.assertIs(prefs_mod.get_global_preferences(), custom)
            finally:
                prefs_mod.set_global_preferences(prev)

    def test_crop_to_content_on_import_persistence_and_string_coercion(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ini_path = os.path.join(tmpdir, "prefs_crop.ini")
            prefs = _make_ini_preferences(ini_path)
            self.assertFalse(prefs.get_crop_to_content_on_import())

            prefs.set_crop_to_content_on_import(True)
            self.assertTrue(prefs.get_crop_to_content_on_import())

            reloaded = _make_ini_preferences(ini_path)
            self.assertTrue(reloaded.get_crop_to_content_on_import())

            raw = QSettings(ini_path, QSettings.Format.IniFormat)
            raw.setValue("files/crop_to_content_on_import", "false")
            raw.sync()
            self.assertFalse(reloaded.get_crop_to_content_on_import())

            raw.setValue("files/crop_to_content_on_import", "true")
            raw.sync()
            self.assertTrue(reloaded.get_crop_to_content_on_import())


if __name__ == "__main__":
    unittest.main()
