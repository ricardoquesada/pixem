# Pixem
# Copyright 2025 - Ricardo Quesada

"""Unit tests for clean-room fills, running paths, locks, model stats, and thread matching."""

import itertools
import math
import os
import subprocess
import sys
import unittest

import pystitch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from embroidery import (
    BROTHER_PEC_THREADS,
    ColorBlock,
    FillParams,
    PixelRect,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchRun,
    ThreadMatcher,
    ThreadSpec,
    clip_line_to_rect,
    generate_lock_stitches,
    generate_rect_stitches,
    normalize_hex_color,
    subdivide_running_path,
    subdivide_segment,
    walk_rect_perimeter,
)


def _segment_lengths(stitches: list[Stitch]) -> list[float]:
    return [
        math.hypot(b.x_mm - a.x_mm, b.y_mm - a.y_mm)
        for a, b in itertools.pairwise(stitches)
        if a.command == StitchCommand.STITCH and b.command == StitchCommand.STITCH
    ]


class TestEmbroideryFills(unittest.TestCase):
    def test_ef01_embroidery_domain_no_pyside6_or_tr(self):
        src_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../src"))
        emb_dir = os.path.join(src_dir, "embroidery")
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys, embroidery, embroidery.model, embroidery.transform, "
                    "embroidery.running, embroidery.fills, embroidery.threads; "
                    "assert 'PySide6' not in sys.modules, 'PySide6 leaked'; "
                    "assert 'pystitch' not in sys.modules, 'pystitch leaked into M1'"
                ),
            ],
            env={**os.environ, "PYTHONPATH": src_dir},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

        for fname in os.listdir(emb_dir):
            if not fname.endswith(".py"):
                continue
            with open(os.path.join(emb_dir, fname), encoding="utf-8") as handle:
                text = handle.read()
            self.assertNotIn("PySide6", text, msg=f"PySide6 found in {fname}")
            self.assertNotIn(".tr(", text, msg=f".tr( found in {fname}")

    def test_ef02_auto_fill_underlay_pull_and_tatami_stagger(self):
        rect = PixelRect(0, 0, 2.5, 2.5)
        for angle in (0, 90):
            params = FillParams(
                fill_method="auto_fill",
                pull_compensation_mm=0.25,
                row_spacing_mm=0.25,
                max_stitch_length_mm=1000.0,
                fill_underlay=True,
            )
            runs = generate_rect_stitches(rect, angle_deg=angle, params=params)
            self.assertEqual(len(runs), 2)
            self.assertTrue(runs[0].is_underlay)
            self.assertFalse(runs[1].is_underlay)

            # Underlay inset = min(0.25, 0.2 * 2.5) = 0.25 -> inside [0.25, 2.25] x [0.25, 2.25].
            for s in runs[0].stitches:
                self.assertGreaterEqual(s.x_mm, 0.25 - 1e-6)
                self.assertLessEqual(s.x_mm, 2.25 + 1e-6)
                self.assertGreaterEqual(s.y_mm, 0.25 - 1e-6)
                self.assertLessEqual(s.y_mm, 2.25 + 1e-6)

            # Top fill extends +/- 0.25 along stitch axis.
            top_xs = [s.x_mm for s in runs[1].stitches]
            top_ys = [s.y_mm for s in runs[1].stitches]
            if angle == 0:
                self.assertAlmostEqual(min(top_xs), -0.25, delta=1e-6)
                self.assertAlmostEqual(max(top_xs), 2.75, delta=1e-6)
            else:
                self.assertAlmostEqual(min(top_ys), -0.25, delta=1e-6)
                self.assertAlmostEqual(max(top_ys), 2.75, delta=1e-6)

        # Wide pixel (12.0 x 4.0 mm) with max_stitch_length_mm=3.0 -> 4-step masonry stagger.
        wide_params = FillParams(
            fill_method="auto_fill",
            pull_compensation_mm=0.0,
            row_spacing_mm=0.25,
            max_stitch_length_mm=3.0,
            fill_underlay=False,
        )
        wide_runs = generate_rect_stitches((0.0, 0.0, 12.0, 4.0), angle_deg=0, params=wide_params)
        self.assertEqual(len(wide_runs), 1)
        stitches = wide_runs[0].stitches
        for seg_len in _segment_lengths(stitches):
            self.assertLessEqual(seg_len, 3.0 + 1e-6)

        # Group X coordinates by row Y to verify 4-step stagger shifts internal X drops.
        rows_by_y: dict[float, list[float]] = {}
        for s in stitches:
            y_key = round(s.y_mm, 6)
            rows_by_y.setdefault(y_key, []).append(round(s.x_mm, 6))
        y_keys = sorted(rows_by_y.keys())
        self.assertGreaterEqual(len(y_keys), 8)
        internal_drops = [sorted(x for x in rows_by_y[yk] if 0.01 < x < 11.99) for yk in y_keys[:4]]
        self.assertEqual(internal_drops[0], [3.0, 6.0, 9.0])
        self.assertEqual(internal_drops[1], [0.75, 3.75, 6.75, 9.75])
        self.assertEqual(internal_drops[2], [1.5, 4.5, 7.5, 10.5])
        self.assertEqual(internal_drops[3], [2.25, 5.25, 8.25, 11.25])

    def test_ef03_legacy_fill_angles_and_non_square_pixels(self):
        for size in ((2.5, 2.5), (3.5, 1.8)):
            rect = PixelRect(0, 0, size[0], size[1])
            slopes_by_angle: dict[int, list[float]] = {}
            for angle in (0, 45, 90, 135):
                params = FillParams(
                    fill_method="legacy_fill",
                    pull_compensation_mm=0.2,
                    max_stitch_length_mm=2.0,
                    row_spacing_mm=0.25,
                    fill_underlay=False,
                )
                runs = generate_rect_stitches(rect, angle_deg=angle, params=params)
                self.assertEqual(len(runs), 1)
                stitches = runs[0].stitches
                for seg_len in _segment_lengths(stitches):
                    self.assertLessEqual(seg_len, 2.0 + 1e-6)
                for s in stitches:
                    self.assertGreaterEqual(s.x_mm, -0.2 - 1e-6)
                    self.assertLessEqual(s.x_mm, size[0] + 0.2 + 1e-6)
                    self.assertGreaterEqual(s.y_mm, -0.2 - 1e-6)
                    self.assertLessEqual(s.y_mm, size[1] + 0.2 + 1e-6)

                long_slopes = []
                for a, b in itertools.pairwise(stitches):
                    dx = b.x_mm - a.x_mm
                    dy = b.y_mm - a.y_mm
                    if math.hypot(dx, dy) > 0.5 and abs(dx) > 0.2:
                        long_slopes.append(dy / dx)
                slopes_by_angle[angle] = long_slopes

            # Verify 45 deg and 135 deg scanlines have opposite dy/dx signs.
            self.assertTrue(all(m > 0 for m in slopes_by_angle[45]))
            self.assertTrue(all(m < 0 for m in slopes_by_angle[135]))

        # Verify legacy_fill uses even (non-staggered) row splits on 12x4 pixel.
        wide_legacy = generate_rect_stitches(
            (0.0, 0.0, 12.0, 4.0),
            angle_deg=0,
            params=FillParams(
                fill_method="legacy_fill",
                pull_compensation_mm=0.0,
                max_stitch_length_mm=3.0,
                fill_underlay=False,
            ),
        )[0].stitches
        rows_by_y: dict[float, list[float]] = {}
        for s in wide_legacy:
            rows_by_y.setdefault(round(s.y_mm, 6), []).append(round(s.x_mm, 6))
        first_two = [
            sorted(x for x in rows_by_y[yk] if 0.01 < x < 11.99) for yk in sorted(rows_by_y)[:2]
        ]
        self.assertEqual(first_two[0], [3.0, 6.0, 9.0])
        self.assertEqual(first_two[1], [3.0, 6.0, 9.0])

    def test_ef04_corner_tangency_spur_prevention(self):
        rect = PixelRect(0, 0, 2.5, 2.5)
        for angle in (45, 135):
            for method in ("auto_fill", "legacy_fill"):
                params = FillParams(
                    fill_method=method,
                    pull_compensation_mm=0.5,
                    row_spacing_mm=0.25,
                    fill_underlay=True,
                )
                runs = generate_rect_stitches(rect, angle_deg=angle, params=params)
                for run in runs:
                    for s in run.stitches:
                        self.assertGreaterEqual(s.x_mm, -0.5 - 1e-6)
                        self.assertLessEqual(s.x_mm, 2.5 + 0.5 + 1e-6)
                        self.assertGreaterEqual(s.y_mm, -0.5 - 1e-6)
                        self.assertLessEqual(s.y_mm, 2.5 + 0.5 + 1e-6)

        # Direct corner-tangent clip check: line grazing corner (0, 0) has length <= 1e-4 mm.
        clipped = clip_line_to_rect((-1.0, 1.0), (1.0, -1.0), (0.0, 0.0, 2.5, 2.5))
        self.assertIsNotNone(clipped)
        assert clipped is not None
        self.assertLessEqual(
            math.hypot(clipped[1][0] - clipped[0][0], clipped[1][1] - clipped[0][1]), 1e-4
        )

    def test_ef05_underlay_narrow_and_micro_pixel_clamping(self):
        # Narrow (0.5, 2.5): inset = 0.10 -> [0.10, 0.40] x [0.10, 2.40]
        runs_narrow = generate_rect_stitches(
            PixelRect(0, 0, 0.5, 2.5),
            angle_deg=0,
            params=FillParams(fill_method="auto_fill", fill_underlay=True, row_spacing_mm=0.25),
        )
        self.assertEqual(len(runs_narrow), 2)
        self.assertTrue(runs_narrow[0].is_underlay)
        for s in runs_narrow[0].stitches:
            self.assertAlmostEqual(s.x_mm, 0.25, delta=1e-6)
            self.assertGreaterEqual(s.y_mm, 0.10 - 1e-6)
            self.assertLessEqual(s.y_mm, 2.40 + 1e-6)

        # Square narrow (0.6, 0.6): inset = 0.12 -> [0.12, 0.48] (dim 0.36 < 0.75)
        runs_sq_narrow = generate_rect_stitches(
            PixelRect(0, 0, 0.6, 0.6),
            angle_deg=90,
            params=FillParams(fill_method="auto_fill", fill_underlay=True, row_spacing_mm=0.25),
        )
        self.assertEqual(len(runs_sq_narrow), 2)
        self.assertTrue(runs_sq_narrow[0].is_underlay)
        for s in runs_sq_narrow[0].stitches:
            self.assertGreaterEqual(s.x_mm, 0.12 - 1e-6)
            self.assertLessEqual(s.x_mm, 0.48 + 1e-6)
            self.assertGreaterEqual(s.y_mm, 0.12 - 1e-6)
            self.assertLessEqual(s.y_mm, 0.48 + 1e-6)

        # Micro pixel (0.15, 0.15) (< 0.2 mm): skips underlay cleanly without crashing.
        runs_micro = generate_rect_stitches(
            PixelRect(0, 0, 0.15, 0.15),
            angle_deg=0,
            params=FillParams(fill_method="auto_fill", fill_underlay=True, row_spacing_mm=0.25),
        )
        self.assertEqual(len(runs_micro), 1)
        self.assertFalse(runs_micro[0].is_underlay)

    def test_ef06_contour_fill_outward_spiral_and_inward_leg_split(self):
        params = FillParams(
            fill_method="contour_fill",
            pull_compensation_mm=0.25,
            row_spacing_mm=0.25,
            fill_underlay=True,
        )
        runs = generate_rect_stitches(
            PixelRect(0, 0, 2.5, 2.5),
            angle_deg=0,
            params=params,
            entry_hint=(0.0, 0.0),
            exit_hint=(2.5, 2.5),
        )
        self.assertEqual(len(runs), 1)
        self.assertFalse(runs[0].is_underlay)
        pts = runs[0].stitches
        xs = [s.x_mm for s in pts]
        ys = [s.y_mm for s in pts]
        self.assertAlmostEqual(min(xs), -0.25, delta=1e-6)
        self.assertAlmostEqual(max(xs), 2.75, delta=1e-6)
        self.assertAlmostEqual(min(ys), -0.25, delta=1e-6)
        self.assertAlmostEqual(max(ys), 2.75, delta=1e-6)
        # Exit point lies on outer corner nearest exit_hint (2.5, 2.5) -> (2.75, 2.75).
        self.assertAlmostEqual(pts[-1].x_mm, 2.75, delta=1e-6)
        self.assertAlmostEqual(pts[-1].y_mm, 2.75, delta=1e-6)

        # Check rings progress outward after the inward travel leg.
        center = (1.25, 1.25)
        radii = [max(abs(s.x_mm - center[0]), abs(s.y_mm - center[1])) for s in pts]
        min_idx = radii.index(min(radii))
        outward_radii = radii[min_idx:]
        for r_prev, r_next in itertools.pairwise(outward_radii):
            self.assertGreaterEqual(r_next + 1e-9, r_prev)

        # Wide pixel (12.0, 12.0) with max_stitch_length_mm=2.0 -> ALL legs
        # including inward leg <= 2.0.
        wide_runs = generate_rect_stitches(
            (0.0, 0.0, 12.0, 12.0),
            angle_deg=0,
            params=FillParams(
                fill_method="contour_fill",
                pull_compensation_mm=0.0,
                row_spacing_mm=0.25,
                max_stitch_length_mm=2.0,
                fill_underlay=True,
            ),
            entry_hint=(0.0, 0.0),
            exit_hint=(12.0, 12.0),
        )
        self.assertEqual(len(wide_runs), 1)
        for seg_len in _segment_lengths(wide_runs[0].stitches):
            self.assertLessEqual(seg_len, 2.0 + 1e-6)

    def test_ef07_circular_fill_spiral_perimeter_arcs_and_tiny_guard(self):
        for size in ((2.5, 2.5), (4.0, 2.0)):
            w, h = size
            pull = 0.25
            params = FillParams(
                fill_method="circular_fill",
                pull_compensation_mm=pull,
                row_spacing_mm=0.25,
                max_stitch_length_mm=1.5,
                fill_underlay=True,
            )
            runs = generate_rect_stitches(
                PixelRect(0, 0, w, h),
                angle_deg=0,
                params=params,
                entry_hint=(0.0, 0.0),
                exit_hint=(w, h),
            )
            self.assertEqual(len(runs), 1)
            self.assertFalse(runs[0].is_underlay)
            stitches = runs[0].stitches
            for seg_len in _segment_lengths(stitches):
                self.assertLessEqual(seg_len, 1.5 + 1e-6)
            for s in stitches:
                self.assertGreaterEqual(s.x_mm, -pull - 1e-6)
                self.assertLessEqual(s.x_mm, w + pull + 1e-6)
                self.assertGreaterEqual(s.y_mm, -pull - 1e-6)
                self.assertLessEqual(s.y_mm, h + pull + 1e-6)

            # Verify corner coverage reaches expanded corners (R_max region).
            cx, cy = w * 0.5, h * 0.5
            r_max = 0.5 * math.hypot(w + 2 * pull, h + 2 * pull)
            max_r = max(math.hypot(s.x_mm - cx, s.y_mm - cy) for s in stitches)
            self.assertGreaterEqual(max_r, r_max - 0.35)

            # Ensure no interior slash chord jumps across the center once spiral reaches outer edge.
            left_center = False
            reached_outer = False
            hw = 0.5 * (w + 2 * pull)
            hh = 0.5 * (h + 2 * pull)
            for a, b in itertools.pairwise(stitches):
                ra = math.hypot(a.x_mm - cx, a.y_mm - cy)
                if ra <= 0.35 * min(w + 2 * pull, h + 2 * pull):
                    left_center = True
                if left_center and ra > 0.5 * min(w + 2 * pull, h + 2 * pull):
                    reached_outer = True
                if reached_outer and math.hypot(b.x_mm - a.x_mm, b.y_mm - a.y_mm) > 0.8:
                    mid_x = (a.x_mm + b.x_mm) * 0.5
                    mid_y = (a.y_mm + b.y_mm) * 0.5
                    # Normalized L-infinity box radius stays near outer inset perimeter (>= 0.85).
                    norm_box_r = max(abs(mid_x - cx) / hw, abs(mid_y - cy) / hh)
                    self.assertGreater(norm_box_r, 0.85)

        # Tiny (0.15, 0.15) guard terminates cleanly.
        tiny_runs = generate_rect_stitches(
            PixelRect(0, 0, 0.15, 0.15),
            angle_deg=0,
            params=FillParams(fill_method="circular_fill", row_spacing_mm=0.25),
        )
        self.assertEqual(len(tiny_runs), 1)
        self.assertGreater(len(tiny_runs[0].stitches), 0)

    def test_ef08_cross_stitch_consistent_diagonal_order_and_passes(self):
        rect = PixelRect(0, 0, 2.5, 2.5)
        corners = [(0.0, 0.0), (2.5, 0.0), (0.0, 2.5), (2.5, 2.5)]
        margin = min(0.12, 0.08 * 2.5)  # 0.12 mm
        tl = (margin, margin)
        tr = (2.5 - margin, margin)
        bl = (margin, 2.5 - margin)
        br = (2.5 - margin, 2.5 - margin)
        center_r = (round(1.25, 6), round(1.25, 6))
        tl_r = (round(tl[0], 6), round(tl[1], 6))
        tr_r = (round(tr[0], 6), round(tr[1], 6))
        bl_r = (round(bl[0], 6), round(bl[1], 6))
        br_r = (round(br[0], 6), round(br[1], 6))
        corner_map = {
            (0.0, 0.0): tl_r,
            (2.5, 0.0): tr_r,
            (0.0, 2.5): bl_r,
            (2.5, 2.5): br_r,
        }

        unhinted = generate_rect_stitches(
            rect,
            angle_deg=0,
            params=FillParams(
                fill_method="cross_stitch", cross_stitch_passes=1, fill_underlay=True
            ),
        )
        self.assertEqual(len(unhinted), 1)
        pts0 = [(round(s.x_mm, 6), round(s.y_mm, 6)) for s in unhinted[0].stitches]
        self.assertEqual(pts0, [bl_r, tr_r, center_r, br_r, tl_r])

        for entry in corners:
            for exit_pt in corners:
                runs_p1 = generate_rect_stitches(
                    rect,
                    angle_deg=0,
                    params=FillParams(
                        fill_method="cross_stitch",
                        cross_stitch_passes=1,
                        fill_underlay=True,
                    ),
                    entry_hint=entry,
                    exit_hint=exit_pt,
                )
                self.assertEqual(len(runs_p1), 1)
                self.assertFalse(runs_p1[0].is_underlay)
                pts1 = [(round(s.x_mm, 6), round(s.y_mm, 6)) for s in runs_p1[0].stitches]
                for x, y in pts1:
                    self.assertGreaterEqual(x, margin - 1e-6)
                    self.assertLessEqual(x, 2.5 - margin + 1e-6)
                    self.assertGreaterEqual(y, margin - 1e-6)
                    self.assertLessEqual(y, 2.5 - margin + 1e-6)

                self.assertEqual(pts1[0], corner_map[entry])
                self.assertEqual(pts1[-1], corner_map[exit_pt])
                if entry in {(2.5, 0.0), (0.0, 2.5)} and exit_pt in {(0.0, 0.0), (2.5, 2.5)}:
                    self.assertEqual(len(pts1), 5)

                # Under-diagonal (BL <-> TR) ALWAYS precedes top-diagonal (BR <-> TL),
                # and every connector routes through center with zero straight edge lines.
                under_indices = [
                    idx
                    for idx, (a, b) in enumerate(itertools.pairwise(pts1))
                    if {a, b} == {bl_r, tr_r}
                ]
                top_indices = [
                    idx
                    for idx, (a, b) in enumerate(itertools.pairwise(pts1))
                    if {a, b} == {br_r, tl_r}
                ]
                self.assertEqual(len(under_indices), 1)
                self.assertEqual(len(top_indices), 1)
                self.assertLess(under_indices[0], top_indices[0])
                for idx, (a, b) in enumerate(itertools.pairwise(pts1)):
                    self.assertNotEqual(a, b)
                    self.assertNotAlmostEqual(
                        a[0], b[0], places=5, msg=f"Unexpected vertical edge {a} -> {b} in {pts1}"
                    )
                    self.assertNotAlmostEqual(
                        a[1], b[1], places=5, msg=f"Unexpected horizontal edge {a} -> {b} in {pts1}"
                    )
                    if idx not in (under_indices[0], top_indices[0]):
                        self.assertIn(
                            center_r,
                            (a, b),
                            msg=f"Expected center-routed diagonal step, got {a} -> {b} in {pts1}",
                        )

                runs_p2 = generate_rect_stitches(
                    rect,
                    angle_deg=0,
                    params=FillParams(
                        fill_method="cross_stitch",
                        cross_stitch_passes=2,
                        fill_underlay=True,
                    ),
                    entry_hint=entry,
                    exit_hint=exit_pt,
                )
                self.assertGreater(len(runs_p2[0].stitches), len(runs_p1[0].stitches))
                pts2 = [(round(s.x_mm, 6), round(s.y_mm, 6)) for s in runs_p2[0].stitches]
                for a, b in itertools.pairwise(pts2):
                    self.assertNotEqual(a, b)
                    self.assertNotAlmostEqual(a[0], b[0], places=5)
                    self.assertNotAlmostEqual(a[1], b[1], places=5)
                self.assertEqual(pts2[-1], corner_map[exit_pt])

    def test_ef09_running_path_corners_1pt_and_lock_guards(self):
        self.assertEqual(subdivide_running_path([], step_mm=2.5, tolerance_mm=0.2), [])
        self.assertEqual(subdivide_running_path([(5.0, 5.0)], step_mm=2.5), [(5.0, 5.0)])

        l_path = subdivide_running_path([(0.0, 0.0), (10.0, 0.0), (10.0, 10.0)], 2.5, 0.2)
        self.assertIn((10.0, 0.0), l_path)
        for a, b in itertools.pairwise(l_path):
            self.assertLessEqual(math.hypot(b[0] - a[0], b[1] - a[1]), 2.5 + 1e-6)

        # Collinear intermediate vertex simplifies cleanly while tight 90-deg corner stays.
        collinear = subdivide_running_path([(0.0, 0.0), (2.5, 0.0), (5.0, 0.0)], 2.5, 0.2)
        self.assertEqual(collinear, [(0.0, 0.0), (2.5, 0.0), (5.0, 0.0)])
        tight_corner = subdivide_running_path([(0.0, 0.0), (0.2, 0.0), (0.2, 0.2)], 2.5, 0.2)
        self.assertIn((0.2, 0.0), tight_corner)

        # Zero-distance segment & lock guards.
        self.assertEqual(subdivide_segment((3.0, 4.0), (3.0, 4.0), 2.5), [(3.0, 4.0)])
        self.assertEqual(generate_lock_stitches((1.0, 1.0), (1.0, 1.0), (0.4, 0.4)), [])

        tie_in = generate_lock_stitches((0.0, 0.0), (2.0, 0.0), (0.4, 0.4), is_tie_in=True)
        self.assertEqual(len(tie_in), 3)
        self.assertAlmostEqual(tie_in[1][0], 0.16, delta=1e-9)  # <= 0.4 * 0.4 = 0.16 mm
        self.assertAlmostEqual(tie_in[1][1], 0.0, delta=1e-9)

        tie_off = generate_lock_stitches((2.0, 0.0), (4.0, 0.0), (0.4, 0.4), is_tie_in=False)
        self.assertEqual(len(tie_off), 3)
        self.assertAlmostEqual(tie_off[1][0], 2.0 - 0.16, delta=1e-9)

    def test_ef10_walk_rect_perimeter_narrow_inset(self):
        pts = walk_rect_perimeter((0.0, 0.0, 0.2, 2.0), (0.05, 0.2), (0.15, 1.8))
        self.assertGreaterEqual(len(pts), 2)
        for x, y in pts:
            self.assertGreaterEqual(x, 0.05 - 1e-9)
            self.assertLessEqual(x, 0.15 + 1e-9)
            self.assertGreaterEqual(y, 0.05 - 1e-9)
            self.assertLessEqual(y, 1.95 + 1e-9)
            self.assertGreaterEqual(x, 0.0)
            self.assertLessEqual(x, 0.2)
            self.assertGreaterEqual(y, 0.0)
            self.assertLessEqual(y, 2.0)

    def test_model_coalescing_non_mutating_and_stats_parity(self):
        matcher = ThreadMatcher()
        red = matcher.match("#ff0000")
        blue = matcher.match("#0000ff")
        b1 = ColorBlock(
            color_hex="#ff0000",
            thread=red,
            runs=[StitchRun([Stitch(0.0, 0.0), Stitch(2.0, 0.0)], partition_uuid="p1")],
            layer_uuid="L1",
            partition_uuids=("p1",),
        )
        b2 = ColorBlock(
            color_hex="#FF0000",
            thread=red,
            runs=[StitchRun([Stitch(2.2, 0.0), Stitch(4.0, 0.0)], partition_uuid="p2")],
            layer_uuid="L2",
            partition_uuids=("p2",),
        )
        b3 = ColorBlock(
            color_hex="#0000ff",
            thread=blue,
            runs=[
                StitchRun([Stitch(50.0, 10.0), Stitch(52.0, 10.0)], trim_before=True),
                StitchRun([Stitch(80.0, 10.0), Stitch(82.0, 10.0)], trim_before=True),
            ],
            layer_uuid="L3",
            partition_uuids=("p3",),
        )
        plan = StitchPlan(hoop_size_mm=(101.6, 101.6), blocks=[b1, b2, b3])
        coalesced = plan.coalesced_export_blocks()

        # Non-mutating check on plan.blocks.
        self.assertEqual(len(plan.blocks), 3)
        self.assertEqual(len(plan.blocks[0].runs), 1)
        self.assertEqual(len(coalesced), 2)
        self.assertEqual(coalesced[0].partition_uuids, ("p1", "p2"))

        stats = plan.compute_stats()
        self.assertEqual(stats.total_stitches, 8)
        self.assertEqual(sum(b.needle_stitch_count for b in plan.blocks), stats.total_stitches)
        self.assertEqual(sum(b.needle_stitch_count for b in coalesced), stats.total_stitches)
        self.assertEqual(stats.color_changes, 1)
        self.assertEqual(stats.total_trims, 1)
        self.assertFalse(stats.exceeds_hoop)

    def test_brother_pec_64_table_matches_pystitch_and_matcher_cache(self):
        pystitch_pec = [t for t in pystitch.EmbThreadPec.get_thread_set() if t is not None]
        self.assertEqual(len(BROTHER_PEC_THREADS), 64)
        self.assertEqual(len(pystitch_pec), 64)
        for spec, pt in zip(BROTHER_PEC_THREADS, pystitch_pec, strict=True):
            self.assertEqual(spec.hex_color, pt.hex_color().lower())
            self.assertEqual(spec.rgb, (pt.get_red(), pt.get_green(), pt.get_blue()))
            self.assertEqual(spec.name, pt.description)
            self.assertEqual(spec.catalog_number, pt.catalog_number)

        matcher = ThreadMatcher()
        for query in ("#000000", "#ff0000", "#123456", "#00ffff"):
            res1 = matcher.match(query)
            res2 = matcher.match(query.upper())
            self.assertIs(res1, res2)
            self.assertIn(int(res1.catalog_number), range(1, 65))
            self.assertTrue(res1.name)

        preserved = matcher.match("#123456", preserve_color=True)
        self.assertEqual(preserved.hex_color, "#123456")
        self.assertEqual(preserved.rgb, (0x12, 0x34, 0x56))
        self.assertIn(int(preserved.catalog_number), range(1, 65))

    def test_adjacent_pixel_handoff_gap_all_five_modes(self):
        r1 = PixelRect(4, 2, 2.5, 2.5)  # bounds (10.0, 5.0, 12.5, 7.5)
        neighbors = [
            ("horizontal", PixelRect(5, 2, 2.5, 2.5), (12.5, 6.25)),  # (12.5, 5.0, 15.0, 7.5)
            ("vertical", PixelRect(4, 3, 2.5, 2.5), (11.25, 7.5)),  # (10.0, 7.5, 12.5, 10.0)
        ]
        configs = [
            (
                "auto_ul_pull",
                FillParams(fill_method="auto_fill", fill_underlay=True, pull_compensation_mm=0.25),
                0,
            ),
            (
                "auto_no_ul_45",
                FillParams(fill_method="auto_fill", fill_underlay=False, pull_compensation_mm=0.25),
                45,
            ),
            (
                "auto_ul_zero_pull",
                FillParams(fill_method="auto_fill", fill_underlay=True, pull_compensation_mm=0.0),
                90,
            ),
            (
                "legacy_ul_pull",
                FillParams(
                    fill_method="legacy_fill", fill_underlay=True, pull_compensation_mm=0.25
                ),
                45,
            ),
            (
                "legacy_no_ul",
                FillParams(
                    fill_method="legacy_fill", fill_underlay=False, pull_compensation_mm=0.0
                ),
                0,
            ),
            ("contour_pull", FillParams(fill_method="contour_fill", pull_compensation_mm=0.25), 0),
            (
                "contour_zero_pull",
                FillParams(fill_method="contour_fill", pull_compensation_mm=0.0),
                0,
            ),
            (
                "circular_pull",
                FillParams(fill_method="circular_fill", pull_compensation_mm=0.25),
                0,
            ),
            (
                "circular_zero_pull",
                FillParams(fill_method="circular_fill", pull_compensation_mm=0.0),
                0,
            ),
            ("cross_p1", FillParams(fill_method="cross_stitch", cross_stitch_passes=1), 0),
            ("cross_p2", FillParams(fill_method="cross_stitch", cross_stitch_passes=2), 0),
        ]
        for orientation, r2, seam_mid in neighbors:
            for label, params, angle in configs:
                with self.subTest(orientation=orientation, config=label):
                    runs1 = generate_rect_stitches(
                        r1, angle_deg=angle, params=params, exit_hint=seam_mid
                    )
                    self.assertTrue(runs1)
                    prev_end = (runs1[-1].stitches[-1].x_mm, runs1[-1].stitches[-1].y_mm)
                    runs2 = generate_rect_stitches(
                        r2, angle_deg=angle, params=params, entry_hint=prev_end
                    )
                    self.assertTrue(runs2)
                    next_start = (runs2[0].stitches[0].x_mm, runs2[0].stitches[0].y_mm)
                    gap = math.hypot(next_start[0] - prev_end[0], next_start[1] - prev_end[1])
                    self.assertLessEqual(gap, 0.35 + 1e-6)

    def test_simplify_polyline_subspan_across_low_amplitude_sharp_corner(self):
        # Vertex (5.0, 0.25) is within <= 0.15 mm of outer chord (0,0)->(10,0.30),
        # but deviates > 0.15 mm on sub-span (0,0)->(10,0.15) preceding sharp corner (10,0.15).
        pts = [(0.0, 0.0), (5.0, 0.25), (10.0, 0.15), (10.0, 0.30)]
        simplified = subdivide_running_path(pts, step_mm=20.0, tolerance_mm=0.15)
        self.assertIn((5.0, 0.25), simplified)
        self.assertIn((10.0, 0.15), simplified)

    def test_normalize_hex_custom_thread_matcher_and_empty_plan_stats(self):
        self.assertEqual(normalize_hex_color("#a3f"), "#aa33ff")
        self.assertEqual(normalize_hex_color("FF0080"), "#ff0080")
        self.assertEqual(normalize_hex_color("#801234AB"), "#1234ab")
        for bad in ("", "#12345", "not-hex", "#gggggg"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Invalid hex color"):
                normalize_hex_color(bad)

        with self.assertRaisesRegex(ValueError, "at least one ThreadSpec"):
            ThreadMatcher(chart=())

        custom_chart = (
            ThreadSpec("#112233", (0x11, 0x22, 0x33), "Dark", "901", "Custom", "Test"),
            ThreadSpec("#eeeeee", (0xEE, 0xEE, 0xEE), "Light", "902", "Custom", "Test"),
        )
        custom_matcher = ThreadMatcher(chart=custom_chart)
        dark = custom_matcher.match("#000")
        light = custom_matcher.match("#80ffffff")
        self.assertEqual(dark.catalog_number, "901")
        self.assertEqual(light.catalog_number, "902")
        self.assertIs(custom_matcher.match("#000000"), dark)

        empty_plan = StitchPlan(hoop_size_mm=(101.6, 101.6), blocks=[])
        stats = empty_plan.compute_stats()
        self.assertEqual(stats.total_stitches, 0)
        self.assertEqual(stats.total_trims, 0)
        self.assertEqual(stats.total_jumps, 0)
        self.assertEqual(stats.color_changes, 0)
        self.assertEqual(stats.total_thread_length_mm, 0.0)
        self.assertEqual(stats.estimated_duration_sec, 0.0)
        self.assertIsNone(stats.bounds_mm)
        self.assertFalse(stats.exceeds_hoop)

    def test_min_stitch_length_floor_and_large_circular_fill_completion(self) -> None:
        """Tiny max_stitch_length_mm respects 0.2 mm floor and large spirals reach all corners."""
        small_rect = PixelRect(0, 0, 2.0, 2.0)
        for method in ("auto_fill", "legacy_fill", "contour_fill", "circular_fill", "cross_stitch"):
            with self.subTest(fill_method=method):
                runs = generate_rect_stitches(
                    small_rect,
                    angle_deg=0.0,
                    params=FillParams(
                        fill_method=method,
                        max_stitch_length_mm=1e-6,
                        fill_underlay=False,
                    ),
                )
                total = sum(len(r.stitches) for r in runs)
                self.assertGreater(total, 0)
                self.assertLess(total, 5000)

        huge_rect = PixelRect(0, 0, 100.0, 100.0)
        circular_runs = generate_rect_stitches(
            huge_rect,
            angle_deg=0.0,
            params=FillParams(
                fill_method="circular_fill",
                row_spacing_mm=0.25,
                max_stitch_length_mm=1000.0,
            ),
        )
        xs: list[float] = []
        ys: list[float] = []
        for run in circular_runs:
            for stitch in run.stitches:
                xs.append(stitch.x_mm)
                ys.append(stitch.y_mm)
        self.assertGreater(max(xs), 95.0)
        self.assertLess(min(xs), 5.0)
        self.assertGreater(max(ys), 95.0)
        self.assertLess(min(ys), 5.0)

    def test_ef11_walk_rect_perimeter_max_inset_012_diagonal_band1(self) -> None:
        pts_a = walk_rect_perimeter((0.0, 0.0, 2.5, 2.5), (0.0, 0.0), (2.5, 2.5))
        pts_b = walk_rect_perimeter((2.5, 2.5, 5.0, 5.0), (2.5, 2.5), (5.0, 5.0))
        self.assertGreaterEqual(len(pts_a), 2)
        self.assertGreaterEqual(len(pts_b), 2)
        exit_a = pts_a[-1]
        entry_b = pts_b[0]
        self.assertAlmostEqual(exit_a[0], 2.38, delta=1e-9)
        self.assertAlmostEqual(exit_a[1], 2.38, delta=1e-9)
        self.assertAlmostEqual(entry_b[0], 2.62, delta=1e-9)
        self.assertAlmostEqual(entry_b[1], 2.62, delta=1e-9)
        corner_gap = math.hypot(entry_b[0] - exit_a[0], entry_b[1] - exit_a[1])
        self.assertLessEqual(corner_gap, 0.35)

    def test_ef12_generate_rect_stitches_exit_bounds_clamping_with_and_without_underlay(
        self,
    ) -> None:
        rect = PixelRect(0, 0, 2.5, 2.5)
        next_bounds = (2.5, 0.0, 5.0, 2.5)
        for fill_underlay in (False, True):
            with self.subTest(fill_underlay=fill_underlay):
                params = FillParams(
                    fill_method="auto_fill",
                    fill_underlay=fill_underlay,
                    pull_compensation_mm=0.0,
                )
                runs = generate_rect_stitches(
                    rect,
                    angle_deg=0,
                    params=params,
                    exit_hint=(3.75, 1.25),
                    exit_bounds=next_bounds,
                )
                self.assertTrue(runs)
                last_stitch = runs[-1].stitches[-1]
                self.assertGreaterEqual(last_stitch.x_mm, 2.38 - 1e-6)
                self.assertTrue(
                    last_stitch.y_mm <= 0.25 or last_stitch.y_mm >= 2.25,
                    msg=f"Unexpected midpoint detour y={last_stitch.y_mm}",
                )

        # When pull_compensation_mm > 0 pushes top_pts[-1] into exit_bounds,
        # _clamp_point_to_rect(top_pts[-1], exit_bounds) == top_pts[-1] (dist == 0 <= 0.15)
        # so no perimeter walk toward exit_hint=(3.75, 1.25) is appended.
        pull_params = FillParams(
            fill_method="auto_fill",
            fill_underlay=False,
            pull_compensation_mm=0.25,
            row_spacing_mm=0.25,
        )
        clamped_runs = generate_rect_stitches(
            rect,
            angle_deg=0,
            params=pull_params,
            entry_hint=(2.5, 0.125),
            exit_hint=(3.75, 1.25),
            exit_bounds=next_bounds,
        )
        unclamped_runs = generate_rect_stitches(
            rect,
            angle_deg=0,
            params=pull_params,
            entry_hint=(2.5, 0.125),
            exit_hint=(3.75, 1.25),
            exit_bounds=None,
        )
        clamped_last = clamped_runs[-1].stitches[-1]
        self.assertAlmostEqual(clamped_last.x_mm, 2.75, delta=1e-6)
        self.assertAlmostEqual(clamped_last.y_mm, 2.375, delta=1e-6)
        self.assertEqual(len(clamped_runs[-1].stitches), len(unclamped_runs[-1].stitches) - 2)

    def test_ef13_contour_fill_exit_anchored_spiral_eliminates_diagonals_and_retrace(self) -> None:
        """Exit-anchored spiral removes diagonal step-outs and outer-perimeter retrace."""
        params = FillParams(
            fill_method="contour_fill",
            pull_compensation_mm=0.0,
            row_spacing_mm=0.25,
        )
        rect = PixelRect(0, 0, 2.5, 2.5)
        corners = ((0.0, 0.0), (2.5, 0.0), (2.5, 2.5), (0.0, 2.5))
        for exit_pt in corners:
            with self.subTest(exit_pt=exit_pt):
                runs = generate_rect_stitches(
                    rect,
                    angle_deg=0,
                    params=params,
                    entry_hint=(0.0, 0.0),
                    exit_hint=exit_pt,
                )
                self.assertEqual(len(runs), 1)
                stitches = runs[0].stitches
                self.assertEqual(len(stitches), 22)
                self.assertAlmostEqual(stitches[0].x_mm, 0.0, delta=1e-6)
                self.assertAlmostEqual(stitches[0].y_mm, 0.0, delta=1e-6)
                self.assertAlmostEqual(stitches[-1].x_mm, exit_pt[0], delta=1e-6)
                self.assertAlmostEqual(stitches[-1].y_mm, exit_pt[1], delta=1e-6)

                # After the single buried inward leg (stitches[0] -> stitches[1]),
                # every spiral segment must be strictly axis-aligned (no diagonal step-outs).
                spiral_pts = [(s.x_mm, s.y_mm) for s in stitches[1:]]
                for a, b in itertools.pairwise(spiral_pts):
                    dx = abs(b[0] - a[0])
                    dy = abs(b[1] - a[1])
                    self.assertTrue(
                        dx <= 1e-6 or dy <= 1e-6,
                        msg=f"Diagonal step found in spiral: {a} -> {b}",
                    )

                # No outer perimeter edge is stitched twice.
                outer_edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
                for a, b in itertools.pairwise(spiral_pts):
                    on_outer = (
                        (abs(a[0]) <= 1e-6 and abs(b[0]) <= 1e-6)
                        or (abs(a[0] - 2.5) <= 1e-6 and abs(b[0] - 2.5) <= 1e-6)
                        or (abs(a[1]) <= 1e-6 and abs(b[1]) <= 1e-6)
                        or (abs(a[1] - 2.5) <= 1e-6 and abs(b[1] - 2.5) <= 1e-6)
                    )
                    if on_outer:
                        edge_key = tuple(
                            sorted(
                                ((round(a[0], 5), round(a[1], 5)), (round(b[0], 5), round(b[1], 5)))
                            )
                        )
                        self.assertNotIn(
                            edge_key, outer_edges, msg=f"Duplicate outer edge {edge_key}"
                        )
                        outer_edges.append(edge_key)

    def test_ef14_contour_fill_nonsquare_micro_core_single_ring_and_boundary_entry(self) -> None:
        """Verifies non-square pixels, degenerate micro-cores, small pixels, and boundary entry."""
        base_params = FillParams(
            fill_method="contour_fill",
            pull_compensation_mm=0.0,
            row_spacing_mm=0.25,
        )
        # 1. Non-square pixels across all 4 exit corners stay axis-aligned after inward leg.
        for size in ((4.0, 2.0), (2.0, 4.0)):
            w, h = size
            corners = ((0.0, 0.0), (w, 0.0), (w, h), (0.0, h))
            for exit_pt in corners:
                with self.subTest(size=size, exit_pt=exit_pt):
                    runs = generate_rect_stitches(
                        (0.0, 0.0, w, h),
                        angle_deg=0,
                        params=base_params,
                        entry_hint=(0.0, 0.0),
                        exit_hint=exit_pt,
                    )
                    self.assertEqual(len(runs), 1)
                    stitches = runs[0].stitches
                    self.assertAlmostEqual(stitches[-1].x_mm, exit_pt[0], delta=1e-6)
                    self.assertAlmostEqual(stitches[-1].y_mm, exit_pt[1], delta=1e-6)
                    self.assertAlmostEqual(min(s.x_mm for s in stitches), 0.0, delta=1e-6)
                    self.assertAlmostEqual(max(s.x_mm for s in stitches), w, delta=1e-6)
                    self.assertAlmostEqual(min(s.y_mm for s in stitches), 0.0, delta=1e-6)
                    self.assertAlmostEqual(max(s.y_mm for s in stitches), h, delta=1e-6)
                    for a, b in itertools.pairwise(stitches[1:]):
                        self.assertTrue(
                            abs(b.x_mm - a.x_mm) <= 1e-6 or abs(b.y_mm - a.y_mm) <= 1e-6
                        )

        # 2. Square micro-core (2.65 x 2.65 mm -> 0.15 mm remnant) collapses to center anchor.
        square_core_runs = generate_rect_stitches(
            (0.0, 0.0, 2.65, 2.65),
            angle_deg=0,
            params=base_params,
            entry_hint=(0.0, 0.0),
            exit_hint=(2.65, 2.65),
        )
        square_pts = square_core_runs[0].stitches
        for seg_len in _segment_lengths(square_pts):
            self.assertGreaterEqual(seg_len, 0.25 - 1e-6)
        self.assertTrue(
            any(abs(s.x_mm - 1.325) <= 1e-6 and abs(s.y_mm - 1.325) <= 1e-6 for s in square_pts)
        )

        # 3. Elongated micro-core (4.0 x 2.65 mm) emits horizontal centerline without 0.15 mm box.
        elong_runs = generate_rect_stitches(
            (0.0, 0.0, 4.0, 2.65),
            angle_deg=0,
            params=base_params,
            entry_hint=(0.0, 0.0),
            exit_hint=(4.0, 2.65),
        )
        elong_pts = elong_runs[0].stitches
        for seg_len in _segment_lengths(elong_pts):
            self.assertGreaterEqual(seg_len, 0.25 - 1e-6)
        centerline_pts = [s for s in elong_pts if abs(s.y_mm - 1.325) <= 1e-6]
        self.assertGreaterEqual(len(centerline_pts), 2)

        # 4. Single-ring (0.50), single-ring + center anchor (0.65), and 0-ring micro-pixel (0.15).
        for exit_pt in ((0.0, 0.0), (0.50, 0.0), (0.50, 0.50)):
            r_one = generate_rect_stitches(
                (0.0, 0.0, 0.50, 0.50),
                angle_deg=0,
                params=base_params,
                entry_hint=(0.0, 0.0),
                exit_hint=exit_pt,
            )[0].stitches
            self.assertAlmostEqual(r_one[-1].x_mm, exit_pt[0], delta=1e-6)
            self.assertAlmostEqual(r_one[-1].y_mm, exit_pt[1], delta=1e-6)

        r_anchor = generate_rect_stitches(
            (0.0, 0.0, 0.65, 0.65),
            angle_deg=0,
            params=base_params,
            entry_hint=(0.0, 0.0),
            exit_hint=(0.65, 0.65),
        )[0].stitches
        self.assertTrue(
            any(abs(s.x_mm - 0.325) <= 1e-6 and abs(s.y_mm - 0.325) <= 1e-6 for s in r_anchor)
        )

        r_micro = generate_rect_stitches(
            (0.0, 0.0, 0.15, 0.15),
            angle_deg=0,
            params=base_params,
            entry_hint=(0.0, 0.0),
            exit_hint=(0.15, 0.15),
        )[0].stitches
        self.assertEqual(len(r_micro), 2)

        # 5. Mid-edge boundary entry with pull_compensation_mm > 0 launches inward directly.
        pull_params = FillParams(
            fill_method="contour_fill",
            pull_compensation_mm=0.25,
            row_spacing_mm=0.25,
        )
        boundary_runs = generate_rect_stitches(
            PixelRect(0, 0, 2.5, 2.5),
            angle_deg=0,
            params=pull_params,
            entry_hint=(0.5, -0.25),
            exit_hint=(2.5, 2.5),
        )[0].stitches
        self.assertAlmostEqual(boundary_runs[0].x_mm, 0.5, delta=1e-6)
        self.assertAlmostEqual(boundary_runs[0].y_mm, -0.25, delta=1e-6)
        # Second stitch should be on the innermost ring corner (1.5, 1.5), not (-0.25, -0.25).
        self.assertAlmostEqual(boundary_runs[1].x_mm, 1.5, delta=1e-6)
        self.assertAlmostEqual(boundary_runs[1].y_mm, 1.5, delta=1e-6)


if __name__ == "__main__":
    unittest.main()
