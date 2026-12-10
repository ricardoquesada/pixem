# Pixem
# Copyright 2026 - Ricardo Quesada

import os
import sys
import tempfile
import unittest
from unittest.mock import create_autospec, patch

# Ensure src is in path
sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QColorDialog, QDialog

import preference_dialog
import preferences
from font_dialog import FontCanvas, FontDialog
from preference_dialog import ColorType, PreferenceDialog
from preferences import Preferences
from tests.test_helpers import isolated_preferences


class MockSettings:
    def __init__(self):
        self.hoop_size = (4.0, 4.0)
        self.hoop_visible = True
        self.partition_foreground_color_name = "#800000ff"
        self.partition_background_color_name = "#80ff0000"
        self.canvas_background_color_name = "#a0a0a0ff"
        self.hoop_color_name = "#c0c0c0ff"
        self.delete_point_enabled = False
        self.open_file_on_startup = True
        self.thread_palette = "brother_pec"

    def get_hoop_size(self) -> tuple[float, float]:
        return self.hoop_size

    def set_hoop_size(self, size: tuple[float, float]) -> None:
        self.hoop_size = size

    def get_hoop_visible(self) -> bool:
        return self.hoop_visible

    def set_hoop_visible(self, visible: bool) -> None:
        self.hoop_visible = visible

    def get_partition_foreground_color_name(self) -> str:
        return self.partition_foreground_color_name

    def set_partition_foreground_color_name(self, color: str) -> None:
        self.partition_foreground_color_name = color

    def get_partition_background_color_name(self) -> str:
        return self.partition_background_color_name

    def set_partition_background_color_name(self, color: str) -> None:
        self.partition_background_color_name = color

    def get_canvas_background_color_name(self) -> str:
        return self.canvas_background_color_name

    def set_canvas_background_color_name(self, color: str) -> None:
        self.canvas_background_color_name = color

    def get_hoop_color_name(self) -> str:
        return self.hoop_color_name

    def set_hoop_color_name(self, color: str) -> None:
        self.hoop_color_name = color

    def get_delete_point_enabled(self) -> bool:
        return self.delete_point_enabled

    def set_delete_point_enabled(self, enabled: bool) -> None:
        self.delete_point_enabled = enabled

    def get_open_file_on_startup(self) -> bool:
        return self.open_file_on_startup

    def set_open_file_on_startup(self, value: bool) -> None:
        self.open_file_on_startup = value

    def get_thread_palette(self) -> str:
        return self.thread_palette

    def set_thread_palette(self, palette_id: str) -> None:
        self.thread_palette = palette_id


class TestPreferenceDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.mock_global_prefs = create_autospec(Preferences, instance=True)
        self.mock_global_prefs.get_canvas_handle_color_name.return_value = "#ff007acd"
        self.mock_global_prefs.get_custom_hoop_size.return_value = (10.0, 10.0)

        self.patcher = patch.object(
            preference_dialog,
            "get_global_preferences",
            return_value=self.mock_global_prefs,
            autospec=True,
        )
        self.patcher.start()

        self.settings = MockSettings()
        self.dialog = PreferenceDialog(self.settings)

    def tearDown(self):
        self.patcher.stop()

    def test_init_with_preset_size(self):
        # The mock settings has hoop_size (4.0, 4.0)
        # This matches the 4x4 preset.
        self.assertTrue(self.dialog._hoop_4_4_radio.isChecked())
        self.assertFalse(self.dialog._hoop_custom_radio.isChecked())
        self.assertFalse(self.dialog._custom_size_x_spinbox.isEnabled())

    def test_init_with_custom_size(self):
        # Set a size that doesn't match any preset (e.g. 8x8)
        self.settings.hoop_size = (8.0, 8.0)
        dialog = PreferenceDialog(self.settings)

        self.assertTrue(dialog._hoop_custom_radio.isChecked())
        self.assertTrue(dialog._custom_size_x_spinbox.isEnabled())
        self.assertAlmostEqual(dialog._custom_size_x_spinbox.value(), 8.0)
        self.assertAlmostEqual(dialog._custom_size_y_spinbox.value(), 8.0)
        self.assertEqual(dialog._custom_unit_combo.currentIndex(), 0)  # inches by default

    def test_custom_unit_conversion_to_mm(self):
        # Select custom radio
        self.dialog._hoop_custom_radio.setChecked(True)
        self.dialog._custom_size_x_spinbox.setValue(10.0)  # 10 inches
        self.dialog._custom_size_y_spinbox.setValue(5.0)  # 5 inches

        # Switch unit to mm
        self.dialog._custom_unit_combo.setCurrentIndex(1)  # mm

        # Values should be converted to mm (10 * 25.4 = 254.0, 5 * 25.4 = 127.0)
        self.assertAlmostEqual(self.dialog._custom_size_x_spinbox.value(), 254.0)
        self.assertAlmostEqual(self.dialog._custom_size_y_spinbox.value(), 127.0)
        self.assertEqual(self.dialog._custom_size_x_spinbox.suffix(), " mm")
        self.assertEqual(self.dialog._custom_size_x_spinbox.decimals(), 1)

    def test_custom_unit_conversion_to_inches(self):
        # Select custom radio and set to mm
        self.dialog._hoop_custom_radio.setChecked(True)
        self.dialog._custom_unit_combo.setCurrentIndex(1)  # mm
        self.dialog._custom_size_x_spinbox.setValue(100.0)  # 100 mm
        self.dialog._custom_size_y_spinbox.setValue(200.0)  # 200 mm

        # Switch unit to inches
        self.dialog._custom_unit_combo.setCurrentIndex(0)  # inches

        # Values should be converted to inches (100 / 25.4 = 3.937..., 200 / 25.4 = 7.874...)
        self.assertAlmostEqual(self.dialog._custom_size_x_spinbox.value(), 3.937, places=3)
        self.assertAlmostEqual(self.dialog._custom_size_y_spinbox.value(), 7.874, places=3)
        self.assertEqual(self.dialog._custom_size_x_spinbox.suffix(), " in")
        self.assertEqual(self.dialog._custom_size_x_spinbox.decimals(), 3)

    def test_apply_preset(self):
        # Change preset to 5x7
        self.dialog._hoop_5_7_radio.setChecked(True)
        self.dialog._apply()

        self.assertEqual(self.settings.hoop_size, (5.0, 7.0))

    def test_apply_custom_inches(self):
        self.dialog._hoop_custom_radio.setChecked(True)
        self.dialog._custom_unit_combo.setCurrentIndex(0)  # inches
        self.dialog._custom_size_x_spinbox.setValue(6.5)
        self.dialog._custom_size_y_spinbox.setValue(8.5)

        self.dialog._apply()

        self.assertEqual(self.settings.hoop_size, (6.5, 8.5))

    def test_apply_custom_mm(self):
        self.dialog._hoop_custom_radio.setChecked(True)
        self.dialog._custom_unit_combo.setCurrentIndex(1)  # mm
        self.dialog._custom_size_x_spinbox.setValue(100.0)  # 100 mm
        self.dialog._custom_size_y_spinbox.setValue(150.0)  # 150 mm

        self.dialog._apply()

        # Values should be saved in inches (100/25.4, 150/25.4)
        self.assertAlmostEqual(self.settings.hoop_size[0], 100.0 / 25.4)
        self.assertAlmostEqual(self.settings.hoop_size[1], 150.0 / 25.4)

    def test_init_with_fractional_presets(self):
        self.settings.hoop_size = (1.0, 2.5)
        dialog_a = PreferenceDialog(self.settings)
        self.assertTrue(dialog_a._hoop_1_25_radio.isChecked())
        self.assertFalse(dialog_a._hoop_custom_radio.isChecked())

        self.settings.hoop_size = (2.5, 1.0)
        dialog_b = PreferenceDialog(self.settings)
        self.assertTrue(dialog_b._hoop_25_1_radio.isChecked())
        self.assertFalse(dialog_b._hoop_custom_radio.isChecked())

    def test_init_with_fractional_custom_sizes_does_not_snap_to_4x4(self):
        for custom_size in ((4.5, 4.5), (110.0 / 25.4, 110.0 / 25.4)):
            self.settings.hoop_size = custom_size
            dialog = PreferenceDialog(self.settings)
            self.assertTrue(dialog._hoop_custom_radio.isChecked())
            self.assertFalse(dialog._hoop_4_4_radio.isChecked())
            self.assertAlmostEqual(dialog._custom_size_x_spinbox.value(), custom_size[0], places=3)
            self.assertAlmostEqual(dialog._custom_size_y_spinbox.value(), custom_size[1], places=3)

    def test_choose_color_passes_initial_and_parent(self):
        expected_initial = self.dialog._colors[ColorType.CANVAS_BACKGROUND].color
        with patch.object(
            QColorDialog, "getColor", return_value=QColor("#112233"), autospec=True
        ) as mock_get_color:
            self.dialog._on_choose_color(ColorType.CANVAS_BACKGROUND)

        mock_get_color.assert_called_once()
        kwargs = mock_get_color.call_args.kwargs
        self.assertEqual(kwargs["initial"], expected_initial)
        self.assertIs(kwargs["parent"], self.dialog)

    def test_color_label_uses_contrasting_text_color(self):
        self.dialog._colors[ColorType.CANVAS_BACKGROUND].color = QColor("#ff000000")
        self.dialog._update_color_label(ColorType.CANVAS_BACKGROUND)
        dark_style = self.dialog._colors[ColorType.CANVAS_BACKGROUND].button.styleSheet()
        self.assertIn("color: #ffffff", dark_style)

        self.dialog._colors[ColorType.CANVAS_BACKGROUND].color = QColor("#ffffffff")
        self.dialog._update_color_label(ColorType.CANVAS_BACKGROUND)
        light_style = self.dialog._colors[ColorType.CANVAS_BACKGROUND].button.styleSheet()
        self.assertIn("color: #000000", light_style)

    def test_font_dialog_color_picker_initial_parent_and_contrast(self):
        dialog = FontDialog("HI", None, "#000000")
        self.assertIn("color: #ffffff", dialog._color_button.styleSheet())
        self.assertEqual(dialog._color_button.text(), "#000000")

        with patch.object(
            QColorDialog, "getColor", return_value=QColor("#ffffff"), autospec=True
        ) as mock_get_color:
            dialog._on_choose_color()

        mock_get_color.assert_called_once_with(initial=QColor("#000000"), parent=dialog)
        self.assertIn("color: #000000", dialog._color_button.styleSheet())

    def test_font_dialog_disables_ok_and_rejects_empty_text(self):
        dialog = FontDialog("", None, "#000000")
        self.assertFalse(dialog._ok_button.isEnabled())

        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)

        dialog._text_edit.setText("HELLO")
        self.assertTrue(dialog._ok_button.isEnabled())

        dialog._text_edit.setText("")
        self.assertFalse(dialog._ok_button.isEnabled())

        dialog._text_edit.setText("A")
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_custom_hoop_size_persisted_separately_from_preset(self):
        self.mock_global_prefs.get_custom_hoop_size.return_value = (7.25, 9.5)
        dialog = PreferenceDialog(self.settings)

        self.assertTrue(dialog._hoop_4_4_radio.isChecked())
        self.assertAlmostEqual(dialog._custom_size_x_spinbox.value(), 7.25)
        self.assertAlmostEqual(dialog._custom_size_y_spinbox.value(), 9.5)

        dialog._hoop_custom_radio.setChecked(True)
        dialog._custom_size_x_spinbox.setValue(6.25)
        dialog._custom_size_y_spinbox.setValue(8.75)
        dialog._apply()

        self.mock_global_prefs.set_custom_hoop_size.assert_called_once_with((6.25, 8.75))

    def test_preferences_custom_hoop_size_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ini_path = os.path.join(tmpdir, "prefs.ini")
            with patch.object(
                preferences,
                "QSettings",
                autospec=True,
                side_effect=lambda *args, **kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
            ):
                prefs = preferences.Preferences()
                self.assertEqual(prefs.get_custom_hoop_size(), (10.0, 10.0))
                prefs.set_hoop_size((5.0, 7.0))
                prefs.set_custom_hoop_size((8.5, 11.25))
                self.assertEqual(prefs.get_hoop_size(), (5.0, 7.0))
                self.assertEqual(prefs.get_custom_hoop_size(), (8.5, 11.25))

    def test_font_canvas_checkerboard_contrasts_white_and_black_text(self):
        bg_canvas = FontCanvas()
        bg_canvas.resize(40, 40)
        bg_img = QImage(bg_canvas.size(), QImage.Format.Format_ARGB32)
        bg_canvas.render(bg_img)
        bg_colors = {
            bg_img.pixelColor(x, y).rgb()
            for y in range(bg_img.height())
            for x in range(bg_img.width())
        }
        self.assertGreaterEqual(len(bg_colors), 2)
        self.assertIn(QColor(224, 224, 224).rgb(), bg_colors)
        self.assertIn(QColor(196, 196, 196).rgb(), bg_colors)

        for text_hex in ("#ffffff", "#000000"):
            with self.subTest(text_hex=text_hex):
                dlg = FontDialog("HI", None, text_hex)
                rendered = QImage(dlg._canvas.size(), QImage.Format.Format_ARGB32)
                dlg._canvas.render(rendered)
                pixels = {
                    rendered.pixelColor(x, y).rgb()
                    for y in range(rendered.height())
                    for x in range(rendered.width())
                }
                self.assertIn(QColor(text_hex).rgb(), pixels)
                self.assertIn(QColor(224, 224, 224).rgb(), pixels)
                self.assertIn(QColor(196, 196, 196).rgb(), pixels)

    def test_preferences_last_dirs_persistence_and_missing_sanitization(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ini_path = os.path.join(tmpdir, "prefs.ini")
            proj_dir = os.path.join(tmpdir, "projects")
            img_dir = os.path.join(tmpdir, "images")
            os.makedirs(proj_dir)
            os.makedirs(img_dir)
            with patch.object(
                preferences,
                "QSettings",
                autospec=True,
                side_effect=lambda *args, **kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
            ):
                prefs = preferences.Preferences()
                self.assertEqual(prefs.get_last_project_dir(), "")
                self.assertEqual(prefs.get_last_image_dir(), "")

                prefs.set_last_project_dir(proj_dir)
                prefs.set_last_image_dir(img_dir)
                self.assertEqual(prefs.get_last_project_dir(), proj_dir)
                self.assertEqual(prefs.get_last_image_dir(), img_dir)

                # Nonexistent directories are ignored on write.
                missing_dir = os.path.join(tmpdir, "does_not_exist")
                prefs.set_last_project_dir(missing_dir)
                prefs.set_last_image_dir(missing_dir)
                self.assertEqual(prefs.get_last_project_dir(), proj_dir)
                self.assertEqual(prefs.get_last_image_dir(), img_dir)

                # Deleting a previously saved directory sanitizes get_* back to "".
                os.rmdir(proj_dir)
                os.rmdir(img_dir)
                self.assertEqual(prefs.get_last_project_dir(), "")
                self.assertEqual(prefs.get_last_image_dir(), "")

    def test_thread_palette_selection_and_remove_button_state(self):
        idx_iso = self.dialog._thread_palette_combo.findData("isacord_polyester")
        self.assertGreaterEqual(idx_iso, 0)
        self.assertFalse(self.dialog._remove_palette_btn.isEnabled())

        self.dialog._thread_palette_combo.setCurrentIndex(idx_iso)
        self.dialog._apply()
        self.assertEqual(self.settings.get_thread_palette(), "isacord_polyester")

    def test_grid_group_box_escapes_ampersand(self) -> None:
        with isolated_preferences():
            global_dialog = PreferenceDialog(None)
            self.addCleanup(global_dialog.close)
            self.assertEqual(global_dialog._grid_group_box.title(), "Grid && Snapping")


if __name__ == "__main__":
    unittest.main()
