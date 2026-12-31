# Pixem
# Copyright 2026 - Ricardo Quesada

"""Unit tests for one-click patch border generation and .zip format bundles."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from embroidery import (
    DEFAULT_BUNDLE_FORMATS,
    EmptyStitchPlanError,
    StitchPlan,
    StitchPlanner,
    build_bundle_readme,
    export_all_formats_bundle,
)
from layer import ImageLayer, LayerProperties
from patch_border import PatchBorderOptions, build_patch_border_image, build_patch_border_layer


def _make_hollow_sprite() -> QImage:
    """Creates a 6x6 red ring with an enclosed 2x2 transparent center hole."""
    img = QImage(6, 6, QImage.Format.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    for y in range(6):
        for x in range(6):
            if 2 <= x <= 3 and 2 <= y <= 3:
                continue
            img.setPixelColor(x, y, QColor("#e63946"))
    return img


class TestPatchBorderGenerator(unittest.TestCase):
    """Tests for one-click silhouette patch border image and layer synthesis."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_patch_border_wraps_outer_silhouette_and_ignores_inner_hole(self) -> None:
        sprite = _make_hollow_sprite()
        opts = PatchBorderOptions(
            margin_px=1,
            thickness_px=2,
            border_color="#112233",
            backing_color=None,
            rounded_corners=True,
        )
        border_img, (pad_x, pad_y) = build_patch_border_image(sprite, opts)
        self.assertEqual((pad_x, pad_y), (3, 3))
        self.assertEqual((border_img.width(), border_img.height()), (12, 12))

        # Enclosed hole center (3+2, 3+2) stays transparent (border only around outer silhouette).
        self.assertEqual(border_img.pixelColor(5, 5).alpha(), 0)
        # Outer ring directly above top edge of sprite (y = 3 - 2 = 1, x = 5) is painted.
        self.assertEqual(border_img.pixelColor(5, 1).name().lower(), "#112233")

    def test_patch_border_layer_aligns_origin_orders_backing_and_sets_stop(self) -> None:
        sprite = _make_hollow_sprite()
        src_layer = ImageLayer(sprite)
        src_layer.properties = LayerProperties(
            name="Emblem",
            position=(20.0, 30.0),
            pixel_size=(2.5, 2.5),
            rotation=15,
        )
        opts = PatchBorderOptions(
            margin_px=1,
            thickness_px=1,
            border_color="#000000",
            backing_color="#eeeeee",
            fill_method="contour_fill",
            row_spacing_mm=0.25,
            add_placement_stop=True,
        )
        border_layer = build_patch_border_layer(src_layer, opts)
        self.assertIsNotNone(border_layer)
        assert border_layer is not None

        # Pad = 2 px -> shifted left/up by 2 * 2.5 = 5.0 mm so rotated centers stay identical.
        self.assertEqual(border_layer.properties.position, (15.0, 25.0))
        self.assertEqual(border_layer.properties.rotation, 15)
        self.assertEqual(border_layer.embroidery_params.fill_method, "contour_fill")
        self.assertAlmostEqual(border_layer.embroidery_params.row_spacing_mm, 0.25, places=2)

        parts = list(border_layer.partitions.values())
        self.assertEqual(len(parts), 2)
        self.assertEqual((parts[0].color or "").lower(), "#eeeeee")
        self.assertTrue(parts[0].stop_after)
        self.assertEqual((parts[1].color or "").lower(), "#000000")
        self.assertFalse(parts[1].stop_after)


class TestExportAllFormatsBundle(unittest.TestCase):
    """Tests for Export All Formats (.zip and folder) bundling."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _build_sample_plan(self) -> StitchPlan:
        img = QImage(4, 4, QImage.Format.Format_ARGB32)
        img.fill(QColor("#e63946"))
        layer = ImageLayer(img)
        layer.properties = LayerProperties(
            name="Badge", position=(10.0, 10.0), pixel_size=(3.0, 3.0)
        )
        layer.create_partitions(QColor(0, 0, 0, 0))
        return StitchPlanner().plan_project([layer], (5.0, 7.0))

    def test_export_zip_bundle_includes_all_machine_formats_preview_pdf_and_readme(self) -> None:
        plan = self._build_sample_plan()
        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = Path(tmpdir) / "hero_pack.zip"
            result = export_all_formats_bundle(
                plan=plan,
                output_path=zip_path,
                design_name="Hero Pack",
                preview_png_bytes=b"\x89PNG\r\n\x1a\nfake",
                report_pdf_bytes=b"%PDF-1.4\nfake",
            )
            self.assertTrue(zip_path.exists())
            self.assertEqual(set(result.written_formats), set(DEFAULT_BUNDLE_FORMATS))
            self.assertEqual(result.skipped_formats, ())

            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("hero_pack/README.txt", names)
                self.assertIn("hero_pack/hero_pack_preview.png", names)
                self.assertIn("hero_pack/hero_pack_report.pdf", names)
                for ext in DEFAULT_BUNDLE_FORMATS:
                    self.assertIn(f"hero_pack/hero_pack.{ext}", names)
                readme = zf.read("hero_pack/README.txt").decode("utf-8")
                self.assertIn("Hero Pack", readme)
                self.assertIn(".pes", readme)

    def test_export_folder_bundle_and_empty_plan_guard(self) -> None:
        plan = self._build_sample_plan()
        with tempfile.TemporaryDirectory() as tmpdir:
            folder_path = Path(tmpdir) / "hero_folder"
            result = export_all_formats_bundle(
                plan=plan,
                output_path=folder_path,
                design_name="Hero",
                formats=("pes", "dst"),
            )
            self.assertTrue((folder_path / "Hero.pes").exists())
            self.assertTrue((folder_path / "Hero.dst").exists())
            self.assertTrue((folder_path / "README.txt").exists())
            self.assertEqual(result.written_formats, ("pes", "dst"))

            readme = build_bundle_readme("Hero", plan, ("pes", "dst"), (("pec", "test skip"),))
            self.assertIn("Skipped Formats", readme)
            self.assertIn("test skip", readme)

        empty_plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[])
        with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(EmptyStitchPlanError):
            export_all_formats_bundle(empty_plan, Path(tmpdir) / "empty.zip")


if __name__ == "__main__":
    unittest.main()
