# Pixem
# Copyright 2025 - Ricardo Quesada

import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import embroidery
import embroidery.exporter as exporter_mod
import embroidery.model as model_mod
import embroidery.report as report_mod
from embroidery import (
    PAPER_SIZES_MM,
    ColorBlock,
    ColorBlockStats,
    EmbroideryExporter,
    EmbroideryExportError,
    EmbroideryReportData,
    EmptyStitchPlanError,
    ReportBlockEntry,
    ReportEstimationConfig,
    ReportOptions,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchRun,
    TemplateTile,
    build_report_data,
    compute_block_stats,
    compute_color_sequence_page_ranges,
    compute_template_bounds_mm,
    compute_template_tiles,
    format_duration_hms,
    resolve_hoop_rect_mm,
    resolve_origin_mm,
)
from embroidery.exporter import (
    SUPPORTED_EXTENSIONS,
    _resolve_origin_mm,
    _validate_output_path,
    validate_output_path,
)
from embroidery.threads import ThreadMatcher


class TestEmbroideryReportDomain(unittest.TestCase):
    """Pure-Python unit tests (ER-01..ER-14) for embroidery report telemetry and tiling."""

    def setUp(self) -> None:
        self.matcher = ThreadMatcher()

    def _thread(self, hex_color: str, *, preserve: bool = True):
        return self.matcher.match(hex_color, preserve_color=preserve)

    def test_er01_qt_free_domain_boundary(self) -> None:
        """ER-01: Importing embroidery.model and embroidery.report loads zero PySide6 modules."""
        src_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../src"))
        code = (
            "import sys; "
            f"sys.path.insert(0, {src_dir!r}); "
            "import embroidery.model, embroidery.report; "
            "qt = [m for m in sys.modules if m == 'PySide6' or m.startswith('PySide6.')]; "
            "assert not qt, f'Unexpected Qt modules: {qt}'"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_er02_compute_block_stats_trims_jumps_and_empty_blocks(self) -> None:
        """ER-02: compute_block_stats handles empty runs, trim_before, JUMP/TRIM, and 0-stitch blocks."""
        t_red = self._thread("#FF0000")
        block = ColorBlock(
            color_hex="#ff0000",
            thread=t_red,
            runs=[
                # (a) Empty leading run must not consume non_empty_idx == 0.
                StitchRun(stitches=[], trim_before=True),
                # (b) First non-empty run with trim_before=True must NOT increment trims.
                StitchRun(
                    stitches=[
                        Stitch(0.0, 0.0),
                        Stitch(3.0, 4.0),  # +5.0 mm
                    ],
                    trim_before=True,
                ),
                # (c) Second non-empty run with trim_before=True increments trims and resets prev_pos.
                StitchRun(
                    stitches=[
                        Stitch(10.0, 10.0),
                        Stitch(13.0, 10.0),  # +3.0 mm
                        # (d) Explicit JUMP resets prev_pos without adding jump distance.
                        Stitch(20.0, 20.0, StitchCommand.JUMP),
                        Stitch(20.0, 20.0),
                        Stitch(20.0, 22.0),  # +2.0 mm
                        # Explicit TRIM increments trims and resets prev_pos.
                        Stitch(20.0, 22.0, StitchCommand.TRIM),
                        Stitch(25.0, 22.0),
                        Stitch(25.0, 26.0),  # +4.0 mm
                    ],
                    trim_before=True,
                ),
            ],
        )

        stats = compute_block_stats(block)
        self.assertIsInstance(stats, ColorBlockStats)
        self.assertEqual(stats.needle_stitches, 8)
        self.assertEqual(stats.trims, 2)  # 1 from 2nd non-empty run trim_before + 1 explicit TRIM
        self.assertEqual(stats.jumps, 1)
        self.assertAlmostEqual(stats.thread_length_mm, 14.0, places=6)
        self.assertEqual(stats.bounds_mm, (0.0, 0.0, 25.0, 26.0))

        # (e) Zero-stitch block containing only JUMP and TRIM commands.
        zero_block = ColorBlock(
            color_hex="#00ff00",
            thread=self._thread("#00FF00"),
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(1.0, 2.0, StitchCommand.JUMP),
                        Stitch(3.0, 4.0, StitchCommand.TRIM),
                    ],
                    trim_before=False,
                )
            ],
        )
        zero_stats = compute_block_stats(zero_block)
        self.assertEqual(zero_stats.needle_stitches, 0)
        self.assertEqual(zero_stats.trims, 1)
        self.assertEqual(zero_stats.jumps, 1)
        self.assertEqual(zero_stats.thread_length_mm, 0.0)
        self.assertIsNone(zero_stats.bounds_mm)

    def test_er03_plan_accumulate_parity_and_zero_stitch_guard(self) -> None:
        """ER-03: StitchPlan.compute_stats() equals sum of compute_block_stats and guards None bounds."""
        t_red_upper = self._thread("#FF0000")
        t_red_lower = self._thread("#ff0000")
        t_blue = self._thread("#0000FF")

        jump_only_block = ColorBlock(
            color_hex="#123456",
            thread=self._thread("#123456"),
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(50.0, 50.0, StitchCommand.JUMP),
                        Stitch(60.0, 60.0, StitchCommand.TRIM),
                    ]
                )
            ],
        )
        block_a = ColorBlock(
            color_hex="#FF0000",
            thread=t_red_upper,
            runs=[StitchRun(stitches=[Stitch(10.0, 10.0), Stitch(15.0, 10.0)])],
            layer_uuid="layer-1",
        )
        block_b = ColorBlock(
            color_hex="#ff0000",
            thread=t_red_lower,
            runs=[StitchRun(stitches=[Stitch(20.0, 10.0), Stitch(20.0, 14.0)], trim_before=True)],
            layer_uuid="layer-2",
        )
        block_c = ColorBlock(
            color_hex="#0000FF",
            thread=t_blue,
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(5.0, 20.0),
                        Stitch(5.0, 23.0),
                        Stitch(8.0, 23.0, StitchCommand.JUMP),
                        Stitch(8.0, 25.0),
                    ]
                )
            ],
            layer_uuid="layer-2",
        )

        plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[block_a, jump_only_block, block_b, block_c],
        )
        cache_key_before = plan._stats_cache_key()
        blocks_len_before = len(plan.blocks)
        block_a_runs_before = list(block_a.runs)

        plan_stats = plan.compute_stats()
        coalesced = plan.coalesced_export_blocks()
        self.assertEqual(len(coalesced), 2)

        per_block = [compute_block_stats(b) for b in coalesced]
        self.assertEqual(plan_stats.total_stitches, sum(s.needle_stitches for s in per_block))
        self.assertEqual(plan_stats.total_trims, sum(s.trims for s in per_block))
        self.assertEqual(plan_stats.total_jumps, sum(s.jumps for s in per_block))
        self.assertAlmostEqual(
            plan_stats.total_thread_length_mm,
            sum(s.thread_length_mm for s in per_block),
            places=6,
        )

        non_none_bounds = [s.bounds_mm for s in per_block if s.bounds_mm is not None]
        expected_bounds = (
            min(b[0] for b in non_none_bounds),
            min(b[1] for b in non_none_bounds),
            max(b[2] for b in non_none_bounds),
            max(b[3] for b in non_none_bounds),
        )
        self.assertEqual(plan_stats.bounds_mm, expected_bounds)
        self.assertEqual(plan._stats_cache_key(), cache_key_before)
        self.assertEqual(len(plan.blocks), blocks_len_before)
        self.assertEqual(block_a.runs, block_a_runs_before)

        # Explicitly pass a zero-stitch block directly into _accumulate_block_stats.
        accum = plan._accumulate_block_stats([jump_only_block, block_c])
        self.assertEqual(accum[0], 3)
        self.assertEqual(accum[1], 1)
        self.assertEqual(accum[2], 2)
        self.assertIsNotNone(accum[4])

        # All-empty plan produces zero stats and None bounds without TypeError.
        empty_plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[jump_only_block])
        empty_stats = empty_plan.compute_stats()
        self.assertEqual(empty_stats.total_stitches, 0)
        self.assertIsNone(empty_stats.bounds_mm)
        self.assertFalse(empty_stats.exceeds_hoop)

    def test_er04_export_helper_promotion_and_path_validation(self) -> None:
        """ER-04: Public resolve_origin_mm / validate_output_path preserve aliases and validation."""
        self.assertIs(resolve_origin_mm, _resolve_origin_mm)
        self.assertIs(validate_output_path, _validate_output_path)

        plan = StitchPlan(hoop_size_mm=(120.0, 80.0))
        bounds = (10.0, 20.0, 50.0, 60.0)
        self.assertEqual(resolve_origin_mm(plan, "design_center", bounds), (30.0, 40.0))
        self.assertEqual(resolve_origin_mm(plan, "hoop_center", bounds), (60.0, 40.0))
        with self.assertRaisesRegex(EmbroideryExportError, r"Invalid origin_mode"):
            resolve_origin_mm(plan, "top_left", bounds)

        with tempfile.TemporaryDirectory() as tmpdir:
            # Default SUPPORTED_EXTENSIONS preserves exact test_ex06 regex.
            for bad_name in ("bad.svg", "no_ext", "bad\x00.pes", "   "):
                target = bad_name if bad_name == "   " else os.path.join(tmpdir, bad_name)
                with self.assertRaisesRegex(
                    EmbroideryExportError,
                    r"Unsupported embroidery format|non-empty valid file path",
                ):
                    validate_output_path(target, allowed_extensions=SUPPORTED_EXTENSIONS)

            # Custom allowed_extensions={"pdf"} accepts .pdf / .PDF and rejects everything else.
            pdf_lower, ext_lower = validate_output_path(
                os.path.join(tmpdir, "out.pdf"),
                allowed_extensions=frozenset({"pdf"}),
            )
            self.assertEqual(ext_lower, "pdf")
            self.assertEqual(pdf_lower.name, "out.pdf")

            pdf_upper, ext_upper = validate_output_path(
                os.path.join(tmpdir, "OUT.PDF"),
                allowed_extensions=frozenset({"pdf"}),
            )
            self.assertEqual(ext_upper, "pdf")
            self.assertEqual(pdf_upper.name, "OUT.PDF")

            for bad_pdf in ("design.pes", "notes.txt", "no_extension", "", "bad\x00.pdf"):
                target = (
                    bad_pdf if bad_pdf in {"", "bad\x00.pdf"} else os.path.join(tmpdir, bad_pdf)
                )
                with self.assertRaisesRegex(
                    EmbroideryExportError,
                    r"Unsupported file format|non-empty valid file path|Invalid export path",
                ):
                    validate_output_path(target, allowed_extensions=frozenset({"pdf"}))

            with self.assertRaisesRegex(EmbroideryExportError, r"Parent directory does not exist"):
                validate_output_path(
                    os.path.join(tmpdir, "missing_dir", "out.pdf"),
                    allowed_extensions=frozenset({"pdf"}),
                )

            subdir = Path(tmpdir) / "dir.pdf"
            subdir.mkdir()
            with self.assertRaisesRegex(
                EmbroideryExportError, r"Export path points to a directory"
            ):
                validate_output_path(subdir, allowed_extensions=frozenset({"pdf"}))

            real_file = Path(tmpdir) / "real.pdf"
            real_file.write_bytes(b"%PDF-1.4")
            symlink_file = Path(tmpdir) / "link.pdf"
            try:
                os.symlink(real_file, symlink_file)
            except (OSError, NotImplementedError):
                symlink_file = None
            if symlink_file is not None:
                with self.assertRaisesRegex(EmbroideryExportError, "symbolic link"):
                    validate_output_path(symlink_file, allowed_extensions=frozenset({"pdf"}))

    def test_er05_build_report_data_validation_and_empty_guards(self) -> None:
        """ER-05: build_report_data rejects empty/jump-only plans and invalid option enums."""
        empty_plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[])
        with self.assertRaisesRegex(EmptyStitchPlanError, r"zero stitches"):
            build_report_data(empty_plan, ReportOptions())

        jump_only_plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=self._thread("#FF0000"),
                    runs=[StitchRun(stitches=[Stitch(1.0, 1.0, StitchCommand.JUMP)])],
                )
            ],
        )
        with self.assertRaisesRegex(EmptyStitchPlanError, r"zero stitches"):
            build_report_data(jump_only_plan, ReportOptions())

        valid_plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=self._thread("#FF0000"),
                    runs=[StitchRun(stitches=[Stitch(10.0, 10.0), Stitch(20.0, 10.0)])],
                )
            ],
        )
        for bad_opts in (
            ReportOptions(paper_size="legal"),
            ReportOptions(orientation="diagonal"),
            ReportOptions(origin_mode="top_left"),
            ReportOptions(render_style="wireframe"),
        ):
            with (
                self.subTest(bad_opts=bad_opts),
                self.assertRaisesRegex(
                    (ValueError, EmbroideryExportError),
                    r"Invalid (paper_size|orientation|origin_mode|render_style)",
                ),
            ):
                build_report_data(valid_plan, bad_opts)

    def test_er06_coalescing_parity_with_and_without_pec_snapping(self) -> None:
        """ER-06: build_report_data coalesces across layers identically for snap_to_pec False/True."""
        t_a1 = self._thread("#fe0000")
        t_a2 = self._thread("#fe0000")
        t_b = self._thread("#ff0101")
        t_c = self._thread("#123456")

        # Confirm #fe0000 and #ff0101 snap to the same Brother PEC color while #123456 stays distinct.
        pec_a = self.matcher.match("#fe0000", preserve_color=False).hex_color
        pec_b = self.matcher.match("#ff0101", preserve_color=False).hex_color
        self.assertEqual(pec_a, pec_b)

        plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#fe0000",
                    thread=t_a1,
                    runs=[StitchRun(stitches=[Stitch(0.0, 0.0), Stitch(5.0, 0.0)])],
                    layer_uuid="layer-1",
                ),
                ColorBlock(
                    color_hex="#fe0000",
                    thread=t_a2,
                    runs=[StitchRun(stitches=[Stitch(6.0, 0.0), Stitch(10.0, 0.0)])],
                    layer_uuid="layer-2",
                ),
                ColorBlock(
                    color_hex="#ff0101",
                    thread=t_b,
                    runs=[StitchRun(stitches=[Stitch(20.0, 0.0), Stitch(25.0, 0.0)])],
                    layer_uuid="layer-3",
                ),
                ColorBlock(
                    color_hex="#123456",
                    thread=t_c,
                    runs=[StitchRun(stitches=[Stitch(30.0, 0.0), Stitch(34.0, 0.0)])],
                    layer_uuid="layer-4",
                ),
            ],
        )

        exporter = EmbroideryExporter(self.matcher)
        raw_data = build_report_data(
            plan,
            ReportOptions(snap_to_pec=False),
            exporter=exporter,
            generated_date_iso="2026-12-06",
        )
        self.assertEqual(raw_data.color_stop_count, 3)
        self.assertEqual(raw_data.unique_color_count, 3)
        self.assertEqual([e.stop_number for e in raw_data.blocks], [1, 2, 3])
        self.assertEqual(
            [e.block.color_hex.lower() for e in raw_data.blocks],
            ["#fe0000", "#ff0101", "#123456"],
        )
        self.assertEqual(raw_data.blocks[0].stats.needle_stitches, 4)
        self.assertAlmostEqual(raw_data.blocks[0].stats.thread_length_mm, 10.0, places=6)

        pec_data = build_report_data(
            plan,
            ReportOptions(snap_to_pec=True),
            exporter=exporter,
            generated_date_iso="2026-12-06",
        )
        self.assertEqual(pec_data.color_stop_count, 2)
        self.assertEqual(pec_data.unique_color_count, 2)
        self.assertEqual([e.stop_number for e in pec_data.blocks], [1, 2])
        self.assertEqual(pec_data.blocks[0].stats.needle_stitches, 6)
        self.assertEqual(pec_data.blocks[1].stats.needle_stitches, 2)

    def test_er07_estimation_math_multipliers_warnings_and_origin(self) -> None:
        """ER-07: Verify thread multipliers, duration math, unique colors, warnings, and origin."""
        t_red = self._thread("#ff0000")
        t_blue = self._thread("#0000ff")
        plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=t_red,
                    runs=[
                        StitchRun(stitches=[Stitch(0.0, 0.0), Stitch(1000.0, 0.0)]),
                    ],
                ),
                ColorBlock(
                    color_hex="#0000ff",
                    thread=t_blue,
                    runs=[
                        StitchRun(stitches=[Stitch(10.0, 10.0), Stitch(10.0, 10.0)]),
                        StitchRun(
                            stitches=[Stitch(20.0, 10.0), Stitch(520.0, 10.0)],
                            trim_before=True,
                        ),
                    ],
                ),
                ColorBlock(
                    color_hex="#FF0000",
                    thread=t_red,
                    runs=[
                        StitchRun(stitches=[Stitch(0.0, 50.0), Stitch(500.0, 50.0)]),
                    ],
                ),
            ],
            warnings=["Custom structural warning"],
        )

        est = ReportEstimationConfig(
            machine_spm=600,
            trim_seconds=5.0,
            color_change_seconds=12.0,
            setup_seconds=30.0,
            upper_thread_factor=2.5,
            bobbin_thread_factor=1.25,
        )
        data_dc = build_report_data(
            plan,
            ReportOptions(origin_mode="design_center", estimation=est),
            generated_date_iso="2026-12-06",
        )

        self.assertEqual(data_dc.unique_color_count, 2)
        self.assertEqual(data_dc.color_stop_count, 3)
        self.assertEqual(data_dc.generated_date_iso, "2026-12-06")
        self.assertIn("Custom structural warning", data_dc.warnings)
        # Design extends to x=1000 mm inside 100 mm hoop, so hoop warning is also included.
        self.assertTrue(any("exceeds hoop" in w for w in data_dc.warnings))

        # Block 1: 2 stitches, 0 trims, 1000 mm -> upper 2.5 m, bobbin 1.25 m, 0.2 s
        b1 = data_dc.blocks[0]
        self.assertAlmostEqual(b1.estimated_upper_thread_m, 2.5, places=6)
        self.assertAlmostEqual(b1.estimated_bobbin_thread_m, 1.25, places=6)
        self.assertAlmostEqual(b1.estimated_duration_sec, (2 / 600) * 60.0 + 0 * 5.0, places=6)

        # Block 2: 4 stitches, 1 trim (from trim_before on 2nd run), 500 mm -> upper 1.25 m
        b2 = data_dc.blocks[1]
        self.assertEqual(b2.stats.trims, 1)
        self.assertAlmostEqual(b2.estimated_upper_thread_m, 1.25, places=6)
        self.assertAlmostEqual(b2.estimated_bobbin_thread_m, 0.625, places=6)
        self.assertAlmostEqual(b2.estimated_duration_sec, (4 / 600) * 60.0 + 1 * 5.0, places=6)

        expected_total_dur = sum(b.estimated_duration_sec for b in data_dc.blocks) + 2 * 12.0 + 30.0
        self.assertAlmostEqual(data_dc.total_duration_sec, expected_total_dur, places=6)
        self.assertAlmostEqual(data_dc.total_upper_thread_m, 5.0, places=6)
        self.assertAlmostEqual(data_dc.total_bobbin_thread_m, 2.5, places=6)
        self.assertEqual(data_dc.origin_mm, (500.0, 25.0))
        self.assertAlmostEqual(data_dc.design_width_mm, 1000.0, places=6)
        self.assertAlmostEqual(data_dc.design_height_mm, 50.0, places=6)

        data_hc = build_report_data(
            plan,
            ReportOptions(origin_mode="hoop_center", estimation=est),
            generated_date_iso="2026-12-06",
        )
        self.assertEqual(data_hc.origin_mm, (50.0, 50.0))

    def test_er08_compute_template_bounds_hoop_union_and_oob_padding(self) -> None:
        """ER-08: compute_template_bounds_mm handles origin-aligned hoop union and OOB designs."""
        t_red = self._thread("#ff0000")
        in_hoop_plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=t_red,
                    runs=[StitchRun(stitches=[Stitch(20.0, 30.0), Stitch(60.0, 70.0)])],
                )
            ],
        )
        # design_center: design [20, 30, 60, 70] has center (40, 50) -> hoop [-10, 0, 90, 100]
        in_dc_data = build_report_data(in_hoop_plan, ReportOptions(origin_mode="design_center"))
        self.assertEqual(
            compute_template_bounds_mm(in_dc_data, include_hoop=False, margin_mm=5.0),
            (15.0, 25.0, 65.0, 75.0),
        )
        self.assertEqual(
            compute_template_bounds_mm(in_dc_data, include_hoop=True, margin_mm=5.0),
            (-15.0, -5.0, 95.0, 105.0),
        )

        # hoop_center: keeps canvas hoop [0, 0, 100, 100]
        in_hc_data = build_report_data(in_hoop_plan, ReportOptions(origin_mode="hoop_center"))
        self.assertEqual(
            compute_template_bounds_mm(in_hc_data, include_hoop=True, margin_mm=5.0),
            (-5.0, -5.0, 105.0, 105.0),
        )

        oob_plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=t_red,
                    runs=[StitchRun(stitches=[Stitch(-15.0, -10.0), Stitch(120.0, 80.0)])],
                )
            ],
        )
        # design_center: design [-15, -10, 120, 80] center (52.5, 35) -> hoop [2.5, -15, 102.5, 85]
        oob_dc_data = build_report_data(oob_plan, ReportOptions(origin_mode="design_center"))
        self.assertEqual(
            compute_template_bounds_mm(oob_dc_data, include_hoop=False, margin_mm=5.0),
            (-20.0, -15.0, 125.0, 85.0),
        )
        self.assertEqual(
            compute_template_bounds_mm(oob_dc_data, include_hoop=True, margin_mm=5.0),
            (-20.0, -20.0, 125.0, 90.0),
        )

        # hoop_center: keeps canvas hoop [0, 0, 100, 100]
        oob_hc_data = build_report_data(oob_plan, ReportOptions(origin_mode="hoop_center"))
        self.assertEqual(
            compute_template_bounds_mm(oob_hc_data, include_hoop=True, margin_mm=5.0),
            (-20.0, -15.0, 125.0, 105.0),
        )

    def test_er08c_resolve_hoop_rect_and_multitile_grid_centering(self) -> None:
        """ER-08c: resolve_hoop_rect_mm aligns with origin_mode and multi-tile grids center."""
        t_red = self._thread("#ff0000")
        plan = StitchPlan(
            hoop_size_mm=(120.0, 160.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=t_red,
                    runs=[StitchRun(stitches=[Stitch(10.0, 10.0), Stitch(50.0, 50.0)])],
                )
            ],
        )
        dc_data = build_report_data(plan, ReportOptions(origin_mode="design_center"))
        self.assertEqual(dc_data.origin_mm, (30.0, 30.0))
        self.assertEqual(resolve_hoop_rect_mm(dc_data), (-30.0, -50.0, 90.0, 110.0))

        hc_data = build_report_data(plan, ReportOptions(origin_mode="hoop_center"))
        self.assertEqual(hc_data.origin_mm, (60.0, 80.0))
        self.assertEqual(resolve_hoop_rect_mm(hc_data), (0.0, 0.0, 120.0, 160.0))

        usable = (195.9, 228.4)
        cases = (
            # 2x1 portrait (tall hoop/design fitting horizontally)
            ((10.0, 20.0, 170.0, 280.0), True, (2, 1), False),
            # 1x2 landscape (wide design fitting vertically)
            ((10.0, 20.0, 250.0, 140.0), False, (1, 2), False),
            # 2x2 unrotated
            ((10.0, 20.0, 310.0, 320.0), False, (2, 2), False),
            # 2x2 rotated 90 deg CW
            ((10.0, 20.0, 420.0, 400.0), True, (2, 2), True),
        )
        for bounds, auto_rotate, expected_grid, expected_rot in cases:
            with self.subTest(bounds=bounds, auto_rotate=auto_rotate):
                tiles = compute_template_tiles(
                    bounds, usable, overlap_mm=10.0, auto_rotate=auto_rotate
                )
                self.assertEqual((tiles[0].total_rows, tiles[0].total_cols), expected_grid)
                self.assertEqual(tiles[0].rotated_90, expected_rot)

                cx = 0.5 * (bounds[0] + bounds[2])
                cy = 0.5 * (bounds[1] + bounds[3])
                grid_x0 = min(t.world_rect_mm[0] for t in tiles)
                grid_y0 = min(t.world_rect_mm[1] for t in tiles)
                grid_x1 = max(t.world_rect_mm[2] for t in tiles)
                grid_y1 = max(t.world_rect_mm[3] for t in tiles)

                self.assertAlmostEqual(0.5 * (grid_x0 + grid_x1), cx, places=6)
                self.assertAlmostEqual(0.5 * (grid_y0 + grid_y1), cy, places=6)
                self.assertLessEqual(grid_x0, bounds[0])
                self.assertLessEqual(grid_y0, bounds[1])
                self.assertGreaterEqual(grid_x1, bounds[2])
                self.assertGreaterEqual(grid_y1, bounds[3])

                if expected_grid[1] == 1:
                    for tile in tiles:
                        self.assertAlmostEqual(
                            0.5 * (tile.world_rect_mm[0] + tile.world_rect_mm[2]), cx, places=6
                        )
                if expected_grid[0] == 1:
                    for tile in tiles:
                        self.assertAlmostEqual(
                            0.5 * (tile.world_rect_mm[1] + tile.world_rect_mm[3]), cy, places=6
                        )

    def test_er08_offcenter_crest_hoop_center_includes_origin(self) -> None:
        """ER-08b: Off-center crest with hoop_center includes origin_mm when include_origin=True."""
        t_red = self._thread("#ff0000")
        crest_plan = StitchPlan(
            hoop_size_mm=(260.0, 160.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=t_red,
                    runs=[StitchRun(stitches=[Stitch(10.0, 10.0), Stitch(30.0, 30.0)])],
                )
            ],
        )
        crest_data = build_report_data(
            crest_plan,
            ReportOptions(origin_mode="hoop_center", include_hoop_in_template=False),
        )
        self.assertEqual(crest_data.origin_mm, (130.0, 80.0))
        self.assertEqual(
            compute_template_bounds_mm(crest_data, include_hoop=False, margin_mm=5.0),
            (5.0, 5.0, 35.0, 35.0),
        )
        self.assertEqual(
            compute_template_bounds_mm(
                crest_data, include_hoop=False, margin_mm=5.0, include_origin=True
            ),
            (5.0, 5.0, 135.0, 85.0),
        )

    def test_er09_single_tile_centering_and_boundary_epsilon(self) -> None:
        """ER-09: Single tiles center symmetrically; 1e-6 mm epsilon avoids boundary spill."""
        usable = (195.9, 228.4)

        # (a) 80 x 80 mm centered inside 195.9 x 228.4 mm
        tiles_a = compute_template_tiles((10.0, 20.0, 90.0, 100.0), usable, auto_rotate=True)
        self.assertEqual(len(tiles_a), 1)
        t_a = tiles_a[0]
        self.assertEqual((t_a.row, t_a.col, t_a.total_rows, t_a.total_cols), (0, 0, 1, 1))
        self.assertFalse(t_a.rotated_90)
        self.assertAlmostEqual(0.5 * (t_a.world_rect_mm[0] + t_a.world_rect_mm[2]), 50.0, places=6)
        self.assertAlmostEqual(0.5 * (t_a.world_rect_mm[1] + t_a.world_rect_mm[3]), 60.0, places=6)
        self.assertAlmostEqual(t_a.world_rect_mm[2] - t_a.world_rect_mm[0], 195.9, places=6)
        self.assertAlmostEqual(t_a.world_rect_mm[3] - t_a.world_rect_mm[1], 228.4, places=6)

        # (b) Exact boundary 195.9 x 228.4 mm
        tiles_b = compute_template_tiles((0.0, 0.0, 195.9, 228.4), usable, auto_rotate=True)
        self.assertEqual(len(tiles_b), 1)
        self.assertFalse(tiles_b[0].rotated_90)

        # (c) Boundary + 0.5e-6 mm within _TILE_EPS_MM = 1e-6
        tiles_c = compute_template_tiles(
            (0.0, 0.0, 195.9 + 0.5e-6, 228.4 + 0.5e-6), usable, auto_rotate=True
        )
        self.assertEqual(len(tiles_c), 1)

        # (d) Boundary + 0.01 mm spills into 2 columns
        tiles_d = compute_template_tiles(
            (0.0, 0.0, 195.91, 228.4), usable, overlap_mm=10.0, auto_rotate=True
        )
        self.assertEqual(len(tiles_d), 2)
        self.assertEqual((tiles_d[0].total_rows, tiles_d[0].total_cols), (1, 2))
        self.assertFalse(tiles_d[0].rotated_90)

    def test_er10_auto_rotation_and_tie_breaker(self) -> None:
        """ER-10: Auto-rotation engages when strictly reducing pages; ties remain unrotated."""
        usable = (195.9, 228.4)
        wide_bounds = (0.0, 0.0, 225.0, 140.0)

        rot_tiles = compute_template_tiles(wide_bounds, usable, overlap_mm=10.0, auto_rotate=True)
        self.assertEqual(len(rot_tiles), 1)
        self.assertTrue(rot_tiles[0].rotated_90)

        unrot_tiles = compute_template_tiles(
            wide_bounds, usable, overlap_mm=10.0, auto_rotate=False
        )
        self.assertEqual(len(unrot_tiles), 2)
        self.assertEqual((unrot_tiles[0].total_rows, unrot_tiles[0].total_cols), (1, 2))
        self.assertFalse(unrot_tiles[0].rotated_90)

        # Tie case: unrotated 2x1 (2 tiles) vs rotated 1x2 (2 tiles) keeps rotated_90=False.
        tie_bounds = (0.0, 0.0, 220.0, 210.0)
        tie_tiles = compute_template_tiles(tie_bounds, usable, overlap_mm=10.0, auto_rotate=True)
        self.assertEqual(len(tie_tiles), 2)
        self.assertEqual((tie_tiles[0].total_rows, tie_tiles[0].total_cols), (1, 2))
        self.assertFalse(all(t.rotated_90 for t in tie_tiles))

    def test_er11_rotated_multipage_grid_strides_and_overlap_coverage(self) -> None:
        """ER-11: Rotated multi-page grid uses world strides (usable_h, usable_w) and full cover."""
        bounds = (0.0, 0.0, 410.0, 380.0)
        usable = (195.9, 228.4)
        overlap = 10.0

        # Unrotated: 3 x 2 = 6 tiles; Rotated: 2 x 2 = 4 tiles -> rotated_90=True
        tiles = compute_template_tiles(bounds, usable, overlap_mm=overlap, auto_rotate=True)
        self.assertEqual(len(tiles), 4)
        self.assertTrue(all(t.rotated_90 for t in tiles))
        self.assertEqual((tiles[0].total_rows, tiles[0].total_cols), (2, 2))
        self.assertEqual([(t.row, t.col) for t in tiles], [(0, 0), (0, 1), (1, 0), (1, 1)])

        for tile in tiles:
            x0, y0, x1, y1 = tile.world_rect_mm
            self.assertAlmostEqual(x1 - x0, usable[1], places=6)
            self.assertAlmostEqual(y1 - y0, usable[0], places=6)

        t00, t01, t10, t11 = tiles
        # Stride X = usable_h - overlap; adjacent col overlap == 10.0 mm
        self.assertAlmostEqual(t01.world_rect_mm[0] - t00.world_rect_mm[0], 228.4 - 10.0, places=6)
        self.assertAlmostEqual(t00.world_rect_mm[2] - t01.world_rect_mm[0], 10.0, places=6)
        # Stride Y = usable_w - overlap; adjacent row overlap == 10.0 mm
        self.assertAlmostEqual(t10.world_rect_mm[1] - t00.world_rect_mm[1], 195.9 - 10.0, places=6)
        self.assertAlmostEqual(t00.world_rect_mm[3] - t10.world_rect_mm[1], 10.0, places=6)

        # Union completely covers (0, 0, 410, 380)
        self.assertLessEqual(min(t.world_rect_mm[0] for t in tiles), 0.0)
        self.assertLessEqual(min(t.world_rect_mm[1] for t in tiles), 0.0)
        self.assertGreaterEqual(max(t.world_rect_mm[2] for t in tiles), 410.0)
        self.assertGreaterEqual(max(t.world_rect_mm[3] for t in tiles), 380.0)
        self.assertGreaterEqual(t11.world_rect_mm[2], 410.0)
        self.assertGreaterEqual(t11.world_rect_mm[3], 380.0)

    def test_er12_overlap_and_degenerate_dimension_clamping(self) -> None:
        """ER-12: Negative/huge overlap and tiny usable dimensions clamp safely with positive stride."""
        neg_tiles = compute_template_tiles(
            (0.0, 0.0, 200.0, 100.0), (100.0, 120.0), overlap_mm=-5.0, auto_rotate=False
        )
        self.assertEqual(len(neg_tiles), 2)
        self.assertAlmostEqual(neg_tiles[1].world_rect_mm[0], 100.0, places=6)

        huge_overlap_tiles = compute_template_tiles(
            (0.0, 0.0, 250.0, 100.0), (100.0, 120.0), overlap_mm=500.0, auto_rotate=False
        )
        self.assertGreater(len(huge_overlap_tiles), 1)
        self.assertTrue(math.isfinite(huge_overlap_tiles[-1].world_rect_mm[2]))

        tiny_tiles = compute_template_tiles(
            (0.0, 0.0, 5.0, 5.0), (0.5, 0.5), overlap_mm=10.0, auto_rotate=True
        )
        self.assertGreater(len(tiny_tiles), 1)
        self.assertLess(len(tiny_tiles), 100)

    def test_er13_pagination_and_duration_formatting(self) -> None:
        """ER-13: compute_color_sequence_page_ranges and format_duration_hms edge cases."""
        self.assertEqual(compute_color_sequence_page_ranges(0, 8, 10), [])
        self.assertEqual(compute_color_sequence_page_ranges(1, 8, 10), [(0, 1)])
        self.assertEqual(compute_color_sequence_page_ranges(8, 8, 10), [(0, 8)])
        self.assertEqual(compute_color_sequence_page_ranges(9, 8, 10), [(0, 8), (8, 9)])
        self.assertEqual(compute_color_sequence_page_ranges(18, 8, 10), [(0, 8), (8, 18)])
        self.assertEqual(compute_color_sequence_page_ranges(19, 8, 10), [(0, 8), (8, 18), (18, 19)])
        self.assertEqual(compute_color_sequence_page_ranges(3, 0, -2), [(0, 1), (1, 2), (2, 3)])

        self.assertEqual(format_duration_hms(-5.0), "00:00:00")
        self.assertEqual(format_duration_hms(0.0), "00:00:00")
        self.assertEqual(format_duration_hms(59.4), "00:00:59")
        self.assertEqual(format_duration_hms(59.6), "00:01:00")
        self.assertEqual(format_duration_hms(3661.0), "01:01:01")
        self.assertEqual(format_duration_hms(360000.0), "100:00:00")
        self.assertEqual(format_duration_hms(float("nan")), "00:00:00")

    def test_er14_package_reexport_contract(self) -> None:
        """ER-14: All 14 Milestone 1 symbols are re-exported from embroidery.__init__."""
        expected_identities = {
            "ColorBlockStats": model_mod.ColorBlockStats,
            "compute_block_stats": model_mod.compute_block_stats,
            "resolve_origin_mm": exporter_mod.resolve_origin_mm,
            "PAPER_SIZES_MM": report_mod.PAPER_SIZES_MM,
            "ReportEstimationConfig": report_mod.ReportEstimationConfig,
            "ReportOptions": report_mod.ReportOptions,
            "ReportBlockEntry": report_mod.ReportBlockEntry,
            "TemplateTile": report_mod.TemplateTile,
            "EmbroideryReportData": report_mod.EmbroideryReportData,
            "build_report_data": report_mod.build_report_data,
            "compute_template_bounds_mm": report_mod.compute_template_bounds_mm,
            "compute_template_tiles": report_mod.compute_template_tiles,
            "compute_color_sequence_page_ranges": report_mod.compute_color_sequence_page_ranges,
            "format_duration_hms": report_mod.format_duration_hms,
            "resolve_hoop_rect_mm": report_mod.resolve_hoop_rect_mm,
        }
        for name, target in expected_identities.items():
            with self.subTest(symbol=name):
                self.assertIn(name, embroidery.__all__)
                self.assertIs(getattr(embroidery, name), target)

        self.assertEqual(PAPER_SIZES_MM["letter"], (215.9, 279.4))
        self.assertEqual(PAPER_SIZES_MM["a4"], (210.0, 297.0))
        self.assertIs(ReportBlockEntry, report_mod.ReportBlockEntry)
        self.assertIs(TemplateTile, report_mod.TemplateTile)
        self.assertIs(EmbroideryReportData, report_mod.EmbroideryReportData)


if __name__ == "__main__":
    unittest.main()
