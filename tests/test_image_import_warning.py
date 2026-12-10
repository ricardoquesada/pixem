# Pixem
# Copyright 2026 - Ricardo Quesada
"""Tests for image statistics and large-image warnings in the import dialog."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from image_import_dialog import ImageImportOptionsDialog
from image_utils import ImageStats, compute_image_stats


class TestComputeImageStats(unittest.TestCase):
    """Tests for compute_image_stats opaque pixel and unique color counting."""

    def test_null_and_empty_images(self) -> None:
        self.assertEqual(
            compute_image_stats(QImage()),
            ImageStats(opaque_pixel_count=0, unique_color_count=0, color_count_capped=False),
        )
        zero = QImage(0, 0, QImage.Format.Format_ARGB32)
        self.assertEqual(
            compute_image_stats(zero),
            ImageStats(opaque_pixel_count=0, unique_color_count=0, color_count_capped=False),
        )

    def test_counts_only_fully_opaque_pixels_and_caps_unique_colors(self) -> None:
        img = QImage(10, 4, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        # Semi-transparent pixel must be ignored, matching PathFinder.
        img.setPixelColor(0, 0, QColor(255, 0, 0, 128))
        for x in range(1, 7):
            img.setPixelColor(x, 1, QColor(x * 20, 10, 30, 255))
        # Repeat an opaque color to verify deduplication.
        img.setPixelColor(7, 1, QColor(20, 10, 30, 255))

        exact = compute_image_stats(img, max_unique_colors=10)
        self.assertEqual(
            exact,
            ImageStats(opaque_pixel_count=7, unique_color_count=6, color_count_capped=False),
        )

        capped = compute_image_stats(img, max_unique_colors=4)
        self.assertEqual(
            capped,
            ImageStats(opaque_pixel_count=7, unique_color_count=4, color_count_capped=True),
        )


class TestLargeImageImportWarning(unittest.TestCase):
    """Tests for ImageImportOptionsDialog stats labels and large-image warning."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_small_image_shows_stats_without_warning(self) -> None:
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        for y in range(2, 6):
            for x in range(2, 6):
                img.setPixelColor(x, y, QColor("#cc2244"))

        dlg = ImageImportOptionsDialog(img, default_crop_to_content=False)
        try:
            self.assertFalse(dlg.is_large_image)
            self.assertEqual(dlg._colors_label.text(), "1")
            self.assertEqual(dlg._opaque_pixels_label.text(), "16")
            self.assertTrue(dlg._large_image_warning_label.isHidden())
        finally:
            dlg.close()

    def test_large_dimensions_warn_and_crop_to_content_can_clear_warning(self) -> None:
        img = QImage(160, 160, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        for y in range(70, 74):
            for x in range(70, 74):
                img.setPixelColor(x, y, QColor("#00aa88"))

        dlg = ImageImportOptionsDialog(img, default_crop_to_content=False)
        try:
            self.assertTrue(dlg.is_large_image)
            self.assertFalse(dlg._large_image_warning_label.isHidden())
            self.assertIn("160 \u00d7 160 px", dlg._large_image_warning_label.text())

            dlg._crop_checkbox.setChecked(True)
            QApplication.processEvents()
            self.assertFalse(dlg.is_large_image)
            self.assertTrue(dlg._large_image_warning_label.isHidden())
        finally:
            dlg.close()

    def test_many_colors_triggers_warning_even_on_small_dimensions(self) -> None:
        img = QImage(10, 10, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        for idx in range(40):
            img.setPixelColor(idx % 10, idx // 10, QColor(idx * 5, 20, 200, 255))

        dlg = ImageImportOptionsDialog(img, default_crop_to_content=False)
        try:
            self.assertTrue(dlg.is_large_image)
            self.assertEqual(dlg._colors_label.text(), "40")
            self.assertEqual(dlg._opaque_pixels_label.text(), "40")
            self.assertFalse(dlg._large_image_warning_label.isHidden())
        finally:
            dlg.close()
