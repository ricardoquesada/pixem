import os
import random
import sys
import time
import unittest
from itertools import pairwise
from unittest.mock import patch

# Ensure src is in path
sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtGui import QColor, QImage

from image_parser import ImageParser
from path_finder import PathFinder, _build_same_color_vertex_adj, _pixel_corners
from shape import Path, Rect


class TestPathFinder(unittest.TestCase):
    def setUp(self):
        # Create a simple 5x5 image
        # . . . . .
        # . # # # .
        # . # . # .
        # . # # # .
        # . . . . .
        # # = colored pixel (e.g. red)
        # . = transparent or different color

        self.width = 5
        self.height = 5
        self.image = QImage(self.width, self.height, QImage.Format_ARGB32)
        self.image.fill(QColor("transparent"))

        self.color = QColor("red")
        self.color_int = self.color.rgba() & 0xFFFFFF

        # Draw a box
        for x in range(1, 4):
            self.image.setPixelColor(x, 1, self.color)  # Top
            self.image.setPixelColor(x, 3, self.color)  # Bottom

        self.image.setPixelColor(1, 2, self.color)  # Left
        self.image.setPixelColor(3, 2, self.color)  # Right

        self.pf = PathFinder(self.image)

    def test_initialization(self):
        # Verify internal matrix
        color = self.pf.get_pixel_color(1, 1)
        self.assertEqual(color, self.color_int)

        transparent_color = self.pf.get_pixel_color(0, 0)
        self.assertEqual(transparent_color, -1)

    def test_find_shortest_path_simple(self):
        # Path from (1,1) to (3,1) along top edge
        # Note: Nodes in graph are vertices of pixels.
        # Pixel at (x,y) has top-left vertex (x,y).
        # Vertices are grid points.

        # Find path from top-left of pixel (1,1) to top-right of pixel (3,1) which is vertex (4,1)?
        # Let's check logic: Graph nodes are (x,y).
        # is_solid(x, y) checks pixel at x,y.
        # Edges connect vertices if adjacent pixels are solid.

        start = (1, 1)
        end = (4, 1)
        path = self.pf.find_shortest_pixel_path(self.color_int, start, end, use_weights=False)

        self.assertIsNotNone(path)
        # Path should be straight line: (1,1) -> (2,1) -> (3,1) -> (4,1)
        self.assertEqual(path, [(1, 1), (2, 1), (3, 1), (4, 1)])

    def test_find_shortest_path_around(self):
        # Path from (1,2) to (3,2)
        # Block direct path by ensuring no solid pixels adjacent to the line seg
        # (2,2) is transparent.
        # Also limit (2,1) and (2,3) to be transparent to remove "edges" for (2,2)

        self.image.setPixelColor(2, 1, QColor("transparent"))

        # Re-init pathfinder with new image
        self.pf = PathFinder(self.image)

        start = (1, 2)
        end = (4, 2)
        path = self.pf.find_shortest_pixel_path(self.color_int, start, end, use_weights=False)

        self.assertIsNotNone(path)
        # It must take more than direct steps
        self.assertGreater(len(path), 4)

    def test_simplify_path(self):
        # Straight line path
        path = [(1, 1), (2, 1), (3, 1), (4, 1)]
        points = self.pf.simplify_path_to_points(path)

        # Should simplify to Start and End only
        self.assertEqual(len(points), 2)
        self.assertEqual((points[0].x, points[0].y), (1, 1))
        self.assertEqual((points[-1].x, points[-1].y), (4, 1))

        # L-shape path: (1,1) -> (2,1) -> (2,2)
        path_l = [(1, 1), (2, 1), (2, 2)]
        points_l = self.pf.simplify_path_to_points(path_l)

        # Start, Corner, End
        self.assertEqual(len(points_l), 3)
        self.assertEqual((points_l[0].x, points_l[0].y), (1, 1))
        self.assertEqual((points_l[1].x, points_l[1].y), (2, 1))
        self.assertEqual((points_l[2].x, points_l[2].y), (2, 2))

    def test_remove_redundant_points(self):
        # A path that starts "inside" the start pixel vertices
        # Pixel (1,1) has vertices (1,1), (2,1), (1,2), (2,2).

        # Path: (1,1) -> (2,1) -> (3,1)
        # (1,1) is vertex of pixel (1,1)
        # (2,1) is vertex of pixel (1,1) (and (2,1))
        # (3,1) is NOT vertex of pixel (1,1)

        # Start pixel is defined by first point in path usually?
        # remove_redundant_points_from_start_and_end_nodes infers the start
        # pixel from node_path[0].
        # Wait, the method says:
        # "Define the vertices for the start and end pixels based on the path"
        # sx, sy = node_path[0] implies start pixel is at x=sx, y=sy?
        # Actually logic is: start_pixel_vertices = (sx, sy) ... (sx+1, sy+1).
        # This assumes node_path[0] IS the top-left of the start pixel.
        # But a path can start at any corner of the pixel.
        # This logic seems to assume specific graph construction where nodes align with top-left?
        # Let's test with the logic as implemented.

        path = [(1, 1), (2, 1), (3, 1)]
        refined = self.pf.remove_redundant_points_from_start_and_end_nodes(path)

        # (2,1) is still part of start pixel (1,1) verts.
        # (3,1) is not.
        # So "exit point" is (2,1).
        # Expected: [(2,1), (3,1)]?
        # Let's trace:
        # start_idx starts at 0.
        # i=0, p=(1,1). in start_verts? Yes. start_idx=0.
        # i=1, p=(2,1). in start_verts? Yes. start_idx=1.
        # i=2, p=(3,1). in start_verts? No (assuming 3,1 is not in set {(1,1)..(2,2)}). break.
        # So start_idx = 1.
        # Path becomes path[1:] -> [(2,1), (3,1)].

        self.assertEqual(refined, [(2, 1), (3, 1)])

    def test_optimize_route_single_contiguous(self):
        # A simple contiguous horizontal line of 3 pixels
        rects = [Rect(1, 1), Rect(2, 1), Rect(3, 1)]
        optimized = self.pf.optimize_route(self.color_int, rects)

        # Verify that it returns exactly 3 Rect shapes in order (1,1)->(2,1)->(3,1)
        self.assertEqual(len(optimized), 3)
        self.assertTrue(all(isinstance(s, Rect) for s in optimized))
        self.assertEqual(optimized[0].x, 1)
        self.assertEqual(optimized[1].x, 2)
        self.assertEqual(optimized[2].x, 3)

    def test_optimize_route_two_islands(self):
        # Two separate blocks of pixels: (1,1) and (3,1) with a gap at (2,1)
        rects = [Rect(1, 1), Rect(3, 1)]
        optimized = self.pf.optimize_route(self.color_int, rects)

        # Should contain Rect(1,1), a Path connecting them, and Rect(3,1)
        self.assertEqual(len(optimized), 3)
        self.assertIsInstance(optimized[0], Rect)
        self.assertEqual((optimized[0].x, optimized[0].y), (1, 1))
        self.assertIsInstance(optimized[1], Path)
        self.assertIsInstance(optimized[2], Rect)
        self.assertEqual((optimized[2].x, optimized[2].y), (3, 1))

    def test_optimize_route_solid_3x3_and_4x4_orthogonal_zero_paths(self):
        rng = random.Random(42)
        for size in (3, 4):
            img = QImage(size, size, QImage.Format_ARGB32)
            img.fill(QColor("red"))
            pf = PathFinder(img)
            rects: list[Rect] = []
            expected_coords: set[tuple[int, int]] = set()
            for y in range(size):
                for x in range(size):
                    rects.append(Rect(x, y))
                    expected_coords.add((x, y))
            rng.shuffle(rects)

            optimized = pf.optimize_route(self.color_int, rects)
            self.assertEqual(len(optimized), size * size)
            self.assertTrue(all(isinstance(s, Rect) for s in optimized))

            out_coords = [(r.x, r.y) for r in optimized]
            self.assertEqual(set(out_coords), expected_coords)
            for a, b in pairwise(out_coords):
                self.assertEqual(abs(b[0] - a[0]) + abs(b[1] - a[1]), 1)

    def test_optimize_route_pattern_2_bridge_reduction_and_rect_integrity(self):
        pattern_path = os.path.join(os.path.dirname(__file__), "test_pattern_2_multi_color_.png")
        img = QImage(pattern_path)
        self.assertFalse(img.isNull())
        pf = PathFinder(img)

        black = 0x000000
        rects: list[Rect] = []
        for y in range(img.height()):
            for x in range(img.width()):
                if pf.get_pixel_color(x, y) == black:
                    rects.append(Rect(x, y))
        self.assertGreater(len(rects), 0)

        optimized = pf.optimize_route(black, rects)
        out_rects = [s for s in optimized if isinstance(s, Rect)]
        self.assertEqual(len(out_rects), len(rects))
        self.assertEqual({(r.x, r.y) for r in out_rects}, {(r.x, r.y) for r in rects})

        path_steps = 0
        for s in optimized:
            if isinstance(s, Path):
                for a, b in pairwise(s.path):
                    path_steps += abs(b.x - a.x) + abs(b.y - a.y)
        # Legacy baseline was 263 steps; require > 50% reduction (< 130 steps).
        self.assertLess(path_steps, 130)

        # Determinism under reversed input order.
        optimized_rev = pf.optimize_route(black, list(reversed(rects)))
        self.assertEqual(optimized, optimized_rev)

    def test_optimize_route_bridge_policy_and_three_tier_float_weights(self):
        # 5x3 image:
        # Row 0: .  #fe0000 #fe0000 #fe0000 .   (near-red foreign corridor, delta_e < 1.0)
        # Row 1: R     .       .       .    R   (Red islands at (0, 1) and (4, 1))
        # Row 2: .  #0000ff #0000ff #0000ff .   (Blue covered corridor)
        img = QImage(5, 3, QImage.Format_ARGB32)
        img.fill(QColor("transparent"))
        red = QColor(0xFF, 0x00, 0x00)
        near_red = QColor(0xFE, 0x00, 0x00)
        blue = QColor(0x00, 0x00, 0xFF)
        img.setPixelColor(0, 1, red)
        img.setPixelColor(4, 1, red)
        for x in range(1, 4):
            img.setPixelColor(x, 0, near_red)
            img.setPixelColor(x, 2, blue)

        pf = PathFinder(img)
        rects = [Rect(0, 1), Rect(4, 1)]

        # Case A: default (no covered_colors, allow_foreign_bridges=False) -> 0 Paths
        out_a = pf.optimize_route(0xFF0000, rects)
        self.assertEqual(len(out_a), 2)
        self.assertTrue(all(isinstance(s, Rect) for s in out_a))

        # Case B: covered_colors={blue}, allow_foreign_bridges=False -> bottom corridor
        out_b = pf.optimize_route(0xFF0000, rects, covered_colors={0x0000FF})
        self.assertEqual(len(out_b), 3)
        self.assertIsInstance(out_b[1], Path)
        self.assertTrue(all(pt.y in {2, 3} for pt in out_b[1].path))

        # Case C: covered_colors={blue}, allow_foreign_bridges=True -> 1.15 still beats 1.2
        out_c = pf.optimize_route(
            0xFF0000, rects, covered_colors={0x0000FF}, allow_foreign_bridges=True
        )
        self.assertEqual(len(out_c), 3)
        self.assertIsInstance(out_c[1], Path)
        self.assertTrue(all(pt.y in {2, 3} for pt in out_c[1].path))

        # Case D: two already-stitched corridors (#ee1111 vs #00ff00) -> least-contrasting wins
        img_d = QImage(5, 3, QImage.Format_ARGB32)
        img_d.fill(QColor("transparent"))
        img_d.setPixelColor(0, 1, red)
        img_d.setPixelColor(4, 1, red)
        for x in range(1, 4):
            img_d.setPixelColor(x, 0, QColor(0xEE, 0x11, 0x11))
            img_d.setPixelColor(x, 2, QColor(0x00, 0xFF, 0x00))
        pf_d = PathFinder(img_d)
        out_d = pf_d.optimize_route(0xFF0000, rects, allow_foreign_bridges=True)
        self.assertEqual(len(out_d), 3)
        self.assertIsInstance(out_d[1], Path)
        self.assertTrue(all(pt.y in {0, 1} for pt in out_d[1].path))

    def test_optimize_route_transparent_gaps_open_tsp_and_walkable_beats_jump(self):
        red = QColor("red")
        blue = QColor("blue")

        # 3 disconnected islands at (0, 0), (9, 0), (11, 0) over transparent background:
        # Open-TSP must cluster the close pair (9, 0) <-> (11, 0) consecutively.
        img2 = QImage(12, 2, QImage.Format_ARGB32)
        img2.fill(QColor("transparent"))
        for x in (0, 9, 11):
            img2.setPixelColor(x, 0, red)
        pf2 = PathFinder(img2)
        out = pf2.optimize_route(0xFF0000, [Rect(11, 0), Rect(0, 0), Rect(9, 0)])
        self.assertEqual(len(out), 3)
        self.assertTrue(all(isinstance(s, Rect) for s in out))
        coords = [(r.x, r.y) for r in out]
        idx_9 = coords.index((9, 0))
        idx_11 = coords.index((11, 0))
        self.assertEqual(abs(idx_9 - idx_11), 1)

        # Add a covered_colors bridge connecting (0, 0) <-> (6, 0) while leaving
        # (11, 0) isolated over transparent cells: walkable pair groups first.
        img3 = QImage(12, 2, QImage.Format_ARGB32)
        img3.fill(QColor("transparent"))
        for x in (0, 6, 11):
            img3.setPixelColor(x, 0, red)
        for x in range(7):
            img3.setPixelColor(x, 1, blue)
        pf3 = PathFinder(img3)
        out3 = pf3.optimize_route(0xFF0000, [Rect(11, 0), Rect(0, 0), Rect(6, 0)], {0x0000FF})
        self.assertEqual(len(out3), 4)
        self.assertEqual((out3[0].x, out3[0].y), (0, 0))
        self.assertIsInstance(out3[1], Path)
        self.assertEqual((out3[2].x, out3[2].y), (6, 0))
        self.assertEqual((out3[3].x, out3[3].y), (11, 0))

    def test_optimize_route_edge_cases_empty_single_duplicates_negative_color_and_oob(self):
        # Empty rects
        self.assertEqual(self.pf.optimize_route(self.color_int, []), [])

        # Single pixel skips building vadj_w
        single = self.pf.optimize_route(self.color_int, [Rect(1, 1)])
        self.assertEqual(single, [Rect(1, 1)])
        self.assertEqual(self.pf._weighted_vertex_adj, {})

        # Duplicate rects deduplicated cleanly
        dups = self.pf.optimize_route(self.color_int, [Rect(1, 1), Rect(1, 1), Rect(2, 1)])
        self.assertEqual(dups, [Rect(1, 1), Rect(2, 1)])

        # color == -1 (unset Partition.color) must reject transparent (-1) first and not crash
        img_neg = QImage(5, 1, QImage.Format_ARGB32)
        img_neg.fill(QColor("transparent"))
        img_neg.setPixelColor(0, 0, QColor("red"))
        img_neg.setPixelColor(4, 0, QColor("red"))
        pf_neg = PathFinder(img_neg)
        out_neg_false = pf_neg.optimize_route(
            -1, [Rect(0, 0), Rect(4, 0)], allow_foreign_bridges=False
        )
        self.assertEqual(out_neg_false, [Rect(0, 0), Rect(4, 0)])
        out_neg_true = pf_neg.optimize_route(
            -1, [Rect(0, 0), Rect(4, 0)], allow_foreign_bridges=True
        )
        self.assertEqual(out_neg_true, [Rect(0, 0), Rect(4, 0)])

        # color == -1 with opaque foreign pixels bridges at flat 1.2 without coloraide crash
        img_neg_opaque = QImage(5, 1, QImage.Format_ARGB32)
        img_neg_opaque.fill(QColor("blue"))
        img_neg_opaque.setPixelColor(0, 0, QColor("red"))
        img_neg_opaque.setPixelColor(4, 0, QColor("red"))
        pf_neg_opaque = PathFinder(img_neg_opaque)
        out_neg_bridge = pf_neg_opaque.optimize_route(
            -1, [Rect(0, 0), Rect(4, 0)], allow_foreign_bridges=True
        )
        self.assertEqual(len(out_neg_bridge), 3)
        self.assertIsInstance(out_neg_bridge[1], Path)

        # Transparent / OOB Rect coordinates do not raise KeyError
        oob_out = self.pf.optimize_route(
            self.color_int, [Rect(-2, -2), Rect(-1, -2), Rect(0, 0), Rect(100, 100)]
        )
        oob_rects = [s for s in oob_out if isinstance(s, Rect)]
        self.assertEqual(len(oob_rects), 4)
        self.assertEqual({(r.x, r.y) for r in oob_rects}, {(-2, -2), (-1, -2), (0, 0), (100, 100)})

    def test_optimize_route_many_components_k_gt_64(self):
        img = QImage(28, 28, QImage.Format_ARGB32)
        img.fill(QColor("transparent"))
        red = QColor("red")
        rects: list[Rect] = []
        # 8x9 = 72 disconnected 1-pixel islands at even coordinates (K > 64 and K > 32)
        for iy in range(9):
            for ix in range(8):
                x, y = 2 * ix, 2 * iy
                img.setPixelColor(x, y, red)
                rects.append(Rect(x, y))

        pf = PathFinder(img)
        t0 = time.perf_counter()
        optimized = pf.optimize_route(0xFF0000, rects)
        elapsed = time.perf_counter() - t0

        self.assertLess(elapsed, 0.5)
        self.assertEqual(len(optimized), 72)
        self.assertTrue(all(isinstance(s, Rect) for s in optimized))
        self.assertEqual({(r.x, r.y) for r in optimized}, {(r.x, r.y) for r in rects})

    def test_order_components_open_tsp_multi_reversal_refreshes_row_a1(self):
        # k = 7: multi-start NN produces [6, 3, 5, 4, 0, 2, 1] (cost 310.0).
        # In the interior 2-Opt pass at a = 1, two reversals fire cleanly to reach
        # cost 230.0; stale row_a1 would trigger a third reversal spiking to 10300.0.
        cost_matrix_k7 = [
            [0.0, 200.0, 80.0, 30.0, 80.0, 50.0, 120.0],
            [200.0, 0.0, 120.0, 200.0, 80.0, 20.0, 120.0],
            [80.0, 120.0, 0.0, 30.0, 10000.0, 20.0, 120.0],
            [30.0, 200.0, 30.0, 0.0, 20.0, 10.0, 10.0],
            [80.0, 80.0, 10000.0, 20.0, 0.0, 10.0, 120.0],
            [50.0, 20.0, 20.0, 10.0, 10.0, 0.0, 50.0],
            [120.0, 120.0, 120.0, 10.0, 120.0, 50.0, 0.0],
        ]
        blocks_k7 = [{(i * 10, 0)} for i in range(7)]
        with patch.object(
            PathFinder, "_build_component_cost_matrix", autospec=True, return_value=cost_matrix_k7
        ):
            tour_k7 = PathFinder._order_components_open_tsp(blocks_k7, {})

        self.assertEqual(sorted(tour_k7), list(range(7)))
        cost_k7 = sum(cost_matrix_k7[a][b] for a, b in pairwise(tour_k7))
        self.assertLessEqual(cost_k7, 310.0)
        self.assertEqual(cost_k7, 230.0)

        # k = 6: stale row_a1 spikes mid-pass to 10160.0 and settles at 300.0 > 290.0 NN cost.
        cost_matrix_k6 = [
            [0.0, 10000.0, 10000.0, 80.0, 80.0, 10000.0],
            [10000.0, 0.0, 50.0, 200.0, 10000.0, 120.0],
            [10000.0, 50.0, 0.0, 30.0, 80.0, 120.0],
            [80.0, 200.0, 30.0, 0.0, 20.0, 10.0],
            [80.0, 10000.0, 80.0, 20.0, 0.0, 120.0],
            [10000.0, 120.0, 120.0, 10.0, 120.0, 0.0],
        ]
        blocks_k6 = [{(i * 10, 0)} for i in range(6)]
        with patch.object(
            PathFinder, "_build_component_cost_matrix", autospec=True, return_value=cost_matrix_k6
        ):
            tour_k6 = PathFinder._order_components_open_tsp(blocks_k6, {})

        self.assertEqual(sorted(tour_k6), list(range(6)))
        cost_k6 = sum(cost_matrix_k6[a][b] for a, b in pairwise(tour_k6))
        self.assertLessEqual(cost_k6, 290.0)
        self.assertEqual(cost_k6, 280.0)

    def test_optimize_route_portal_conflict_and_or_opt_pinned_ends(self):
        # Portal conflict: Component 0 at (1, 1), Component 1 at [(3, 1), (3, 2)],
        # Component 2 at (5, 1), bridged by blue at (2, 1) and (4, 1).
        # Component 1 enters at (3, 1) AND its exit portal to Component 2 is also (3, 1).
        img = QImage(7, 4, QImage.Format_ARGB32)
        img.fill(QColor("transparent"))
        red = QColor("red")
        blue = QColor("blue")
        for px, py in ((1, 1), (3, 1), (3, 2), (5, 1)):
            img.setPixelColor(px, py, red)
        for px, py in ((2, 1), (4, 1)):
            img.setPixelColor(px, py, blue)

        pf = PathFinder(img)
        optimized = pf.optimize_route(
            0xFF0000,
            [Rect(1, 1), Rect(3, 1), Rect(3, 2), Rect(5, 1)],
            covered_colors={0x0000FF},
        )
        out_rects = [s for s in optimized if isinstance(s, Rect)]
        self.assertEqual({(r.x, r.y) for r in out_rects}, {(1, 1), (3, 1), (3, 2), (5, 1)})

        # Every emitted Path must start at a corner of preceding Rect and end at
        # a corner of next Rect.
        for i, shape in enumerate(optimized):
            if isinstance(shape, Path):
                prev_rect = optimized[i - 1]
                next_rect = optimized[i + 1]
                self.assertIsInstance(prev_rect, Rect)
                self.assertIsInstance(next_rect, Rect)
                assert isinstance(prev_rect, Rect) and isinstance(next_rect, Rect)
                start_pt = (shape.path[0].x, shape.path[0].y)
                end_pt = (shape.path[-1].x, shape.path[-1].y)
                self.assertIn(start_pt, _pixel_corners((prev_rect.x, prev_rect.y)))
                self.assertIn(end_pt, _pixel_corners((next_rect.x, next_rect.y)))

        # Direct Or-Opt pinned-end check on PathFinder._optimize_component_order
        block = {(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)}
        vadj = _build_same_color_vertex_adj(block)
        scrambled = [(0, 0), (3, 0), (1, 0), (2, 0), (4, 0)]
        opt = PathFinder._optimize_component_order(
            scrambled, vadj, fixed_start=True, fixed_end=True
        )
        self.assertEqual(opt[0], (0, 0))
        self.assertEqual(opt[-1], (4, 0))
        self.assertEqual(opt, [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)])

    @staticmethod
    def _make_synthetic_90x90_sprite() -> QImage:
        """Builds a deterministic 90x90 multi-color sprite with disconnected #000000 regions."""
        img = QImage(90, 90, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        black = QColor("#000000")
        skin = QColor("#ffddaa")
        red = QColor("#ee3344")
        blue = QColor("#3377cc")

        # Multi-color interior fills so covered-color bridging is exercised.
        for y in range(6, 84):
            for x in range(6, 84):
                if (x + y) % 19 == 0:
                    continue
                if y < 32:
                    img.setPixelColor(x, y, skin)
                elif y < 58:
                    img.setPixelColor(x, y, red)
                else:
                    img.setPixelColor(x, y, blue)

        # Outer border + horizontal/vertical ribs + diagonal hair chords + islands in #000000.
        for x in range(5, 85):
            for t in range(3):
                img.setPixelColor(x, 5 + t, black)
                img.setPixelColor(x, 82 + t, black)
        for y in range(5, 85):
            for t in range(3):
                img.setPixelColor(5 + t, y, black)
                img.setPixelColor(82 + t, y, black)
        for y in range(10, 80, 12):
            for x in range(10, 80):
                if x % 17 != 0:
                    img.setPixelColor(x, y, black)
                    img.setPixelColor(x, y + 1, black)
        for d in range(12, 78):
            img.setPixelColor(d, d, black)
            img.setPixelColor(89 - d, d, black)
        # Disconnected corner islands separated by filled regions.
        for bx, by in ((16, 16), (62, 16), (16, 62), (62, 62), (40, 40)):
            for dy in range(6):
                for dx in range(6):
                    img.setPixelColor(bx + dx, by + dy, black)
        return img

    def _assert_route_perf_guard(
        self, img: QImage, expected_black_count: int | None = None
    ) -> None:
        self.assertFalse(img.isNull())
        parser = ImageParser(img)
        black_part = next(
            (p for p in parser.partitions.values() if p.color == "#000000"),
            None,
        )
        self.assertIsNotNone(black_part)
        assert black_part is not None
        black_rects = [s for s in black_part.route if isinstance(s, Rect)]
        if expected_black_count is not None:
            self.assertEqual(len(black_rects), expected_black_count)
        else:
            self.assertGreater(len(black_rects), 1500)

        pf = PathFinder(img)
        covered = frozenset(
            int(p.color[1:], 16)
            for p in parser.partitions.values()
            if p.color and p.color != "#000000"
        )
        t0 = time.perf_counter()
        optimized = pf.optimize_route(0x000000, black_rects, covered_colors=covered)
        elapsed = time.perf_counter() - t0

        self.assertLess(elapsed, 1.0)
        out_rects = [s for s in optimized if isinstance(s, Rect)]
        self.assertEqual(len(out_rects), len(black_rects))
        self.assertEqual({(r.x, r.y) for r in out_rects}, {(r.x, r.y) for r in black_rects})

    def test_optimize_route_mafalda_92x92_performance_guard(self):
        sprite_path = os.path.join(os.path.dirname(__file__), "../examples/mafalda_92x92.png")
        if os.path.exists(sprite_path):
            self._assert_route_perf_guard(QImage(sprite_path), expected_black_count=3182)
            return

        self._assert_route_perf_guard(self._make_synthetic_90x90_sprite())

    def test_optimize_route_synthetic_90x90_performance_guard(self):
        self._assert_route_perf_guard(self._make_synthetic_90x90_sprite())


if __name__ == "__main__":
    unittest.main()
