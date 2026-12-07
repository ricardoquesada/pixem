# Pixem
# Copyright 2025 - Ricardo Quesada

import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import pystitch
from PySide6.QtCore import QSettings
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

import preferences
import res.rc_resources  # noqa: F401
import state as state_mod
from embroidery import (
    SUPPORTED_MACHINE_FORMATS,
    ColorBlock,
    EmbroideryExporter,
    EmbroideryExportError,
    EmptyStitchPlanError,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchPlanner,
    StitchRun,
    TooManyColorChangesError,
)
from embroidery.threads import ThreadMatcher
from layer import EmbroideryParameters, ImageLayer, LayerProperties, TextLayer
from partition import Partition
from shape import Rect
from state import State

_APP = QApplication.instance() or QApplication([])
_EXAMPLES_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../examples"))


def _commands(pattern: pystitch.EmbPattern) -> list[int]:
    return [row[2] & pystitch.COMMAND_MASK for row in pattern.stitches]


def _expected_deduped_stitch_count(plan: StitchPlan, origin_mode: str = "design_center") -> int:
    stats = plan.compute_stats()
    if origin_mode == "hoop_center":
        ox, oy = 0.5 * plan.hoop_size_mm[0], 0.5 * plan.hoop_size_mm[1]
    else:
        assert stats.bounds_mm is not None
        min_x, min_y, max_x, max_y = stats.bounds_mm
        ox, oy = 0.5 * (min_x + max_x), 0.5 * (min_y + max_y)

    count = 0
    for block in plan.coalesced_export_blocks():
        last_needle_xy: tuple[int, int] | None = None
        for r_idx, run in enumerate(r for r in block.runs if r.stitches):
            if r_idx > 0 and run.trim_before:
                last_needle_xy = None
            for stitch in run.stitches:
                ix = round((stitch.x_mm - ox) * 10.0)
                iy = round((stitch.y_mm - oy) * 10.0)
                if stitch.command != StitchCommand.STITCH:
                    last_needle_xy = None
                    continue
                if last_needle_xy is None or (ix, iy) != last_needle_xy:
                    count += 1
                    last_needle_xy = (ix, iy)
    return count


def _make_l_shape_multilayer_plan() -> StitchPlan:
    img = QImage(16, 16, QImage.Format.Format_RGBA8888)
    img.fill(0)
    p1 = Partition(
        name="L1",
        color="#E63946",
        route=[Rect(0, 0), Rect(0, 1), Rect(0, 2), Rect(0, 3), Rect(1, 3), Rect(2, 3)],
    )
    img_layer = ImageLayer(img)
    img_layer.properties = LayerProperties(
        name="l_shape",
        position=(10.0, 5.0),
        rotation=22.0,
        pixel_size=(2.0, 2.0),
    )
    img_layer.embroidery_params = EmbroideryParameters(fill_method="cross_stitch")
    img_layer.partitions = {"p1": p1}

    txt_layer = TextLayer("OK", ":/fonts/petscii-charset.bin", "#FFFFFF")
    txt_layer.properties.name = "txt"
    txt_layer.properties.position = (35.0, 25.0)
    txt_layer.properties.rotation = -15.0
    txt_layer.properties.pixel_size = (1.5, 1.5)
    p2 = Partition(name="T1", color="#1D3557", route=[Rect(0, 0), Rect(1, 0), Rect(1, 1)])
    txt_layer.partitions = {"p2": p2}

    planner = StitchPlanner()
    return planner.plan_project([img_layer, txt_layer], hoop_size_inches=(7.0, 5.0))


class TestEmbroideryExporter(unittest.TestCase):
    def setUp(self) -> None:
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        ini_path = os.path.join(tmpdir.name, "pixem_exporter_prefs.ini")
        with patch.object(
            preferences,
            "QSettings",
            autospec=True,
            side_effect=lambda *args, **kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
        ):
            prefs = preferences.Preferences()
        for module in (preferences, state_mod):
            p = patch.object(module, "get_global_preferences", return_value=prefs, autospec=True)
            p.start()
            self.addCleanup(p.stop)

        self.planner = StitchPlanner()
        self.exporter = EmbroideryExporter()
        self.matcher = ThreadMatcher()

    def test_ex01_all_9_formats_roundtrip_pacman_and_multilayer_l_shape(self) -> None:
        """EX-01: Round-trip all 9 supported machine formats via pystitch.read."""
        pacman_state = State.load_from_filename(os.path.join(_EXAMPLES_DIR, "pacman.pixemproj"))
        pacman_plan = self.planner.plan_project(pacman_state.layers, pacman_state.hoop_size)
        l_plan = _make_l_shape_multilayer_plan()

        with tempfile.TemporaryDirectory() as tmpdir:
            for label, plan in (("pacman", pacman_plan), ("lshape", l_plan)):
                expected_blocks = len(plan.coalesced_export_blocks())
                for ext, _, _ in SUPPORTED_MACHINE_FORMATS:
                    with self.subTest(design=label, fmt=ext):
                        out_path = os.path.join(tmpdir, f"{label}.{ext}")
                        self.exporter.export(plan, out_path, design_name=label)
                        self.assertTrue(os.path.exists(out_path))
                        self.assertGreater(os.path.getsize(out_path), 0)

                        read_pat = pystitch.read(out_path)
                        cmds = _commands(read_pat)
                        self.assertGreater(cmds.count(pystitch.STITCH), 0)
                        self.assertEqual(cmds[-1], pystitch.END)

                        bounds = read_pat.bounds()
                        self.assertGreater(bounds[2], bounds[0])
                        self.assertGreater(bounds[3], bounds[1])

                        if ext == "u01":
                            self.assertEqual(cmds.count(pystitch.NEEDLE_SET), expected_blocks)
                        else:
                            self.assertEqual(1 + cmds.count(pystitch.COLOR_CHANGE), expected_blocks)

                        if ext in {"pes", "pec", "jef", "vp3", "xxx", "csv"}:
                            self.assertEqual(len(read_pat.threadlist), expected_blocks)

                        if ext in {"pes", "pec"}:
                            for idx in range(1, len(read_pat.stitches)):
                                x0, y0, _ = read_pat.stitches[idx - 1]
                                x1, y1, c1 = read_pat.stitches[idx]
                                if (c1 & pystitch.COMMAND_MASK) == pystitch.JUMP:
                                    jump_dist_mm = math.hypot(x1 - x0, y1 - y0) / 10.0
                                    self.assertLessEqual(jump_dist_mm, 204.7 + 1e-6)

                        if ext == "dst":
                            for idx in range(1, len(read_pat.stitches)):
                                x0, y0, _ = read_pat.stitches[idx - 1]
                                x1, y1, c1 = read_pat.stitches[idx]
                                if (c1 & pystitch.COMMAND_MASK) == pystitch.JUMP:
                                    self.assertLessEqual(abs(x1 - x0) / 10.0, 12.1 + 0.15)
                                    self.assertLessEqual(abs(y1 - y0) / 10.0, 12.1 + 0.15)

                        if ext == "csv":
                            stats = plan.compute_stats()
                            self.assertEqual(cmds.count(pystitch.END), 1)
                            self.assertEqual(cmds.count(pystitch.COLOR_CHANGE), stats.color_changes)
                            self.assertEqual(
                                cmds.count(pystitch.TRIM),
                                stats.total_trims + stats.color_changes + 1,
                            )
                            self.assertEqual(
                                cmds.count(pystitch.JUMP),
                                stats.total_jumps + expected_blocks + stats.total_trims,
                            )
                            self.assertEqual(
                                cmds.count(pystitch.STITCH),
                                _expected_deduped_stitch_count(plan, origin_mode="design_center"),
                            )

    def test_ex01b_bcquest_real_project_roundtrip(self) -> None:
        """Real examples/bcquest.pixemproj exports cleanly to PES, DST, and CSV."""
        bc_state = State.load_from_filename(os.path.join(_EXAMPLES_DIR, "bcquest.pixemproj"))
        bc_plan = self.planner.plan_project(bc_state.layers, bc_state.hoop_size)
        with tempfile.TemporaryDirectory() as tmpdir:
            for ext in ("pes", "dst", "csv"):
                out_path = os.path.join(tmpdir, f"bcquest.{ext}")
                self.exporter.export(bc_plan, out_path, design_name="bcquest")
                read_pat = pystitch.read(out_path)
                cmds = _commands(read_pat)
                self.assertEqual(1 + cmds.count(pystitch.COLOR_CHANGE), 3)
                self.assertGreater(cmds.count(pystitch.STITCH), 10000)

    def test_ex02_origin_modes_design_center_vs_hoop_center(self) -> None:
        """EX-02: origin_mode='design_center' centers design around (0, 0); 'hoop_center' preserves offset."""
        thread = self.matcher.match("#FF0000", preserve_color=True)
        # Design centered at (25.0, 15.0) mm inside a 100.0 x 100.0 mm hoop
        block = ColorBlock(
            color_hex="#ff0000",
            thread=thread,
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(20.0, 10.0),
                        Stitch(30.0, 10.0),
                        Stitch(30.0, 20.0),
                        Stitch(20.0, 20.0),
                    ]
                )
            ],
        )
        plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[block])

        with tempfile.TemporaryDirectory() as tmpdir:
            dc_path = os.path.join(tmpdir, "design_center.csv")
            hc_path = os.path.join(tmpdir, "hoop_center.csv")
            self.exporter.export(plan, dc_path, origin_mode="design_center")
            self.exporter.export(plan, hc_path, origin_mode="hoop_center")

            dc_bounds = pystitch.read(dc_path).bounds()
            self.assertAlmostEqual(0.5 * (dc_bounds[0] + dc_bounds[2]), 0.0, places=3)
            self.assertAlmostEqual(0.5 * (dc_bounds[1] + dc_bounds[3]), 0.0, places=3)
            self.assertEqual(dc_bounds, (-50.0, -50.0, 50.0, 50.0))

            hc_bounds = pystitch.read(hc_path).bounds()
            # (20..30, 10..20) minus hoop center (50, 50) -> (-30..-20, -40..-30) mm -> (-300..-200, -400..-300)
            self.assertEqual(hc_bounds, (-300.0, -400.0, -200.0, -300.0))

            # Asymmetric L-shape: narrow vertical leg at top (y=0..4, x=0..2), wide foot at bottom (y=6..8, x=0..8)
            img = QImage(8, 8, QImage.Format.Format_RGBA8888)
            img.fill(0)
            l_part = Partition(
                name="l_y_down",
                color="#E63946",
                route=[
                    Rect(0, 0),
                    Rect(0, 1),
                    Rect(0, 2),
                    Rect(0, 3),
                    Rect(1, 3),
                    Rect(2, 3),
                    Rect(3, 3),
                ],
            )
            l_layer = ImageLayer(img)
            l_layer.properties = LayerProperties(position=(12.0, 7.0), pixel_size=(2.0, 2.0))
            l_layer.embroidery_params = EmbroideryParameters(fill_method="contour_fill")
            l_layer.partitions = {"p": l_part}
            l_plan = self.planner.plan_project([l_layer], hoop_size_inches=(6.0, 6.0))
            plan_bounds = l_plan.compute_stats().bounds_mm
            assert plan_bounds is not None
            plan_w = plan_bounds[2] - plan_bounds[0]
            plan_h = plan_bounds[3] - plan_bounds[1]

            for ext in ("pes", "dst", "vp3", "csv"):
                l_path = os.path.join(tmpdir, f"l_orient.{ext}")
                self.exporter.export(l_plan, l_path, origin_mode="design_center")
                pat = pystitch.read(l_path)
                rb = pat.bounds()
                self.assertLessEqual(abs((rb[2] - rb[0]) / 10.0 - plan_w), 0.2)
                self.assertLessEqual(abs((rb[3] - rb[1]) / 10.0 - plan_h), 0.2)
                needle_pts = [
                    (r[0], r[1])
                    for r in pat.stitches
                    if (r[2] & pystitch.COMMAND_MASK) == pystitch.STITCH
                ]
                y_mid = 0.5 * (rb[1] + rb[3])
                top_max_x = max(x for x, y in needle_pts if y < y_mid)
                bot_max_x = max(x for x, y in needle_pts if y > y_mid)
                # +Y down: bottom horizontal foot must extend further right than top vertical spine
                self.assertGreater(bot_max_x, top_max_x + 20)

    def test_ex03_snap_to_pec_and_post_rounding_zero_delta_dedup(self) -> None:
        """EX-03: snap_to_pec=False preserves hex; True snaps to Brother PEC; zero-delta NEEDLE_AT drops."""
        custom_hex = "#123456"
        expected_pec_hex = self.matcher.match(custom_hex, preserve_color=False).hex_color
        self.assertNotEqual(custom_hex, expected_pec_hex)

        raw_thread = self.matcher.match(custom_hex, preserve_color=True)
        # First two points both round to (0, 0) after design_center translation, while
        # post-JUMP landing stitch at the same grid point must remain intact.
        block = ColorBlock(
            color_hex=custom_hex,
            thread=raw_thread,
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(10.01, 10.01),
                        Stitch(10.03, 10.03),
                        Stitch(15.0, 10.0),
                    ]
                ),
                StitchRun(
                    stitches=[
                        Stitch(18.0, 10.0, StitchCommand.JUMP),
                        Stitch(18.0, 10.0, StitchCommand.STITCH),
                        Stitch(18.02, 10.02, StitchCommand.STITCH),
                        Stitch(20.0, 10.0, StitchCommand.STITCH),
                    ],
                    trim_before=False,
                ),
            ],
        )
        plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[block])

        with tempfile.TemporaryDirectory() as tmpdir:
            raw_csv = os.path.join(tmpdir, "raw.csv")
            pec_csv = os.path.join(tmpdir, "snapped.csv")
            pec_vp3 = os.path.join(tmpdir, "snapped.vp3")
            pec_pes = os.path.join(tmpdir, "snapped.pes")

            self.exporter.export(plan, raw_csv, origin_mode="hoop_center", snap_to_pec=False)
            self.exporter.export(plan, pec_csv, origin_mode="hoop_center", snap_to_pec=True)
            self.exporter.export(plan, pec_vp3, origin_mode="hoop_center", snap_to_pec=True)
            self.exporter.export(plan, pec_pes, origin_mode="hoop_center", snap_to_pec=True)

            pat_raw = pystitch.read(raw_csv)
            pat_pec = pystitch.read(pec_csv)
            pat_vp3 = pystitch.read(pec_vp3)
            pat_pes = pystitch.read(pec_pes)

            self.assertEqual(pat_raw.threadlist[0].hex_color().lower(), custom_hex)
            self.assertEqual(pat_pec.threadlist[0].hex_color().lower(), expected_pec_hex)
            self.assertEqual(pat_vp3.threadlist[0].hex_color().lower(), expected_pec_hex)
            self.assertEqual(pat_pes.threadlist[0].hex_color().lower(), expected_pec_hex)

            # Deduplicated count: run 0 contributes 2 stitches (dropped (10.03, 10.03)),
            # run 1 keeps landing stitch (18.0, 10.0) after JUMP, drops (18.02, 10.02), keeps (20.0, 10.0) -> 4 STITCHes
            cmds = _commands(pat_raw)
            self.assertEqual(cmds.count(pystitch.STITCH), 4)

    def test_ex04_exact_command_lifecycle_in_csv(self) -> None:
        """EX-04: Block 0 starts JUMP, block > 0 uses TRIM->COLOR_CHANGE->JUMP, pattern ends TRIM->END."""
        t1 = self.matcher.match("#FF0000", preserve_color=True)
        t2 = self.matcher.match("#0000FF", preserve_color=True)
        plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=t1,
                    runs=[StitchRun([Stitch(10.0, 10.0), Stitch(15.0, 10.0)])],
                ),
                ColorBlock(
                    color_hex="#0000ff",
                    thread=t2,
                    runs=[StitchRun([Stitch(20.0, 10.0), Stitch(25.0, 10.0)])],
                ),
            ],
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = os.path.join(tmpdir, "lifecycle.csv")
            self.exporter.export(plan, csv_path)
            cmds = _commands(pystitch.read(csv_path))
            expected = [
                pystitch.JUMP,
                pystitch.STITCH,
                pystitch.STITCH,
                pystitch.TRIM,
                pystitch.COLOR_CHANGE,
                pystitch.JUMP,
                pystitch.STITCH,
                pystitch.STITCH,
                pystitch.TRIM,
                pystitch.END,
            ]
            self.assertEqual(cmds, expected)

    def test_ex05_negative_and_out_of_hoop_coordinates_exported_losslessly(self) -> None:
        """EX-05: Negative / out-of-hoop stitches export without clipping."""
        img = QImage(4, 4, QImage.Format.Format_RGBA8888)
        img.fill(0)
        part = Partition(name="neg", color="#336699", route=[Rect(0, 0), Rect(1, 0)])
        layer = ImageLayer(img)
        layer.properties = LayerProperties(
            name="neg",
            position=(-80.0, -70.0),
            pixel_size=(2.0, 2.0),
        )
        layer.partitions = {"p": part}
        plan = self.planner.plan_project([layer], hoop_size_inches=(4.0, 4.0))

        with tempfile.TemporaryDirectory() as tmpdir:
            for ext in ("csv", "dst", "pes"):
                out_path = os.path.join(tmpdir, f"oob.{ext}")
                self.exporter.export(plan, out_path, origin_mode="hoop_center")
                bounds = pystitch.read(out_path).bounds()
                self.assertLess(bounds[0], -1000)
                self.assertLess(bounds[1], -1000)

    def test_ex06_error_handling_empty_overflow_unsupported_unwritable(self) -> None:
        """EX-06: Empty plan, >255 color changes, invalid extensions, and missing dir raise errors."""
        empty_plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[])

        with tempfile.TemporaryDirectory() as tmpdir:
            # (a) Empty stitch plan -> EmptyStitchPlanError and zero output file created
            empty_out = os.path.join(tmpdir, "empty.pes")
            with self.assertRaisesRegex(EmptyStitchPlanError, "zero stitch"):
                self.exporter.export(empty_plan, empty_out)
            self.assertFalse(os.path.exists(empty_out))

            # (b) 256 stops (255 color changes) exports .pes / .pec; >= 257 stops (>255 changes) raises
            t_red = self.matcher.match("#FF0000", preserve_color=True)
            t_blue = self.matcher.match("#0000FF", preserve_color=True)
            max_ok_blocks = [
                ColorBlock(
                    color_hex="#ff0000" if i % 2 == 0 else "#0000ff",
                    thread=t_red if i % 2 == 0 else t_blue,
                    runs=[StitchRun([Stitch(float(i), 0.0), Stitch(float(i) + 1.0, 0.0)])],
                )
                for i in range(256)
            ]
            max_ok_plan = StitchPlan(hoop_size_mm=(300.0, 100.0), blocks=max_ok_blocks)
            self.assertEqual(max_ok_plan.compute_stats().color_changes, 255)
            for ext in ("pes", "pec"):
                ok_path = os.path.join(tmpdir, f"max_256.{ext}")
                self.exporter.export(max_ok_plan, ok_path)
                self.assertTrue(os.path.exists(ok_path))

            many_blocks = [
                ColorBlock(
                    color_hex="#ff0000" if i % 2 == 0 else "#0000ff",
                    thread=t_red if i % 2 == 0 else t_blue,
                    runs=[StitchRun([Stitch(float(i), 0.0), Stitch(float(i) + 1.0, 0.0)])],
                )
                for i in range(257)
            ]
            many_plan = StitchPlan(hoop_size_mm=(300.0, 100.0), blocks=many_blocks)
            self.assertEqual(many_plan.compute_stats().color_changes, 256)
            for ext in ("pes", "pec"):
                bad_path = os.path.join(tmpdir, f"many.{ext}")
                with self.assertRaisesRegex(TooManyColorChangesError, "color changes") as ctx:
                    self.exporter.export(many_plan, bad_path)
                self.assertIsInstance(ctx.exception, EmbroideryExportError)
                self.assertFalse(os.path.exists(bad_path))

            # (c) Unsupported extension / invalid origin_mode / null byte
            valid_plan = StitchPlan(
                hoop_size_mm=(100.0, 100.0),
                blocks=[many_blocks[0]],
            )
            for bad_name in ("bad.svg", "bad.xyz", "no_extension", "bad\x00.pes"):
                with self.assertRaisesRegex(
                    EmbroideryExportError,
                    r"Unsupported embroidery format|non-empty valid file path",
                ):
                    self.exporter.export(valid_plan, os.path.join(tmpdir, bad_name))
            self.assertFalse(os.path.exists(os.path.join(tmpdir, "bad.svg")))

            with self.assertRaisesRegex(EmbroideryExportError, "Invalid origin_mode"):
                self.exporter.export(
                    valid_plan,
                    os.path.join(tmpdir, "ok.pes"),
                    origin_mode="bottom_left",
                )

            # (d) Non-existent / unwritable directory
            missing_dir_out = os.path.join(tmpdir, "does_not_exist", "nested", "out.pes")
            with self.assertRaisesRegex(EmbroideryExportError, "Parent directory does not exist"):
                self.exporter.export(valid_plan, missing_dir_out)

    def test_ex07_pes_v6_preserves_custom_rgb_and_post_snap_coalescing(self) -> None:
        """PES v6 keeps exact RGBs when snap=False and coalesces snapped stops when snap=True."""
        t_red_a = self.matcher.match("#fe0000", preserve_color=True)
        t_red_b = self.matcher.match("#ff0101", preserve_color=True)
        t_custom = self.matcher.match("#123456", preserve_color=True)
        plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#fe0000",
                    thread=t_red_a,
                    runs=[StitchRun(stitches=[Stitch(10.0, 10.0), Stitch(12.0, 10.0)])],
                ),
                ColorBlock(
                    color_hex="#ff0101",
                    thread=t_red_b,
                    runs=[StitchRun(stitches=[Stitch(20.0, 10.0), Stitch(22.0, 10.0)])],
                ),
                ColorBlock(
                    color_hex="#123456",
                    thread=t_custom,
                    runs=[StitchRun(stitches=[Stitch(25.0, 10.0), Stitch(27.0, 10.0)])],
                ),
            ],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            pes_exact = os.path.join(tmpdir, "exact.pes")
            self.exporter.export(plan, pes_exact, design_name="Exact Test", snap_to_pec=False)
            self.assertEqual(Path(pes_exact).read_bytes()[:8], b"#PES0060")
            pat_exact = pystitch.read(pes_exact)
            self.assertEqual(len(pat_exact.threadlist), 3)
            self.assertEqual(pat_exact.threadlist[2].hex_color().lower(), "#123456")

            pes_snapped = os.path.join(tmpdir, "snapped.pes")
            csv_snapped = os.path.join(tmpdir, "snapped.csv")
            self.exporter.export(plan, pes_snapped, design_name="Snapped", snap_to_pec=True)
            self.exporter.export(plan, csv_snapped, design_name="Snapped", snap_to_pec=True)

            pat_snapped = pystitch.read(pes_snapped)
            cmds_pes = _commands(pat_snapped)
            self.assertEqual(1 + cmds_pes.count(pystitch.COLOR_CHANGE), 2)
            self.assertEqual(len(pat_snapped.threadlist), 2)

            cmds_csv = _commands(pystitch.read(csv_snapped))
            self.assertEqual(cmds_csv.count(pystitch.COLOR_CHANGE), 1)
            # Coalesced boundary (> 0.35 mm gap) must inject an explicit TRIM before second run.
            first_trim_idx = cmds_csv.index(pystitch.TRIM)
            self.assertLess(first_trim_idx, cmds_csv.index(pystitch.COLOR_CHANGE))

    def test_ex08_design_name_sanitization_symlink_rejection_and_atomic_write(self) -> None:
        """Design names are sanitized, leaf symlinks rejected, and atomic writes preserve targets."""
        t_red = self.matcher.match("#FF0000", preserve_color=True)
        plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=t_red,
                    runs=[StitchRun(stitches=[Stitch(10.0, 10.0), Stitch(15.0, 10.0)])],
                )
            ],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            dst_path = os.path.join(tmpdir, "long.dst")
            self.exporter.export(
                plan,
                dst_path,
                design_name="UltraLongName\n\x01ThatOverflowsDstHeader",
            )
            dst_header = Path(dst_path).read_bytes()[:512]
            la_line = dst_header.split(b"\r", 1)[0]
            self.assertEqual(len(la_line), 19)  # "LA:" + 16 characters
            self.assertNotIn(b"\n", la_line)

            csv_path = os.path.join(tmpdir, "safe.csv")
            self.exporter.export(plan, csv_path, design_name='=cmd\n"quoted"')
            csv_text = Path(csv_path).read_text(encoding="utf-8")
            name_lines = [line for line in csv_text.splitlines() if '"name"' in line]
            self.assertEqual(len(name_lines), 1)
            self.assertNotIn("=cmd", name_lines[0])

            target_path = Path(tmpdir) / "existing.pes"
            target_path.write_bytes(b"keep-me")
            symlink_path = Path(tmpdir) / "link.pes"
            try:
                os.symlink(target_path, symlink_path)
            except (OSError, NotImplementedError):
                symlink_path = None
            if symlink_path is not None:
                with self.assertRaisesRegex(EmbroideryExportError, "symbolic link"):
                    self.exporter.export(plan, symlink_path)
                self.assertEqual(target_path.read_bytes(), b"keep-me")

            def _failing_write(_pattern, temp_file, _settings) -> None:
                Path(temp_file).write_bytes(b"corrupt-partial")
                raise ValueError("simulated write failure")

            with (
                patch.object(pystitch, "write", side_effect=_failing_write, autospec=True),
                self.assertRaisesRegex(EmbroideryExportError, "Failed to export embroidery file"),
            ):
                self.exporter.export(plan, target_path)
            self.assertEqual(target_path.read_bytes(), b"keep-me")
            leftovers = [p.name for p in Path(tmpdir).iterdir() if p.name.startswith(".")]
            self.assertEqual(leftovers, [])

    def test_jump_only_leading_block_preserves_colors_and_chmod_and_pec_short_jump(self) -> None:
        """Jump-only leading blocks drop cleanly, chmod persists, and short PEC snaps JUMP."""
        t_skip = self.matcher.match("#112233", preserve_color=True)
        t_red = self.matcher.match("#FF0000", preserve_color=True)
        t_blue = self.matcher.match("#0000FF", preserve_color=True)

        leading_jump_plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#112233",
                    thread=t_skip,
                    runs=[StitchRun(stitches=[Stitch(0.0, 0.0, StitchCommand.JUMP)])],
                ),
                ColorBlock(
                    color_hex="#ff0000",
                    thread=t_red,
                    runs=[StitchRun(stitches=[Stitch(0.0, 0.0), Stitch(2.0, 0.0)])],
                ),
                ColorBlock(
                    color_hex="#0000ff",
                    thread=t_blue,
                    runs=[StitchRun(stitches=[Stitch(5.0, 0.0), Stitch(7.0, 0.0)])],
                ),
            ],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            pes_path = Path(tmpdir) / "leading_jump.pes"
            self.exporter.export(leading_jump_plan, pes_path)
            pat = pystitch.read(str(pes_path))
            self.assertEqual(len(pat.threadlist), 2)
            self.assertGreater(pat.threadlist[0].get_red(), pat.threadlist[0].get_blue())
            self.assertGreater(pat.threadlist[1].get_blue(), pat.threadlist[1].get_red())

            if os.name != "nt":
                os.chmod(pes_path, 0o640)
                self.assertEqual(os.stat(pes_path).st_mode & 0o777, 0o640)
                self.exporter.export(leading_jump_plan, pes_path)
                self.assertEqual(os.stat(pes_path).st_mode & 0o777, 0o640)
            else:
                self.exporter.export(leading_jump_plan, pes_path)
                self.assertTrue(pes_path.exists())

        t_a = self.matcher.match("#FE0000", preserve_color=True)
        t_b = self.matcher.match("#FF0101", preserve_color=True)
        short_plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#fe0000",
                    thread=t_a,
                    runs=[StitchRun(stitches=[Stitch(0.0, 0.0), Stitch(2.0, 0.0)])],
                    jump_threshold_mm=3.0,
                ),
                ColorBlock(
                    color_hex="#ff0101",
                    thread=t_b,
                    runs=[StitchRun(stitches=[Stitch(4.0, 0.0), Stitch(6.0, 0.0)])],
                    jump_threshold_mm=3.0,
                ),
            ],
        )
        resolved_short = self.exporter.resolve_export_blocks(short_plan, snap_to_pec=True)
        self.assertEqual(len(resolved_short), 1)
        self.assertFalse(resolved_short[0].runs[1].trim_before)
        self.assertEqual(resolved_short[0].runs[1].stitches[0].command, StitchCommand.JUMP)

        long_plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                short_plan.blocks[0],
                ColorBlock(
                    color_hex="#ff0101",
                    thread=t_b,
                    runs=[StitchRun(stitches=[Stitch(12.0, 0.0), Stitch(14.0, 0.0)])],
                    jump_threshold_mm=3.0,
                ),
            ],
        )
        resolved_long = self.exporter.resolve_export_blocks(long_plan, snap_to_pec=True)
        self.assertEqual(len(resolved_long), 1)
        self.assertTrue(resolved_long[0].runs[1].trim_before)

    def test_pec_band2_short_and_long_jump_safety_and_outrun(self) -> None:
        """PES/PEC sews <=12.7mm Band-2 jumps trimless, locks >12.7mm Band-2 jumps, and fixes outrun."""
        # 1. Short Band-2 jump (~4.24mm <= 12.7mm) with threshold=10.0mm
        img_short = QImage(6, 2, QImage.Format.Format_ARGB32)
        img_short.fill(0)
        layer_short = ImageLayer(img_short)
        layer_short.properties = LayerProperties(pixel_size=(2.0, 2.0))
        layer_short.embroidery_params = EmbroideryParameters(
            fill_method="cross_stitch",
            min_jump_stitch_length_mm=10.0,
        )
        layer_short.partitions = {
            "p1": Partition(name="p1", color="#FF0000", route=[Rect(0, 0), Rect(3, 0)])
        }
        plan_short = self.planner.plan_project([layer_short], hoop_size_inches=(5.0, 7.0))
        self.assertEqual(plan_short.compute_stats().total_jumps, 1)
        self.assertEqual(plan_short.compute_stats().total_trims, 0)

        # 2. Same ~4.24mm gap in Band-3 (threshold=2.0mm)
        layer_band3 = ImageLayer(img_short)
        layer_band3.properties = LayerProperties(pixel_size=(2.0, 2.0))
        layer_band3.embroidery_params = EmbroideryParameters(
            fill_method="cross_stitch",
            min_jump_stitch_length_mm=2.0,
        )
        layer_band3.partitions = {
            "p1": Partition(name="p1", color="#FF0000", route=[Rect(0, 0), Rect(3, 0)])
        }
        plan_band3 = self.planner.plan_project([layer_band3], hoop_size_inches=(5.0, 7.0))
        self.assertEqual(plan_band3.compute_stats().total_jumps, 0)
        self.assertEqual(plan_band3.compute_stats().total_trims, 1)

        # 3. Long Band-2 jump (~20.2mm > 12.7mm) with threshold=30.0mm
        img_long = QImage(12, 2, QImage.Format.Format_ARGB32)
        img_long.fill(0)
        layer_long = ImageLayer(img_long)
        layer_long.properties = LayerProperties(pixel_size=(2.0, 2.0))
        layer_long.embroidery_params = EmbroideryParameters(
            fill_method="cross_stitch",
            min_jump_stitch_length_mm=30.0,
        )
        layer_long.partitions = {
            "p1": Partition(name="p1", color="#FF0000", route=[Rect(0, 0), Rect(11, 0)])
        }
        plan_long = self.planner.plan_project([layer_long], hoop_size_inches=(5.0, 7.0))
        self.assertEqual(plan_long.compute_stats().total_jumps, 1)
        self.assertEqual(plan_long.compute_stats().total_trims, 0)
        self.assertEqual(plan_long.compute_stats().total_stitches, 14)

        with tempfile.TemporaryDirectory() as tmpdir:
            # Short Band-2: PES omits internal TRIM (0 trims, 1 initial JUMP); DST keeps JUMP without TRIM
            pes_short = Path(tmpdir) / "short_band2.pes"
            dst_short = Path(tmpdir) / "short_band2.dst"
            self.exporter.export(plan_short, pes_short)
            self.exporter.export(plan_short, dst_short)
            cmds_pes_short = _commands(pystitch.read(str(pes_short)))
            cmds_dst_short = _commands(pystitch.read(str(dst_short)))
            self.assertEqual(cmds_pes_short.count(pystitch.TRIM), 0)
            self.assertEqual(cmds_pes_short.count(pystitch.JUMP), 1)
            self.assertEqual(cmds_pes_short.count(pystitch.STITCH), 14)
            self.assertEqual(cmds_dst_short.count(pystitch.JUMP), 2)
            self.assertEqual(cmds_dst_short.count(pystitch.TRIM), 1)

            # Band-3: PES keeps lock stitches (18) and emits TRIM + JUMP
            pes_band3 = Path(tmpdir) / "band3.pes"
            self.exporter.export(plan_band3, pes_band3)
            cmds_pes_band3 = _commands(pystitch.read(str(pes_band3)))
            self.assertEqual(cmds_pes_band3.count(pystitch.STITCH), 18)
            self.assertEqual(cmds_pes_band3.count(pystitch.TRIM), 1)
            self.assertEqual(cmds_pes_band3.count(pystitch.JUMP), 2)

            # Long Band-2 (>12.7mm): PES adds 4 safety lock stitches (14 -> 18) around TRIM+JUMP;
            # DST stays trimless with 14 stitches
            pes_long = Path(tmpdir) / "long_band2.pes"
            dst_long = Path(tmpdir) / "long_band2.dst"
            self.exporter.export(plan_long, pes_long)
            self.exporter.export(plan_long, dst_long)
            cmds_pes_long = _commands(pystitch.read(str(pes_long)))
            cmds_dst_long = _commands(pystitch.read(str(dst_long)))
            self.assertEqual(cmds_pes_long.count(pystitch.STITCH), 18)
            self.assertEqual(cmds_pes_long.count(pystitch.TRIM), 1)
            self.assertEqual(cmds_pes_long.count(pystitch.JUMP), 2)
            self.assertEqual(cmds_dst_long.count(pystitch.STITCH), 14)

            # 4. Real outrun.pixemproj: 16 color stops (15 color changes), 1221 tiny Band-2 jumps ->
            # PES eliminates all 1221 Band-2 trims (leaving only 15 color changes + 9 splits for
            # >204.7 mm color-change jumps = 24 TRIMs, down from 1245).
            outrun_state = State.load_from_filename(os.path.join(_EXAMPLES_DIR, "outrun.pixemproj"))
            outrun_plan = self.planner.plan_project(outrun_state.layers, outrun_state.hoop_size)
            outrun_pes = Path(tmpdir) / "outrun.pes"
            self.exporter.export(outrun_plan, outrun_pes, design_name="outrun")
            cmds_outrun = _commands(pystitch.read(str(outrun_pes)))
            self.assertEqual(cmds_outrun.count(pystitch.TRIM), 24)
            self.assertEqual(cmds_outrun.count(pystitch.JUMP), 25)


if __name__ == "__main__":
    unittest.main()
