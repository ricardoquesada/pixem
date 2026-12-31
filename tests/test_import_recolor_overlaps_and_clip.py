# Pixem
# Copyright 2026 - Ricardo Quesada

"""Unit tests for image import prep, OKLCH recoloring, overlap removal, clipping, and swatches."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from embroidery import (
    FILL_METHOD_SWATCH_LABELS,
    RECOLOR_PRESETS,
    ColorBlock,
    EmbroideryExporter,
    FillParams,
    NeutralKind,
    PreserveNeutrals,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchPlanner,
    StitchRun,
    SwatchParameter,
    SwatchSpec,
    ThreadSpec,
    build_swatch_cells,
    classify_neutral,
    clip_stitch_plan_to_rect,
    compute_recolor_mapping,
    shuffled_hue_shift_deg,
)
from image_prep import (
    ImagePrepOptions,
    despeckle_image,
    detect_integer_pixel_scale,
    downscale_pixel_art,
    knockout_fabric_color,
    preprocess_import_image,
    quantize_image_colors,
)
from layer import EmbroideryParameters, ImageLayer, LayerProperties


def _make_upscaled_sprite(scale: int = 4) -> QImage:
    """Creates a 4x4 pixel-art sprite upscaled by ``scale``."""
    base = [
        ["#00000000", "#ff0000", "#ff0000", "#00000000"],
        ["#ff0000", "#00ff00", "#0000ff", "#ff0000"],
        ["#ff0000", "#0000ff", "#00ff00", "#ff0000"],
        ["#00000000", "#ff0000", "#ff0000", "#00000000"],
    ]
    img = QImage(4 * scale, 4 * scale, QImage.Format.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    for y, row in enumerate(base):
        for x, hex_col in enumerate(row):
            col = QColor(hex_col)
            for dy in range(scale):
                for dx in range(scale):
                    img.setPixelColor(x * scale + dx, y * scale + dy, col)
    return img


class TestImagePrep(unittest.TestCase):
    """Tests for pixel-art image import preparation helpers."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_detect_integer_pixel_scale_and_downscale(self) -> None:
        upscaled = _make_upscaled_sprite(scale=4)
        self.assertEqual(detect_integer_pixel_scale(upscaled), 4)

        native = downscale_pixel_art(upscaled, 4)
        self.assertEqual((native.width(), native.height()), (4, 4))
        self.assertEqual(native.pixelColor(0, 0).alpha(), 0)
        self.assertEqual(native.pixelColor(1, 0).name().lower(), "#ff0000")
        self.assertEqual(native.pixelColor(1, 1).name().lower(), "#00ff00")
        self.assertEqual(detect_integer_pixel_scale(native), 1)

    def test_knockout_fabric_color_removes_background_within_tolerance(self) -> None:
        img = QImage(4, 2, QImage.Format.Format_ARGB32)
        img.fill(QColor(250, 250, 250, 255))
        img.setPixelColor(1, 0, QColor(245, 248, 250, 255))
        img.setPixelColor(2, 1, QColor(20, 40, 200, 255))

        out = knockout_fabric_color(img, (255, 255, 255), tolerance=20)
        self.assertEqual(out.pixelColor(0, 0).alpha(), 0)
        self.assertEqual(out.pixelColor(1, 0).alpha(), 0)
        self.assertEqual(out.pixelColor(2, 1).alpha(), 255)

    def test_quantize_image_colors_reduces_palette_and_snaps(self) -> None:
        img = QImage(16, 2, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        for x in range(16):
            img.setPixelColor(x, 0, QColor(240 - x * 2, 20 + x, 20, 255))
            img.setPixelColor(x, 1, QColor(20, 20 + x, 240 - x * 2, 255))

        reduced = quantize_image_colors(img, max_colors=2, snap_palette_id="brother_embroidery")
        unique_colors = {
            reduced.pixelColor(x, y).name().lower()
            for y in range(2)
            for x in range(16)
            if reduced.pixelColor(x, y).alpha() == 255
        }
        self.assertLessEqual(len(unique_colors), 2)
        self.assertGreaterEqual(len(unique_colors), 1)

    def test_despeckle_removes_isolated_speck_and_keeps_block(self) -> None:
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        # 2-pixel green speck inside red block -> absorbed into red when max_speck_pixels=4
        img.setPixelColor(3, 3, QColor("#00ff00"))
        img.setPixelColor(4, 3, QColor("#00ff00"))

        cleaned = despeckle_image(img, max_speck_pixels=4)
        self.assertEqual(cleaned.pixelColor(3, 3).name().lower(), "#ff0000")
        self.assertEqual(cleaned.pixelColor(4, 3).name().lower(), "#ff0000")

    def test_preprocess_import_image_full_pipeline(self) -> None:
        img = _make_upscaled_sprite(scale=2)
        opts = ImagePrepOptions(
            crop_to_content=True,
            downscale_factor=2,
            max_colors=3,
            ignore_specks=1,
        )
        out = preprocess_import_image(img, opts)
        self.assertEqual((out.width(), out.height()), (4, 4))


class TestRecolorEngine(unittest.TestCase):
    """Tests for OKLCH recolor presets, neutral preservation, and chart snapping."""

    def test_classify_neutral_identifies_white_black_gray_and_chromatic(self) -> None:
        self.assertEqual(classify_neutral("#ffffff"), NeutralKind.WHITE)
        self.assertEqual(classify_neutral("#050505"), NeutralKind.BLACK)
        self.assertEqual(classify_neutral("#808080"), NeutralKind.GRAY)
        self.assertIsNone(classify_neutral("#e63946"))

    def test_preserve_neutrals_and_hue_shift(self) -> None:
        colors = ["#ffffff", "#000000", "#808080", "#e63946"]
        mapping = compute_recolor_mapping(
            colors,
            hue_shift_deg=180.0,
            preserve=PreserveNeutrals(white=True, black=True, grays=True),
        )
        self.assertEqual(mapping["#ffffff"], "#ffffff")
        self.assertEqual(mapping["#000000"], "#000000")
        self.assertEqual(mapping["#808080"], "#808080")
        self.assertNotEqual(mapping["#e63946"], "#e63946")

    def test_all_ten_presets_and_retro_palettes(self) -> None:
        self.assertEqual(len(RECOLOR_PRESETS), 10)
        sample_colors = ["#ff0000", "#00ff00", "#0000ff", "#ffff00"]
        for preset in RECOLOR_PRESETS:
            mapping = compute_recolor_mapping(sample_colors, preset_id=preset.preset_id)
            self.assertEqual(set(mapping.keys()), set(sample_colors))
            if preset.fixed_palette:
                allowed = {c.lower() for c in preset.fixed_palette}
                for mapped in mapping.values():
                    self.assertIn(mapped.lower(), allowed)

    def test_shuffle_is_deterministic_and_limit_to_chart_snaps(self) -> None:
        deg1 = shuffled_hue_shift_deg(seed=42)
        deg2 = shuffled_hue_shift_deg(seed=42)
        self.assertEqual(deg1, deg2)

        mapping = compute_recolor_mapping(
            ["#ff1234"],
            hue_shift_deg=60.0,
            limit_palette_id="brother_embroidery",
        )
        self.assertTrue(mapping["#ff1234"].startswith("#"))
        self.assertEqual(len(mapping["#ff1234"]), 7)


class TestOverlapRemoval(unittest.TestCase):
    """Tests for cross-layer hidden overlap removal with bleed margin."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_remove_overlaps_suppresses_covered_lower_stitches(self) -> None:
        # Bottom layer: 8x8 red square @ 2.5mm/px = 20x20mm at (10, 10)
        bot_img = QImage(8, 8, QImage.Format.Format_ARGB32)
        bot_img.fill(QColor("#ff0000"))
        bottom = ImageLayer(bot_img)
        bottom.properties = LayerProperties(
            name="Bottom", position=(10.0, 10.0), pixel_size=(2.5, 2.5)
        )
        bottom.embroidery_params = EmbroideryParameters(
            fill_method="auto_fill", row_spacing_mm=0.4, fill_underlay=False
        )
        bottom.create_partitions(QColor(0, 0, 0, 0))

        # Top layer: 4x4 blue square @ 2.5mm/px = 10x10mm centered inside bottom at (15, 15)
        top_img = QImage(4, 4, QImage.Format.Format_ARGB32)
        top_img.fill(QColor("#0000ff"))
        top = ImageLayer(top_img)
        top.properties = LayerProperties(name="Top", position=(15.0, 15.0), pixel_size=(2.5, 2.5))
        top.embroidery_params = EmbroideryParameters(
            fill_method="auto_fill", row_spacing_mm=0.4, fill_underlay=False
        )
        top.create_partitions(QColor(0, 0, 0, 0))

        planner = StitchPlanner()
        plan_full = planner.plan_project([bottom, top], (100.0, 100.0), remove_overlaps=False)
        plan_trimmed = planner.plan_project(
            [bottom, top], (100.0, 100.0), remove_overlaps=True, remove_overlaps_bleed_mm=0.5
        )

        bot_full = sum(len(r.stitches) for r in plan_full.blocks[0].runs)
        bot_trimmed = sum(len(r.stitches) for r in plan_trimmed.blocks[0].runs)
        top_full = sum(len(r.stitches) for r in plan_full.blocks[1].runs)
        top_trimmed = sum(len(r.stitches) for r in plan_trimmed.blocks[1].runs)

        self.assertLess(bot_trimmed, bot_full)
        self.assertEqual(top_trimmed, top_full)
        # Verify stitches strictly deep inside the top layer's interior [16.5..23.5] were removed.
        deep_interior = [
            st
            for r in plan_trimmed.blocks[0].runs
            for st in r.stitches
            if 16.5 <= st.x_mm <= 23.5 and 16.5 <= st.y_mm <= 23.5
        ]
        self.assertEqual(deep_interior, [])


class TestClipAndSwatchesAndStops(unittest.TestCase):
    """Tests for Export Test Area clipping, Test Swatches layout, and STOP export."""

    def test_clip_stitch_plan_clips_bounds_and_skips_basting(self) -> None:
        thread = ThreadSpec(name="Red", hex_color="#ff0000", rgb=(255, 0, 0))
        basting_block = ColorBlock(
            color_hex="#cccccc",
            thread=ThreadSpec(name="Basting", hex_color="#cccccc", rgb=(204, 204, 204)),
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(0.0, 0.0, StitchCommand.STITCH),
                        Stitch(50.0, 0.0, StitchCommand.STITCH),
                    ]
                )
            ],
            is_basting=True,
        )
        # Zigzag line entering and leaving [10..20] twice
        main_block = ColorBlock(
            color_hex="#ff0000",
            thread=thread,
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(0.0, 15.0, StitchCommand.STITCH),
                        Stitch(25.0, 15.0, StitchCommand.STITCH),
                        Stitch(25.0, 18.0, StitchCommand.STITCH),
                        Stitch(0.0, 18.0, StitchCommand.STITCH),
                    ]
                )
            ],
        )
        plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[basting_block, main_block])
        clipped = clip_stitch_plan_to_rect(plan, (10.0, 10.0, 20.0, 20.0))

        self.assertEqual(len(clipped.blocks), 1)
        self.assertFalse(clipped.blocks[0].is_basting)
        self.assertEqual(len(clipped.blocks[0].runs), 2)
        self.assertTrue(clipped.blocks[0].runs[1].trim_before)
        for run in clipped.blocks[0].runs:
            for st in run.stitches:
                self.assertGreaterEqual(st.x_mm, 9.99)
                self.assertLessEqual(st.x_mm, 20.01)
                self.assertGreaterEqual(st.y_mm, 9.99)
                self.assertLessEqual(st.y_mm, 20.01)

    def test_build_swatch_cells_for_all_parameters(self) -> None:
        base = FillParams()
        cells_rs, sheet_rs = build_swatch_cells(
            base,
            (15.0, 15.0),
            (100.0, 100.0),
            SwatchSpec(
                parameter=SwatchParameter.ROW_SPACING,
                start_value=0.25,
                end_value=0.55,
                steps=4,
                columns=2,
            ),
        )
        self.assertEqual(len(cells_rs), 4)
        self.assertEqual([c.label for c in cells_rs], ["0.25", "0.35", "0.45", "0.55"])
        self.assertGreater(sheet_rs[0], 30.0)

        cells_pull, _ = build_swatch_cells(
            base,
            (15.0, 15.0),
            (100.0, 100.0),
            SwatchSpec(
                parameter=SwatchParameter.PULL_COMPENSATION,
                start_value=0.0,
                end_value=0.6,
                steps=3,
            ),
        )
        self.assertEqual([c.params.pull_compensation_mm for c in cells_pull], [0.0, 0.3, 0.6])

        cells_fill, _ = build_swatch_cells(
            base,
            (15.0, 15.0),
            (100.0, 100.0),
            SwatchSpec(parameter=SwatchParameter.FILL_METHOD),
        )
        self.assertEqual(len(cells_fill), len(FILL_METHOD_SWATCH_LABELS))
        self.assertEqual(
            [c.params.fill_method for c in cells_fill],
            [m for m, _ in FILL_METHOD_SWATCH_LABELS],
        )

    def test_stop_after_prevents_coalescing_and_emits_pystitch_stop(self) -> None:
        thread = ThreadSpec(name="Red", hex_color="#ff0000", rgb=(255, 0, 0))
        b1 = ColorBlock(
            color_hex="#ff0000",
            thread=thread,
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(10.0, 10.0, StitchCommand.STITCH),
                        Stitch(15.0, 10.0, StitchCommand.STITCH),
                    ]
                )
            ],
            stop_after=True,
        )
        b2 = ColorBlock(
            color_hex="#ff0000",
            thread=thread,
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(15.0, 12.0, StitchCommand.STITCH),
                        Stitch(20.0, 12.0, StitchCommand.STITCH),
                    ]
                )
            ],
            stop_after=False,
        )
        plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[b1, b2])
        self.assertEqual(len(plan.coalesced_export_blocks()), 2)

        exporter = EmbroideryExporter()
        snapped = exporter.resolve_export_blocks(plan, snap_to_pec=True)
        self.assertEqual(len(snapped), 2)
        self.assertTrue(snapped[0].stop_after)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "stop_test.dst")
            exporter.export(plan, out_path, snap_to_pec=True)
            self.assertTrue(os.path.exists(out_path))
            self.assertGreater(os.path.getsize(out_path), 0)


if __name__ == "__main__":
    unittest.main()
