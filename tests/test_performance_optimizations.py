# Pixem
# Copyright 2026 - Ricardo Quesada
"""Tests verifying correctness, cache invalidation, and parity of performance optimizations."""

from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

import qt_gc_guard
import stitch_cache as stitch_cache_mod
import stitch_inspector as stitch_inspector_mod
import stitch_player_widget as player_mod
import stitch_rendering
from canvas import Canvas, ViewMode
from document import Document
from embroidery.checks import PreFlightReport, run_preflight_checks
from embroidery.density import ThreadDensityGrid
from embroidery.model import (
    ColorBlock,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchRun,
    ThreadSpec,
)
from image_parser import ImageParser
from layer import EmbroideryParameters, ImageLayer, Layer, LayerProperties
from main_window import MainWindow
from path_finder import PathFinder
from pixel_editor_dialog import PixelEditorDialog
from res import rc_resources  # noqa: F401
from shape import Rect
from state import State
from stitch_cache import StitchPlanCache, Tier2CacheKey, Tier2Entry
from stitch_inspector import _StitchSpatialIndex, inspect_stitch_at
from stitch_player_widget import StitchPlayerWidget
from tests.test_helpers import FakePreferences, isolated_preferences


def _naive_inspect_stitch_at(
    plan: StitchPlan,
    x_mm: float,
    y_mm: float,
    max_distance_mm: float,
    max_stitches: int | None = None,
) -> stitch_inspector_mod.StitchInspectionResult | None:
    """Reference linear-scan implementation for differential spatial-index testing."""
    return stitch_inspector_mod._inspect_block_aabb_fallback(
        plan,
        x_mm,
        y_mm,
        max_distance_mm,
        max_stitches,
        sum(b.needle_stitch_count for b in plan.blocks),
    )


class TestPerformanceOptimizations(unittest.TestCase):
    """Verifies parity and cache behavior across all performance improvements."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_color_block_metrics_cached_and_invalidate_on_mutation(self) -> None:
        block = ColorBlock(
            color_hex="#ff0000",
            thread=ThreadSpec("#ff0000", (255, 0, 0), "Red"),
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(1.0, 2.0, StitchCommand.JUMP),
                        Stitch(2.0, 3.0, StitchCommand.STITCH),
                        Stitch(4.0, 5.0, StitchCommand.STITCH),
                    ]
                )
            ],
        )
        self.assertEqual(block.needle_stitch_count, 2)
        self.assertEqual(block.endpoints, ((1.0, 2.0), (4.0, 5.0)))
        self.assertEqual(block.bounds_mm, (1.0, 2.0, 4.0, 5.0))

        # Mutate block.runs as coalesced_export_blocks() does; cache signature must refresh.
        block.runs.append(
            StitchRun(
                stitches=[
                    Stitch(8.0, 9.0, StitchCommand.STITCH),
                    Stitch(10.0, 12.0, StitchCommand.JUMP),
                ]
            )
        )
        self.assertEqual(block.needle_stitch_count, 3)
        self.assertEqual(block.endpoints, ((1.0, 2.0), (8.0, 9.0)))
        self.assertEqual(block.bounds_mm, (1.0, 2.0, 10.0, 12.0))

    def test_playback_steps_match_extract_block_buckets_for_every_cutoff(self) -> None:
        block = ColorBlock(
            color_hex="#1177cc",
            thread=ThreadSpec("#1177cc", (17, 119, 204), "Blue"),
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(1.0, 1.0, StitchCommand.STITCH),
                        Stitch(2.0, 1.0, StitchCommand.STITCH),
                    ],
                    partition_uuid="p1",
                    trim_before=False,
                ),
                StitchRun(
                    stitches=[
                        Stitch(4.0, 1.0, StitchCommand.JUMP),
                        Stitch(4.0, 1.0, StitchCommand.STITCH),
                        Stitch(5.0, 2.0, StitchCommand.STITCH),
                    ],
                    partition_uuid="p2",
                    trim_before=False,
                ),
                StitchRun(
                    stitches=[
                        Stitch(8.0, 8.0, StitchCommand.STITCH),
                        Stitch(9.0, 8.0, StitchCommand.STITCH),
                    ],
                    partition_uuid="p1",
                    trim_before=True,
                ),
            ],
        )
        for sel in (None, "p1", "p2"):
            steps = stitch_rendering.build_block_playback_steps(block, sel)
            self.assertEqual(len(steps), block.needle_stitch_count)
            for cutoff in range(len(steps) + 1):
                exp_pri, exp_dim, _exp_cnt, exp_last = stitch_rendering.extract_block_buckets(
                    block, sel, max_stitches=cutoff
                )
                act_pri, act_dim, act_last = stitch_rendering.extract_steps_slice_buckets(
                    steps, 0, cutoff
                )
                self.assertEqual(act_last, exp_last)
                for bucket_act, bucket_exp in ((act_pri, exp_pri), (act_dim, exp_dim)):
                    self.assertEqual(bucket_act.segments, bucket_exp.segments)
                    self.assertEqual(bucket_act.dot_points, bucket_exp.dot_points)
                    self.assertEqual(bucket_act.start_points, bucket_exp.start_points)
                    self.assertEqual(bucket_act.trim_points, bucket_exp.trim_points)
                    self.assertEqual(bucket_act.intra_jumps, bucket_exp.intra_jumps)
                    self.assertEqual(bucket_act.intra_trim_jumps, bucket_exp.intra_trim_jumps)

    def test_stitch_plan_cache_skips_rehash_when_clean_and_tracks_tier2_bytes(self) -> None:
        img = QImage(3, 3, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        layer = Layer(img)
        layer.create_partitions(QColor("#000000"))

        with isolated_preferences(FakePreferences(hoop_size=(5.0, 5.0))):
            state = State()
            state.add_layer(layer)
            cache = StitchPlanCache(state)
            self.addCleanup(cache.cleanup)

            first_plan = cache.request_plan(state, allow_async=True)
            self.assertIsNotNone(first_plan)

            with patch.object(
                stitch_cache_mod,
                "_hash_partitions",
                wraps=stitch_cache_mod._hash_partitions,
            ) as mock_hash:
                for _ in range(5):
                    same_plan = cache.request_plan(state, allow_async=True)
                    self.assertIs(same_plan, first_plan)
                mock_hash.assert_not_called()

                # Direct mutation on layer.properties triggers header mismatch -> re-checks safely.
                new_props = LayerProperties(position=(12.0, 4.0), pixel_size=(2.5, 2.5))
                layer.properties = new_props
                updated = cache.request_plan(state, allow_async=True)
                self.assertIsNot(updated, first_plan)
                self.assertGreater(mock_hash.call_count, 0)

            # Tier-2 byte tracking and layer/mode bucket indexing
            small_img = QImage(16, 16, QImage.Format.Format_ARGB32_Premultiplied)
            small_img.fill(0)
            entry1 = Tier2Entry(small_img, None, QRectF(0.0, 0.0, 1.0, 1.0))
            k1 = Tier2CacheKey("L1", 1, "#000000", 1.0, 5.0, 1.0, False, None, "h1")
            k2 = Tier2CacheKey("L1", 1, "#000000", 2.0, 10.0, 1.0, False, None, "h1")
            cache.put_tier2(k1, entry1)
            cache.put_tier2(k2, entry1)
            self.assertEqual(cache._tier2_total_bytes, entry1.size_bytes * 2)
            nearest = cache.find_nearest_tier2(
                layer_uuid="L1",
                view_mode=1,
                bg_color="#000000",
                dpr=1.0,
                show_underlay=False,
                selected_partition_uuid=None,
                block_hash="h1",
                target_zoom=1.9,
            )
            self.assertIs(nearest, entry1)
            cache.invalidate_tier2("L1")
            self.assertEqual(cache.tier2_count, 0)
            self.assertEqual(cache._tier2_total_bytes, 0)
            self.assertEqual(cache._tier2_by_layer_mode, {})

    def test_incremental_playback_buffer_forward_append_and_backward_reuse(self) -> None:
        img = QImage(4, 4, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        for x in range(4):
            img.setPixelColor(x, 0, QColor("#ff0000"))
            img.setPixelColor(x, 1, QColor("#00ff00"))
        layer = Layer(img)
        layer.properties = LayerProperties(position=(5.0, 5.0), pixel_size=(3.0, 3.0))
        layer.embroidery_params = EmbroideryParameters(fill_method="auto_fill", fill_underlay=False)
        layer.create_partitions(QColor("#000000"))

        with isolated_preferences(FakePreferences(hoop_size=(5.0, 5.0))):
            state = State()
            state.add_layer(layer)
            canvas = Canvas(state)
            self.addCleanup(canvas.stitch_cache.cleanup)
            canvas.view_mode = ViewMode.REALISTIC_STITCH
            plan = canvas.stitch_cache.ensure_up_to_date(state)
            total = plan.compute_stats().total_stitches
            self.assertGreater(total, 10)

            def paint_at(limit: int | None) -> QImage:
                canvas.stitch_limit = limit
                out = QImage(canvas.sizeHint(), QImage.Format.Format_ARGB32_Premultiplied)
                canvas._paint_to_qimage(
                    out, True, True, False, show_handles=False, show_reticle=False
                )
                return out

            paint_at(4)
            buf = canvas._partial_playback_buffers[layer.uuid]
            pri_obj = buf.primary_image
            self.assertEqual(buf.rendered_count, 4)

            # Advancing forward appends without replacing buffer object or reallocating primary_image.
            img_fwd = paint_at(8)
            self.assertIs(canvas._partial_playback_buffers[layer.uuid], buf)
            self.assertIs(buf.primary_image, pri_obj)
            self.assertEqual(buf.rendered_count, 8)

            # Compare against clean stateless render at stitch 8.
            img_ref = canvas.render_stitch_preview_qimage(ViewMode.REALISTIC_STITCH, max_stitches=8)
            self.assertEqual(img_fwd.size(), img_ref.size())
            bg = QColor("#000000")
            fwd_non_bg = sum(
                1
                for y in range(img_fwd.height())
                for x in range(img_fwd.width())
                if img_fwd.pixelColor(x, y) != bg
            )
            ref_non_bg = sum(
                1
                for y in range(img_ref.height())
                for x in range(img_ref.width())
                if img_ref.pixelColor(x, y) != bg
            )
            self.assertGreater(fwd_non_bg, 0)
            self.assertLessEqual(abs(fwd_non_bg - ref_non_bg), 15)

            # Backward scrub resets rendered_count cleanly while reusing QImage storage.
            paint_at(3)
            buf_after = canvas._partial_playback_buffers[layer.uuid]
            self.assertIs(buf_after.primary_image, pri_obj)
            self.assertEqual(buf_after.rendered_count, 3)

            # Returning to full view clears partial buffers.
            canvas.stitch_limit = None
            self.assertEqual(canvas._partial_playback_buffers, {})

    def test_playback_tick_uses_wall_clock_clamp(self) -> None:
        player = StitchPlayerWidget()
        self.addCleanup(player.cleanup)
        plan = StitchPlan(
            hoop_size_mm=(100.0, 100.0),
            blocks=[
                ColorBlock(
                    color_hex="#ff0000",
                    thread=ThreadSpec("#ff0000", (255, 0, 0), "Red"),
                    runs=[
                        StitchRun(
                            stitches=[
                                Stitch(i * 0.5, 0.0, StitchCommand.STITCH) for i in range(500)
                            ]
                        )
                    ],
                )
            ],
        )
        player.set_plan(plan)
        player.set_speed_multiplier(1.0)
        with patch.object(player_mod.time, "monotonic", autospec=True, side_effect=[10.0, 20.0]):
            player.play()
            player._on_playback_tick()
        # 10s wall-clock stall is clamped to 0.25s -> ~2 stitches at 400 spm (not 66 stitches).
        self.assertGreaterEqual(player.current_stitch, 1)
        self.assertLessEqual(player.current_stitch, 3)

    def test_spatial_index_matches_linear_scan_including_truncation_and_large_radius(self) -> None:
        blocks = [
            ColorBlock(
                color_hex="#ff0000",
                thread=ThreadSpec("#ff0000", (255, 0, 0), "Red"),
                layer_uuid="L1",
                runs=[
                    StitchRun(
                        partition_uuid="p1",
                        stitches=[
                            Stitch(2.0, 2.0, StitchCommand.STITCH),
                            Stitch(4.0, 2.0, StitchCommand.STITCH),
                            Stitch(4.0, 5.0, StitchCommand.STITCH),
                        ],
                    ),
                    StitchRun(
                        partition_uuid="p2",
                        trim_before=True,
                        stitches=[
                            Stitch(12.0, 12.0, StitchCommand.STITCH),
                            Stitch(15.0, 12.0, StitchCommand.STITCH),
                        ],
                    ),
                ],
            )
        ]
        plan = StitchPlan(hoop_size_mm=(50.0, 50.0), blocks=blocks)
        queries = [
            (2.0, 2.0, 0.8, None),
            (4.0, 3.5, 1.0, None),
            (12.1, 12.0, 1.0, 4),  # Single-stitch truncated 2nd run
            (13.5, 12.0, 1.0, 4),  # Truncated segment not yet visible
            (13.5, 12.0, 1.0, 5),
            (90.0, 90.0, 1.0, None),  # Outside plan bounds
            (4.0, 4.0, 50.0, None),  # Exceeds _MAX_QUERY_GRID_CELLS -> AABB fallback
        ]
        for x_mm, y_mm, radius, limit in queries:
            with self.subTest(x=x_mm, y=y_mm, r=radius, limit=limit):
                actual = inspect_stitch_at(plan, x_mm, y_mm, radius, max_stitches=limit)
                expected = _naive_inspect_stitch_at(plan, x_mm, y_mm, radius, max_stitches=limit)
                self.assertEqual(actual, expected)
        self.assertIsInstance(plan._spatial_index, _StitchSpatialIndex)

    def test_pixel_editor_caches_pixmap_and_bulk_color_replace(self) -> None:
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff0000"))
        img.setPixelColor(0, 0, QColor("#0000ff"))
        dialog = PixelEditorDialog(img)
        self.addCleanup(dialog.close)
        widget = dialog._image_widget

        widget.grab()
        cached = widget._cached_pixmap
        self.assertIsNotNone(cached)
        widget.grab()
        self.assertIs(widget._cached_pixmap, cached)

        widget.set_tool(widget.Tool.COLOR_REPLACE)
        widget.set_active_color(QColor("#00aa44"))
        widget._apply_color_replace(3, 3)
        self.assertIsNone(widget._cached_pixmap)
        self.assertEqual(widget.get_image().pixelColor(7, 7), QColor("#00aa44"))
        self.assertEqual(widget.get_image().pixelColor(0, 0), QColor("#0000ff"))

    def test_path_finder_and_image_parser_preserve_route_with_sparse_adj(self) -> None:
        img = QImage(16, 16, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        # Two red islands connected via a green covered bridge.
        for px, py in ((1, 1), (1, 2), (2, 1), (6, 1), (6, 2), (7, 2)):
            img.setPixelColor(px, py, QColor("#ff0000"))
        for px in range(2, 7):
            img.setPixelColor(px, 2, QColor("#00ff00"))

        pf = PathFinder(img)
        self.assertEqual(len(pf.opaque_pixels), 10)  # 6 red + 4 green (6,2 overlap is red)
        parser = ImageParser(img, QColor("#000000"))
        self.assertEqual(len(parser.partitions), 2)
        total_rects = sum(
            1 for p in parser.partitions.values() for s in p.route if isinstance(s, Rect)
        )
        self.assertEqual(total_rects, 10)

    def test_dense_thread_density_grid_matches_sparse_reference_and_fallback(self) -> None:
        thread = ThreadSpec("#ed171f", (237, 23, 31), "Red")
        # Include horizontal, vertical, diagonal, sub-cell, negative, JUMP, and basting stitches.
        basting_block = ColorBlock(
            color_hex="#000000",
            thread=ThreadSpec("#000000", (0, 0, 0), "Black"),
            is_basting=True,
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(-5.0, -5.0, StitchCommand.STITCH),
                        Stitch(25.0, -5.0, StitchCommand.STITCH),
                    ]
                )
            ],
        )
        main_block = ColorBlock(
            color_hex="#ed171f",
            thread=thread,
            layer_uuid="L1",
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(-1.2, -0.4, StitchCommand.STITCH),
                        Stitch(3.8, -0.4, StitchCommand.STITCH),  # horizontal +x
                        Stitch(3.8, 2.7, StitchCommand.STITCH),  # vertical +y
                        Stitch(0.3, 2.7, StitchCommand.STITCH),  # horizontal -x
                        Stitch(0.3, 0.1, StitchCommand.STITCH),  # vertical -y
                        Stitch(0.35, 0.15, StitchCommand.STITCH),  # same sub-cell
                        Stitch(2.9, 2.4, StitchCommand.STITCH),  # diagonal +x/+y
                        Stitch(5.0, 5.0, StitchCommand.JUMP),
                        Stitch(5.0, 5.0, StitchCommand.STITCH),
                        Stitch(1.1, 1.3, StitchCommand.STITCH),  # diagonal -x/-y
                    ]
                ),
                # Dense multi-pass cluster so clusters_over has multiple hot regions.
                StitchRun(
                    stitches=[
                        Stitch(
                            2.0 if i % 2 == 0 else 4.0, 1.0 + (i // 2) * 0.1, StitchCommand.STITCH
                        )
                        for i in range(20)
                    ]
                ),
            ],
        )
        plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[basting_block, main_block])

        for cell_mm, window_cells in ((0.25, 4), (0.25, 1), (0.25, 3), (0.25, 5), (0.3, 4)):
            with self.subTest(cell_mm=cell_mm, window_cells=window_cells):
                dense_grid = ThreadDensityGrid.from_plan(
                    plan, cell_mm=cell_mm, window_cells=window_cells
                )
                sparse_grid = ThreadDensityGrid._from_plan_sparse(
                    plan, cell_mm=cell_mm, window_cells=window_cells
                )
                self.assertIsNotNone(dense_grid._dense)
                self.assertIsNone(sparse_grid._dense)
                self.assertEqual(dense_grid.cell_mm, sparse_grid.cell_mm)
                self.assertEqual(dense_grid.window_cells, sparse_grid.window_cells)
                self.assertEqual(dense_grid.sample_count, sparse_grid.sample_count)
                self.assertAlmostEqual(
                    dense_grid.peak_mm_per_mm2, sparse_grid.peak_mm_per_mm2, places=10
                )
                self.assertIsNotNone(dense_grid.peak_pos_mm)
                assert dense_grid.peak_pos_mm is not None
                peak_gx = round(dense_grid.peak_pos_mm[0] / cell_mm - 0.5)
                peak_gy = round(dense_grid.peak_pos_mm[1] / cell_mm - 0.5)
                self.assertAlmostEqual(
                    sparse_grid.density_at_cell(peak_gx, peak_gy),
                    dense_grid.peak_mm_per_mm2,
                    places=10,
                )

                for thresh in (-1.0, 0.0, 2.0, 5.0, 100.0):
                    self.assertEqual(dense_grid.count_over(thresh), sparse_grid.count_over(thresh))
                    dense_cells = dense_grid.cells_over(thresh)
                    sparse_cells = sparse_grid.cells_over(thresh)
                    self.assertEqual(len(dense_cells), len(sparse_cells))
                    for (dgx, dgy, dval), (sgx, sgy, sval) in zip(
                        dense_cells, sparse_cells, strict=True
                    ):
                        self.assertEqual((dgx, dgy), (sgx, sgy))
                        self.assertAlmostEqual(dval, sval, places=10)
                        self.assertAlmostEqual(
                            dense_grid.density_at_cell(dgx, dgy), sval, places=10
                        )

                dense_clusters = dense_grid.clusters_over(2.0)
                sparse_clusters = sparse_grid.clusters_over(2.0)
                self.assertEqual(len(dense_clusters), len(sparse_clusters))
                for dc, sc in zip(dense_clusters, sparse_clusters, strict=True):
                    self.assertAlmostEqual(dc.peak_mm_per_mm2, sc.peak_mm_per_mm2, places=10)
                    self.assertEqual(dc.bounds_mm, sc.bounds_mm)
                    self.assertEqual(dc.cell_count, sc.cell_count)

        # Huge synthetic coordinates exceed _MAX_DENSE_CELLS and fall back safely to sparse dict.
        huge_block = ColorBlock(
            color_hex="#ed171f",
            thread=thread,
            layer_uuid="L-huge",
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(0.0, 0.0, StitchCommand.STITCH),
                        Stitch(1.0, 0.0, StitchCommand.STITCH),
                    ]
                ),
                StitchRun(
                    stitches=[
                        Stitch(100_000.0, 100_000.0, StitchCommand.STITCH),
                        Stitch(100_001.0, 100_000.0, StitchCommand.STITCH),
                    ]
                ),
            ],
        )
        huge_plan = StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[huge_block])
        huge_grid = ThreadDensityGrid.from_plan(huge_plan)
        self.assertIsNone(huge_grid._dense)
        self.assertGreater(huge_grid.peak_mm_per_mm2, 0.0)
        self.assertGreater(huge_grid.sample_count, 0)

    def test_async_preflight_worker_superseding_and_cleanup(self) -> None:
        img = QImage(4, 4, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ed171f"))
        layer = ImageLayer(img)
        layer.properties = LayerProperties(position=(-10.0, 20.0), pixel_size=(2.5, 2.5))
        layer.create_partitions(QColor("#000000"))

        with isolated_preferences(FakePreferences(hoop_size=(4.0, 4.0))):
            state = State()
            state.add_layer(layer)
            cache = StitchPlanCache(state, preflight_debounce_ms=0)
            self.addCleanup(cache.cleanup)

            plan1 = cache.ensure_up_to_date(state)
            self.assertIsNotNone(plan1)
            self.assertIsNone(cache.cached_preflight_report)

            received: list[PreFlightReport] = []
            cache.preflight_updated.connect(received.append)

            # 1) Async pre-flight computes off-thread and emits preflight_updated.
            self.assertIsNone(cache.request_preflight_async(debounce_ms=0))
            deadline = time.monotonic() + 3.0
            while not received and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.01)
            self.assertEqual(len(received), 1)
            self.assertIs(cache.cached_preflight_report, received[0])
            self.assertGreaterEqual(received[0].error_count, 1)

            # Cached request returns synchronously without scheduling another worker.
            self.assertIs(cache.request_preflight_async(debounce_ms=0), received[0])

            # 2) Generation superseding: a slow stale worker must be ignored after plan changes.
            started = threading.Event()
            release = threading.Event()
            real_run = run_preflight_checks

            def slow_first_call(target_plan: StitchPlan | None) -> PreFlightReport:
                if target_plan is plan2:
                    started.set()
                    release.wait(timeout=2.0)
                return real_run(target_plan)

            state.nudge_layer_position(layer, 2.0, 0.0)
            plan2 = cache.ensure_up_to_date(state)
            received.clear()

            with patch.object(
                stitch_cache_mod,
                "run_preflight_checks",
                autospec=True,
                side_effect=slow_first_call,
            ):
                cache.request_preflight_async(debounce_ms=0)
                self.assertTrue(started.wait(timeout=2.0))

                # Mutate state to create plan3 while plan2's pre-flight worker is still blocked.
                state.nudge_layer_position(layer, 20.0, 0.0)
                plan3 = cache.ensure_up_to_date(state)
                self.assertIsNot(plan3, plan2)
                cache.request_preflight_async(debounce_ms=0)

                release.set()
                deadline = time.monotonic() + 3.0
                while not received and time.monotonic() < deadline:
                    QApplication.processEvents()
                    time.sleep(0.01)

            self.assertEqual(len(received), 1)
            self.assertIs(cache.cached_preflight_report, received[0])
            self.assertEqual(received[0].error_count, 0)

            # 3) Cleanup drains active pre-flight workers and releases GC guard cleanly.
            gc_before = qt_gc_guard._gc_guard_count
            state.nudge_layer_position(layer, 1.0, 0.0)
            cache.ensure_up_to_date(state)
            cache.request_preflight_async(debounce_ms=0)
            cache.cleanup()
            QApplication.processEvents()
            self.assertEqual(len(cache._active_preflight_workers), 0)
            self.assertEqual(qt_gc_guard._gc_guard_count, gc_before)

    def test_main_window_edits_deduplicate_telemetry_and_keep_preflight_nonblocking(self) -> None:
        with isolated_preferences(FakePreferences(hoop_size=(4.0, 4.0))):
            win = MainWindow()

            def _close_win() -> None:
                for idx in range(win._tab_widget.count()):
                    widget = win._tab_widget.widget(idx)
                    if isinstance(widget, Document):
                        widget.state.undo_stack.setClean()
                        widget.cleanup()
                win.close()

            self.addCleanup(_close_win)

            state = State()
            state.hoop_size = (4.0, 4.0)
            img = QImage(4, 4, QImage.Format.Format_ARGB32)
            img.fill(QColor("#ed171f"))
            layer = ImageLayer(img)
            layer.properties = LayerProperties(
                name="Hero", position=(20.0, 20.0), pixel_size=(2.5, 2.5)
            )
            layer.create_partitions(QColor("#000000"))
            state.add_layer(layer)
            state.undo_stack.clear()

            doc = win._create_document(state)
            doc.stitch_cache.ensure_up_to_date(state)
            QApplication.processEvents()

            with (
                patch.object(
                    win,
                    "_update_stitch_telemetry_label",
                    wraps=win._update_stitch_telemetry_label,
                ) as spy_tel,
                patch.object(
                    win._sequence_panel,
                    "populate",
                    wraps=win._sequence_panel.populate,
                ) as spy_pop,
                patch.object(
                    stitch_cache_mod,
                    "run_preflight_checks",
                    autospec=True,
                    wraps=run_preflight_checks,
                ) as spy_preflight,
            ):
                # Hoop resize updates telemetry and SequencePanel exactly once and does NOT run
                # pre-flight checks synchronously on the GUI thread.
                state.hoop_size = (5.0, 7.0)
                self.assertEqual(spy_tel.call_count, 1)
                self.assertEqual(spy_pop.call_count, 1)
                self.assertEqual(spy_preflight.call_count, 0)
                self.assertTrue(doc.stitch_cache.is_preflight_running)

                # Layer nudge updates telemetry and SequencePanel exactly once without blocking.
                spy_tel.reset_mock()
                spy_pop.reset_mock()
                state.nudge_layer_position(layer, 1.0, 0.0)
                self.assertEqual(spy_tel.call_count, 1)
                self.assertEqual(spy_pop.call_count, 1)
                self.assertEqual(spy_preflight.call_count, 0)
                self.assertTrue(doc.stitch_cache.is_preflight_running)

                # Layer rename keeps SequencePanel layer-name display up to date.
                props = LayerProperties(
                    name="RenamedHero",
                    position=layer.properties.position,
                    pixel_size=layer.properties.pixel_size,
                )
                state.set_layer_properties(layer, props)
                self.assertEqual(win._sequence_panel.list_widget.count(), 1)
                self.assertIn("RenamedHero", win._sequence_panel.list_widget.item(0).toolTip())
