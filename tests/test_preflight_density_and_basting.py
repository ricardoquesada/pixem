# Pixem
# Copyright 2026 - Ricardo Quesada

"""Unit tests for pure-Python fabric presets, density heatmap, pre-flight checks, and basting box.

Covers fabric presets, Brother physical thread kits, basting box planning and
export, sparse thread density estimation, and pre-flight hazard checks.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from embroidery import (
    BASTING_BOX_LAYER_UUID,
    CUSTOM_FABRIC_PRESET_ID,
    FABRIC_PRESETS,
    BastingBoxConfig,
    CheckLimits,
    ColorBlock,
    EmbroideryExporter,
    FillParams,
    FixAction,
    IssueKind,
    IssueSeverity,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchPlanner,
    StitchRun,
    ThreadDensityGrid,
    ThreadMatcher,
    ThreadSpec,
    apply_fabric_preset,
    build_basting_box_block,
    compute_basting_box_rect_mm,
    get_fabric_preset,
    get_thread_palette,
    match_fabric_preset,
    run_preflight_checks,
)


def _make_thread(hex_color: str = "#ed171f", name: str = "Red") -> ThreadSpec:
    r = int(hex_color[1:3], 16)
    g = int(hex_color[3:5], 16)
    b = int(hex_color[5:7], 16)
    return ThreadSpec(hex_color=hex_color, rgb=(r, g, b), name=name, catalog_number="800")


def _make_dense_grid_plan(
    *,
    width_mm: float = 10.0,
    height_mm: float = 10.0,
    spacing_mm: float = 0.25,
    passes: int = 6,
    hoop_mm: tuple[float, float] = (100.0, 100.0),
) -> StitchPlan:
    """Builds a synthetic grid plan with predictable thread density (passes / spacing)."""
    stitches: list[Stitch] = []
    origin_x = 20.0
    origin_y = 20.0
    for _ in range(passes):
        y = 0.0
        row = 0
        while y <= height_mm + 1e-6:
            if row % 2 == 0:
                xs = [origin_x + x for x in range(0, int(width_mm) + 1, 2)]
            else:
                xs = [origin_x + x for x in range(int(width_mm), -1, -2)]
            for x_val in xs:
                stitches.append(Stitch(x_val, origin_y + y, StitchCommand.STITCH))
            y += spacing_mm
            row += 1
    block = ColorBlock(
        color_hex="#ed171f",
        thread=_make_thread(),
        runs=[StitchRun(stitches=stitches)],
        layer_uuid="layer-1",
    )
    return StitchPlan(hoop_size_mm=hoop_mm, blocks=[block])


class TestFabricPresets(unittest.TestCase):
    def test_all_eight_presets_apply_and_roundtrip_match(self):
        self.assertEqual(len(FABRIC_PRESETS), 8)
        base = FillParams(
            fill_method="auto_fill",
            odd_pixel_angle_degrees=30,
            even_pixel_angle_degrees=120,
            max_stitch_length_mm=7.5,
        )
        for preset in FABRIC_PRESETS:
            with self.subTest(preset_id=preset.preset_id):
                self.assertIs(get_fabric_preset(preset.preset_id), preset)
                applied = apply_fabric_preset(base, preset.preset_id)
                self.assertEqual(applied.row_spacing_mm, preset.row_spacing_mm)
                self.assertEqual(applied.pull_compensation_mm, preset.pull_compensation_mm)
                self.assertEqual(applied.fill_underlay, preset.fill_underlay)
                # Unrelated parameters stay untouched.
                self.assertEqual(applied.fill_method, "auto_fill")
                self.assertEqual(applied.odd_pixel_angle_degrees, 30)
                self.assertEqual(applied.even_pixel_angle_degrees, 120)
                self.assertEqual(applied.max_stitch_length_mm, 7.5)
                self.assertEqual(match_fabric_preset(applied), preset.preset_id)

    def test_cross_stitch_is_untouched_by_fabric_preset(self):
        cross = FillParams(
            fill_method="cross_stitch", row_spacing_mm=0.35, pull_compensation_mm=0.0
        )
        applied = apply_fabric_preset(cross, "knit")
        self.assertEqual(applied, cross)
        self.assertEqual(match_fabric_preset(cross), CUSTOM_FABRIC_PRESET_ID)

    def test_custom_or_unknown_preset_is_noop(self):
        base = FillParams(row_spacing_mm=0.52, pull_compensation_mm=0.11)
        self.assertEqual(apply_fabric_preset(base, "custom"), base)
        self.assertEqual(apply_fabric_preset(base, "nonexistent"), base)
        self.assertEqual(match_fabric_preset(base), CUSTOM_FABRIC_PRESET_ID)


class TestBrotherThreadKits(unittest.TestCase):
    def test_brother_kits_derive_exact_specs_from_brother_embroidery(self):
        full = get_thread_palette("brother_embroidery")
        full_by_code = {spec.catalog_number: spec for spec in full.threads}

        for kit_id, expected_len in (
            ("brother_kit_12", 12),
            ("brother_kit_22", 22),
            ("brother_kit_40", 40),
        ):
            with self.subTest(kit_id=kit_id):
                kit = get_thread_palette(kit_id)
                self.assertTrue(kit.is_builtin)
                self.assertEqual(len(kit.threads), expected_len)
                for spec in kit.threads:
                    self.assertIn(spec.catalog_number, full_by_code)
                    self.assertEqual(spec.hex_color, full_by_code[spec.catalog_number].hex_color)
                    self.assertEqual(spec.name, full_by_code[spec.catalog_number].name)

                matcher = ThreadMatcher.from_palette(kit_id)
                matched = matcher.match("#ff0000")
                self.assertIn(matched, kit.threads)


class TestBastingBox(unittest.TestCase):
    def test_basting_rect_expands_and_clamps_inside_hoop(self):
        rect = compute_basting_box_rect_mm((10.0, 10.0, 30.0, 30.0), (100.0, 100.0), margin_mm=5.0)
        self.assertEqual(rect, (5.0, 5.0, 35.0, 35.0))

        clamped = compute_basting_box_rect_mm((1.0, 2.0, 99.0, 98.0), (100.0, 100.0), margin_mm=5.0)
        self.assertEqual(clamped, (0.0, 0.0, 100.0, 100.0))

    def test_basting_block_prepended_and_never_coalesced_even_with_same_color(self):
        matcher = ThreadMatcher()
        config = BastingBoxConfig(
            enabled=True, margin_mm=5.0, stitch_length_mm=6.0, color_hex="#ed171f"
        )
        basting_block, warning = build_basting_box_block(
            (20.0, 20.0, 40.0, 40.0), (100.0, 100.0), config, matcher
        )
        self.assertIsNone(warning)
        self.assertIsNotNone(basting_block)
        assert basting_block is not None
        self.assertTrue(basting_block.is_basting)
        self.assertEqual(basting_block.layer_uuid, BASTING_BOX_LAYER_UUID)
        self.assertGreater(basting_block.needle_stitch_count, 10)

        design_block = ColorBlock(
            color_hex="#ed171f",
            thread=_make_thread("#ed171f"),
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(25.0, 25.0, StitchCommand.STITCH),
                        Stitch(35.0, 25.0, StitchCommand.STITCH),
                    ]
                )
            ],
            layer_uuid="layer-1",
        )
        plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[basting_block, design_block])
        coalesced = plan.coalesced_export_blocks()
        # Same color must still remain two separate color blocks so the machine pauses after basting.
        self.assertEqual(len(coalesced), 2)
        self.assertTrue(coalesced[0].is_basting)
        self.assertFalse(coalesced[1].is_basting)
        # design_bounds_mm excludes the outer basting perimeter.
        self.assertEqual(plan.design_bounds_mm, (25.0, 25.0, 35.0, 25.0))

        with tempfile.TemporaryDirectory() as tmpdir:
            out_pes = Path(tmpdir) / "basting_test.pes"
            EmbroideryExporter().export(plan=plan, filepath=out_pes, design_name="BastingTest")
            self.assertTrue(out_pes.is_file())
            self.assertGreater(out_pes.stat().st_size, 0)


class TestThreadDensityGridAndPreFlightChecks(unittest.TestCase):
    def test_density_grid_detects_pileup_and_excludes_basting(self):
        # 6 passes at 0.25 mm spacing ~= 24 mm of thread per mm² inside the interior.
        plan = _make_dense_grid_plan(spacing_mm=0.25, passes=6)
        grid = ThreadDensityGrid.from_plan(plan)
        self.assertGreater(grid.peak_mm_per_mm2, 20.0)
        self.assertIsNotNone(grid.peak_pos_mm)
        clusters = grid.clusters_over(20.0)
        self.assertGreaterEqual(len(clusters), 1)

        report = run_preflight_checks(plan, density=grid)
        density_issues = [i for i in report.issues if i.kind == IssueKind.HIGH_DENSITY]
        self.assertEqual(len(density_issues), 1)
        self.assertEqual(density_issues[0].fix_action, FixAction.SHOW_DENSITY_MAP)
        self.assertGreaterEqual(len(density_issues[0].spots), 1)

    def test_hoop_overflow_and_margin_checks(self):
        overflow_block = ColorBlock(
            color_hex="#000000",
            thread=_make_thread("#000000", "Black"),
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(-5.0, 10.0, StitchCommand.STITCH),
                        Stitch(20.0, 10.0, StitchCommand.STITCH),
                    ]
                )
            ],
            layer_uuid="layer-overflow",
        )
        overflow_plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[overflow_block])
        report = run_preflight_checks(overflow_plan)
        self.assertEqual(report.error_count, 1)
        hoop_err = report.issues[0]
        self.assertEqual(hoop_err.kind, IssueKind.EXCEEDS_HOOP)
        self.assertEqual(hoop_err.severity, IssueSeverity.ERROR)
        self.assertEqual(hoop_err.fix_action, FixAction.CENTER_IN_HOOP)

        tight_block = ColorBlock(
            color_hex="#000000",
            thread=_make_thread("#000000", "Black"),
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(1.0, 50.0, StitchCommand.STITCH),
                        Stitch(15.0, 50.0, StitchCommand.STITCH),
                    ]
                )
            ],
            layer_uuid="layer-tight",
        )
        tight_plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[tight_block])
        tight_report = run_preflight_checks(tight_plan)
        margin_issues = [i for i in tight_report.issues if i.kind == IssueKind.HOOP_MARGIN]
        self.assertEqual(len(margin_issues), 1)
        self.assertEqual(margin_issues[0].severity, IssueSeverity.WARNING)

    def test_long_stitch_short_stitch_and_short_trimmed_run_checks(self):
        # Run 1 has a 15 mm snagging stitch AND an interior 0.12 mm micro-stitch (away from lock ends).
        run1 = StitchRun(
            stitches=[
                Stitch(10.0, 10.0, StitchCommand.STITCH),
                Stitch(12.0, 10.0, StitchCommand.STITCH),
                Stitch(14.0, 10.0, StitchCommand.STITCH),
                Stitch(16.0, 10.0, StitchCommand.STITCH),
                Stitch(16.12, 10.0, StitchCommand.STITCH),  # interior micro-stitch (< 0.3 mm)
                Stitch(31.12, 10.0, StitchCommand.STITCH),  # long stitch (15.0 mm > 12.1 mm)
                Stitch(33.12, 10.0, StitchCommand.STITCH),
                Stitch(35.12, 10.0, StitchCommand.STITCH),
                Stitch(37.12, 10.0, StitchCommand.STITCH),
            ]
        )
        # Run 2 is trimmed before and only 2 stitches / 1.0 mm long -> trimmer jam warning.
        run2 = StitchRun(
            stitches=[
                Stitch(50.0, 50.0, StitchCommand.STITCH),
                Stitch(51.0, 50.0, StitchCommand.STITCH),
            ],
            trim_before=True,
        )
        block = ColorBlock(
            color_hex="#0a55a3",
            thread=_make_thread("#0a55a3", "Blue"),
            runs=[run1, run2],
            layer_uuid="layer-checks",
        )
        plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[block])
        report = run_preflight_checks(plan, limits=CheckLimits())
        kinds = {issue.kind: issue for issue in report.issues}

        self.assertIn(IssueKind.STITCH_TOO_LONG, kinds)
        self.assertEqual(
            kinds[IssueKind.STITCH_TOO_LONG].fix_action, FixAction.CAP_MAX_STITCH_LENGTH
        )
        self.assertIn("layer-checks", kinds[IssueKind.STITCH_TOO_LONG].layer_uuids)

        self.assertIn(IssueKind.SHORT_TRIM_SEGMENT, kinds)
        self.assertEqual(
            kinds[IssueKind.SHORT_TRIM_SEGMENT].fix_action, FixAction.INCREASE_MIN_JUMP
        )

        self.assertIn(IssueKind.STITCH_TOO_SHORT, kinds)
        self.assertEqual(kinds[IssueKind.STITCH_TOO_SHORT].severity, IssueSeverity.NOTE)

    def test_planner_prepends_basting_box_when_enabled(self):
        # Verify StitchPlanner.plan_project integrates basting box cleanly.
        from PySide6.QtGui import QColor, QImage

        from layer import ImageLayer

        img = QImage(4, 4, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ed171f"))
        layer = ImageLayer(img)
        layer.properties.position = (20.0, 20.0)
        layer.create_partitions()

        plan = StitchPlanner().plan_project(
            [layer],
            (4.0, 4.0),
            basting_box=BastingBoxConfig(enabled=True, margin_mm=5.0, stitch_length_mm=6.0),
        )
        self.assertGreaterEqual(len(plan.blocks), 2)
        self.assertTrue(plan.blocks[0].is_basting)
        self.assertEqual(plan.blocks[0].layer_uuid, BASTING_BOX_LAYER_UUID)


if __name__ == "__main__":
    unittest.main()
