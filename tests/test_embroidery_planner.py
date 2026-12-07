# Pixem
# Copyright 2025 - Ricardo Quesada

import itertools
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass, field
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from PySide6.QtCore import QSettings
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

import preferences
import res.rc_resources  # noqa: F401
import state as state_mod
from embroidery import (
    PES_MAX_COLOR_CHANGES,
    PES_MAX_COLOR_STOPS,
    PES_MAX_ENCODER_COLOR_STOPS,
    EmbroideryExporter,
    FillParams,
    LocalStitchRun,
    PixelRect,
    Stitch,
    StitchCommand,
    StitchPlanner,
    StitchStats,
    collect_stitch_plan_warnings,
    generate_rect_stitches,
)
from embroidery.planner import LocalLayerPlan
from layer import EmbroideryParameters, ImageLayer, LayerProperties, TextLayer
from partition import Partition
from shape import Path, Point, Rect
from state import State

_APP = QApplication.instance() or QApplication([])
_EXAMPLES_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../examples"))


@dataclass
class _DuckPartition:
    name: str
    color: str
    route: list[object] = field(default_factory=list)


@dataclass
class _DuckParams:
    fill_method: str = "cross_stitch"
    fill_underlay: bool = False
    max_stitch_length_mm: float = 3.0
    pull_compensation_mm: float = 0.0
    even_pixel_angle_degrees: int = 45
    odd_pixel_angle_degrees: int = 135
    min_jump_stitch_length_mm: float = 0.0
    row_spacing_mm: float = 0.25
    cross_stitch_passes: int = 1


@dataclass
class _DuckProps:
    visible: bool = True
    opacity: float = 1.0
    position: tuple[float, float] = (0.0, 0.0)
    rotation: float = 0.0
    pixel_size: tuple[float, float] = (1.5, 1.5)


@dataclass
class _DuckLayer:
    uuid: str
    properties: _DuckProps
    embroidery_params: _DuckParams
    partitions: dict[str, _DuckPartition]
    image_size_px: tuple[int, int] = (4, 4)

    @property
    def visible(self) -> bool:
        return self.properties.visible

    @property
    def opacity(self) -> float:
        return self.properties.opacity


def _make_image_layer(
    name: str = "img",
    width_px: int = 8,
    height_px: int = 8,
    pixel_size_mm: tuple[float, float] = (1.5, 1.5),
    position_mm: tuple[float, float] = (0.0, 0.0),
    rotation_deg: float = 0.0,
    visible: bool = True,
    opacity: float = 1.0,
    embroidery_params: EmbroideryParameters | None = None,
    partitions: dict[str, Partition] | None = None,
) -> ImageLayer:
    image = QImage(width_px, height_px, QImage.Format.Format_RGBA8888)
    image.fill(0)
    layer = ImageLayer(image)
    layer.properties = LayerProperties(
        name=name,
        visible=visible,
        opacity=opacity,
        position=position_mm,
        rotation=rotation_deg,
        pixel_size=pixel_size_mm,
    )
    if embroidery_params is not None:
        layer.embroidery_params = embroidery_params
    if partitions is not None:
        layer.partitions = partitions
    return layer


def _all_stitches_in_block(block) -> list:
    stitches = []
    for run in block.runs:
        stitches.extend(run.stitches)
    return stitches


class TestStitchPlanner(unittest.TestCase):
    def setUp(self) -> None:
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        ini_path = os.path.join(tmpdir.name, "pixem_planner_prefs.ini")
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

    def test_ep00_import_isolation_subprocess(self) -> None:
        """Planner and exporter modules import without loading PySide6 or pystitch."""
        src_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../src"))
        code = (
            "import sys; "
            f"sys.path.insert(0, {src_dir!r}); "
            "import embroidery, embroidery.planner, embroidery.exporter; "
            "assert 'PySide6' not in sys.modules, 'PySide6 leaked'; "
            "assert 'pystitch' not in sys.modules, 'pystitch leaked eagerly'"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_ep01_band1_contiguous_shapes_no_jumps_no_trims(self) -> None:
        """EP-01: Contiguous Band 1 (<= 0.35 mm) Rects and Paths merge without jumps or trims."""
        for method in ("auto_fill", "cross_stitch", "contour_fill"):
            with self.subTest(fill_method=method):
                if method == "cross_stitch":
                    # Backtrack Path travels along same-color pixels (2,0) -> (1,0) into Rect(0,1).
                    route = [
                        Rect(0, 0),
                        Rect(1, 0),
                        Rect(2, 0),
                        Path([Point(3, 1), Point(1, 1)]),
                        Rect(0, 1),
                    ]
                else:
                    # Path along bottom edge connects BL->BR exits seamlessly
                    # (<= 0.35 mm) across fills.
                    path_y = 0 if method == "contour_fill" else 1
                    route = [
                        Rect(0, 0),
                        Rect(1, 0),
                        Rect(2, 0),
                        Path([Point(3, path_y), Point(4, path_y)]),
                        Rect(4, 0),
                    ]
                part = Partition(name="p1", color="#FF0000", route=route)
                layer = _make_image_layer(
                    pixel_size_mm=(2.0, 2.0),
                    embroidery_params=EmbroideryParameters(fill_method=method),
                    partitions={"p1": part},
                )
                plan = self.planner.plan_project([layer], hoop_size_inches=(5.0, 7.0))
                stats = plan.compute_stats()
                self.assertEqual(len(plan.blocks), 1)
                self.assertEqual(stats.total_jumps, 0)
                self.assertEqual(stats.total_trims, 0)
                self.assertEqual(stats.color_changes, 0)
                self.assertTrue(all(not r.trim_before for r in plan.blocks[0].runs))
                if method != "auto_fill":
                    self.assertEqual(len(plan.blocks[0].runs), 1)
                self.assertGreater(stats.total_stitches, 8)

    def test_ep02_band2_trimless_short_jump(self) -> None:
        """EP-02: Gap in (0.35 mm, threshold] emits trimless JUMP with zero fabric stitch."""
        part = Partition(name="p1", color="#00AA00", route=[Rect(0, 0), Rect(2, 0)])
        layer = _make_image_layer(
            pixel_size_mm=(1.0, 1.0),
            embroidery_params=EmbroideryParameters(
                fill_method="cross_stitch",
                min_jump_stitch_length_mm=0.0,  # Defaults to 3.0 mm
            ),
            partitions={"p1": part},
        )
        plan = self.planner.plan_project([layer], hoop_size_inches=(5.0, 7.0))
        stats = plan.compute_stats()

        self.assertEqual(stats.total_jumps, 1)
        self.assertEqual(stats.total_trims, 0)
        self.assertEqual(len(plan.blocks[0].runs), 2)
        second_run = plan.blocks[0].runs[1]
        self.assertFalse(second_run.trim_before)
        self.assertEqual(second_run.stitches[0].command, StitchCommand.JUMP)
        self.assertEqual(second_run.stitches[1].command, StitchCommand.STITCH)

        # Single pixel with tie-in (2) + 5 stitches, jump (1) + 5 stitches +
        # tie-off (2): no gap lock.
        self.assertEqual(stats.total_stitches, 14)

        # Custom larger threshold (5.0 mm) retains a ~4.24 mm gap inside Band 2
        part_wide = Partition(name="p1", color="#00AA00", route=[Rect(0, 0), Rect(5, 0)])
        layer_wide = _make_image_layer(
            pixel_size_mm=(1.0, 1.0),
            embroidery_params=EmbroideryParameters(
                fill_method="cross_stitch",
                min_jump_stitch_length_mm=5.0,
            ),
            partitions={"p1": part_wide},
        )
        wide_stats = self.planner.plan_project(
            [layer_wide], hoop_size_inches=(5.0, 7.0)
        ).compute_stats()
        self.assertEqual(wide_stats.total_jumps, 1)
        self.assertEqual(wide_stats.total_trims, 0)

    def test_ep03_band3_tie_off_trim_tie_in_and_custom_threshold(self) -> None:
        """EP-03: Gap > jump_threshold trims; reversed Path endpoints auto-orient forward."""
        part_default = Partition(name="p1", color="#0000FF", route=[Rect(0, 0), Rect(6, 0)])
        layer_default = _make_image_layer(
            pixel_size_mm=(1.0, 1.0),
            embroidery_params=EmbroideryParameters(
                fill_method="cross_stitch",
                min_jump_stitch_length_mm=0.0,  # 3.0 mm effective threshold
            ),
            partitions={"p1": part_default},
        )
        plan_default = self.planner.plan_project([layer_default], hoop_size_inches=(5.0, 7.0))
        stats_default = plan_default.compute_stats()
        self.assertEqual(stats_default.total_trims, 1)
        self.assertEqual(stats_default.total_jumps, 0)
        self.assertTrue(plan_default.blocks[0].runs[1].trim_before)
        # Expect tie-in + fill + tie-off on both runs (14 baseline + 2 tie-off + 2 tie-in = 18)
        self.assertEqual(stats_default.total_stitches, 18)

        # Custom tighter threshold (1.0 mm) promotes a ~1.24 mm Band 2 gap into Band 3
        part_tight = Partition(name="p1", color="#0000FF", route=[Rect(0, 0), Rect(2, 0)])
        layer_tight = _make_image_layer(
            pixel_size_mm=(1.0, 1.0),
            embroidery_params=EmbroideryParameters(
                fill_method="cross_stitch",
                min_jump_stitch_length_mm=1.0,
            ),
            partitions={"p1": part_tight},
        )
        plan_tight = self.planner.plan_project([layer_tight], hoop_size_inches=(5.0, 7.0))
        stats_tight = plan_tight.compute_stats()
        self.assertEqual(stats_tight.total_trims, 1)
        self.assertEqual(stats_tight.total_jumps, 0)
        self.assertEqual(stats_tight.total_stitches, 18)

        # Reversed running Path after Rect(0, 0) must auto-reverse to sew (1, 0) -> (10, 0) forward
        part_rev = Partition(
            name="rev",
            color="#0000FF",
            route=[Rect(0, 0), Path([Point(10, 0), Point(1, 0)])],
        )
        layer_rev = _make_image_layer(
            width_px=12,
            height_px=4,
            pixel_size_mm=(1.0, 1.0),
            embroidery_params=EmbroideryParameters(fill_method="contour_fill"),
            partitions={"rev": part_rev},
        )
        plan_rev = self.planner.plan_project([layer_rev], hoop_size_inches=(5.0, 7.0))
        stats_rev = plan_rev.compute_stats()
        self.assertEqual(stats_rev.total_trims, 0)
        self.assertEqual(stats_rev.total_jumps, 0)
        stitches_rev = _all_stitches_in_block(plan_rev.blocks[0])
        running_segment = [s.x_mm for s in stitches_rev[-7:-2]]
        self.assertEqual(running_segment, sorted(running_segment))
        self.assertGreater(running_segment[-1], running_segment[0])
        self.assertAlmostEqual(running_segment[-1], 10.0, places=3)

    def test_ep04_color_order_preserved_without_reordering_non_adjacent_same_color(self) -> None:
        """EP-04: #FF0000 -> #00FF00 -> #FF0000 keeps 3 ColorBlocks in exact painter Z-order."""
        p1 = Partition(name="r1", color="#FF0000", route=[Rect(0, 0)])
        p2 = Partition(name="g1", color="#00FF00", route=[Rect(1, 0)])
        p3 = Partition(name="r2", color="#FF0000", route=[Rect(2, 0)])

        layer = _make_image_layer(
            pixel_size_mm=(1.5, 1.5),
            embroidery_params=EmbroideryParameters(fill_method="cross_stitch"),
            partitions={"p1": p1, "p2": p2, "p3": p3},
        )
        plan = self.planner.plan_project([layer], hoop_size_inches=(5.0, 7.0))
        stats = plan.compute_stats()

        self.assertEqual([b.color_hex for b in plan.blocks], ["#ff0000", "#00ff00", "#ff0000"])
        self.assertEqual(len(plan.coalesced_export_blocks()), 3)
        self.assertEqual(stats.color_changes, 2)

    def test_ep05_layer_visibility_opacity_rotation_and_text_layer(self) -> None:
        """EP-05: Hidden/zero-opacity layers skip; partial opacity, rotation, & text stitch."""
        p_vis = Partition(name="vis", color="#112233", route=[Rect(0, 0), Rect(1, 0)])
        vis_full = _make_image_layer(
            name="vis_full",
            width_px=4,
            height_px=4,
            pixel_size_mm=(2.0, 2.0),
            position_mm=(10.0, 12.0),
            rotation_deg=45.0,
            opacity=1.0,
            partitions={"vis": p_vis},
        )

        p_half = Partition(name="half", color="#112233", route=[Rect(0, 0), Rect(1, 0)])
        vis_half = _make_image_layer(
            name="vis_half",
            width_px=4,
            height_px=4,
            pixel_size_mm=(2.0, 2.0),
            position_mm=(10.0, 12.0),
            rotation_deg=45.0,
            opacity=0.5,
            partitions={"half": p_half},
        )

        p_hidden = Partition(name="hid", color="#FF00FF", route=[Rect(0, 0)])
        hidden_layer = _make_image_layer(visible=False, partitions={"hid": p_hidden})

        p_zero = Partition(name="zero", color="#00FFFF", route=[Rect(0, 0)])
        zero_opacity_layer = _make_image_layer(opacity=0.0, partitions={"zero": p_zero})

        plan_full = self.planner.plan_project([vis_full], hoop_size_inches=(7.0, 5.0))
        plan_half = self.planner.plan_project(
            [hidden_layer, vis_half, zero_opacity_layer],
            hoop_size_inches=(7.0, 5.0),
        )
        self.assertEqual(
            plan_half.compute_stats().total_stitches,
            plan_full.compute_stats().total_stitches,
        )
        self.assertEqual([b.color_hex for b in plan_half.blocks], ["#112233"])

        # Rotated and un-rotated coordinates must differ around center
        vis_unrot = _make_image_layer(
            name="unrot",
            width_px=4,
            height_px=4,
            pixel_size_mm=(2.0, 2.0),
            position_mm=(10.0, 12.0),
            rotation_deg=0.0,
            partitions={"vis": p_vis},
        )
        plan_unrot = self.planner.plan_project([vis_unrot], hoop_size_inches=(7.0, 5.0))
        pts_rot = [
            (round(s.x_mm, 3), round(s.y_mm, 3))
            for s in _all_stitches_in_block(plan_full.blocks[0])
        ]
        pts_unrot = [
            (round(s.x_mm, 3), round(s.y_mm, 3))
            for s in _all_stitches_in_block(plan_unrot.blocks[0])
        ]
        self.assertNotEqual(pts_rot, pts_unrot)

        # Real TextLayer smoke test
        text_layer = TextLayer("HI", ":/fonts/petscii-charset.bin", "#FF0000")
        text_layer.properties.name = "text"
        text_layer.properties.pixel_size = (1.5, 1.5)
        text_layer.properties.position = (20.0, 20.0)
        text_layer.properties.rotation = 30.0
        text_part = Partition(name="t", color="#AA2200", route=[Rect(0, 0), Rect(1, 0)])
        text_layer.partitions = {"t": text_part}
        text_plan = self.planner.plan_project([text_layer], hoop_size_inches=(7.0, 5.0))
        self.assertGreater(text_plan.compute_stats().total_stitches, 0)

    def test_ep06_negative_and_out_of_hoop_coordinates_preserved(self) -> None:
        """EP-06: Negative and out-of-bounds world coordinates warn without clipping."""
        part = Partition(name="neg", color="#334455", route=[Rect(0, 0), Rect(1, 0)])
        layer = _make_image_layer(
            width_px=4,
            height_px=4,
            pixel_size_mm=(2.0, 2.0),
            position_mm=(-15.0, -8.0),
            partitions={"neg": part},
        )
        plan = self.planner.plan_project([layer], hoop_size_inches=(5.0, 5.0))
        stats = plan.compute_stats()
        self.assertTrue(stats.exceeds_hoop)
        self.assertIsNotNone(stats.bounds_mm)
        self.assertLess(stats.bounds_mm[0], -10.0)
        self.assertLess(stats.bounds_mm[1], -5.0)
        self.assertTrue(any("exceeds hoop" in w for w in plan.warnings))

    def test_ep07_micro_move_dedup_running_vs_cross_stitch_passes(self) -> None:
        """EP-07: Running drops < 0.1 mm moves & handles 1-pt paths; cross_stitch passes=2 kept."""
        # Consecutive sub-0.1 mm steps collapse cleanly; isolated 1-pt path must not crash.
        part = Partition(
            name="run",
            color="#222222",
            route=[
                Path([Point(0, 0), Point(1, 0), Point(2, 0), Point(50, 0)]),
                Path([Point(50, 0)]),
            ],
        )
        layer = _make_image_layer(
            width_px=60,
            height_px=4,
            pixel_size_mm=(0.04, 0.04),
            embroidery_params=EmbroideryParameters(fill_method="auto_fill"),
            partitions={"run": part},
        )
        plan = self.planner.plan_project([layer], hoop_size_inches=(5.0, 5.0))
        stitches = _all_stitches_in_block(plan.blocks[0])
        # Interior points (excluding small lock stitches) must space >= 0.1 mm
        interior = stitches[2:-2]
        self.assertGreaterEqual(len(interior), 2)
        for a, b in itertools.pairwise(interior):
            self.assertGreaterEqual(math.hypot(b.x_mm - a.x_mm, b.y_mm - a.y_mm), 0.099)

        # Standalone 1-point path produces empty clean plan with no crash
        p_single = Partition(name="single", color="#222222", route=[Path([Point(1, 1)])])
        single_layer = _make_image_layer(partitions={"single": p_single})
        single_plan = self.planner.plan_project([single_layer], hoop_size_inches=(5.0, 5.0))
        self.assertEqual(single_plan.compute_stats().total_stitches, 0)

        # cross_stitch_passes == 2 vs 1 (forward-compatible pure-Python duck-typed layer)
        layer_p1 = _DuckLayer(
            uuid="l_p1",
            properties=_DuckProps(pixel_size=(1.5, 1.5)),
            embroidery_params=_DuckParams(fill_method="cross_stitch", cross_stitch_passes=1),
            partitions={
                "p1": _DuckPartition(name="p1", color="#AA0000", route=[Rect(0, 0), Rect(1, 0)])
            },
        )
        layer_p2 = _DuckLayer(
            uuid="l_p2",
            properties=_DuckProps(pixel_size=(1.5, 1.5)),
            embroidery_params=_DuckParams(fill_method="cross_stitch", cross_stitch_passes=2),
            partitions={
                "p1": _DuckPartition(name="p1", color="#AA0000", route=[Rect(0, 0), Rect(1, 0)])
            },
        )
        s1 = self.planner.plan_project([layer_p1], hoop_size_inches=(5.0, 5.0)).compute_stats()
        s2 = self.planner.plan_project([layer_p2], hoop_size_inches=(5.0, 5.0)).compute_stats()
        self.assertGreater(s2.total_stitches, s1.total_stitches)

    def test_ep08_neighbor_aware_cross_layer_locks_and_coalesce_parity(self) -> None:
        """EP-08: Cross-layer same-color boundaries honor Bands 1/2/3 & stitch parity."""
        # Single cross_stitch Rect(0, 0) (1.5 mm px) starts at (0.12, 1.38) and
        # ends at (0.12, 0.12).
        p_l1 = Partition(name="p1", color="#FF0000", route=[Rect(0, 0)])
        l1 = _make_image_layer(
            name="l1",
            pixel_size_mm=(1.5, 1.5),
            embroidery_params=EmbroideryParameters(fill_method="cross_stitch"),
            partitions={"p1": p_l1},
        )

        # Case A: Band 1 across two #FF0000 layers (adjacent cell directly
        # above at y=-1.5 -> gap=0.24 mm).
        p_l2_band1 = Partition(name="p2", color="#FF0000", route=[Rect(0, 0)])
        l2_band1 = _make_image_layer(
            name="l2_b1",
            position_mm=(0.0, -1.5),
            pixel_size_mm=(1.5, 1.5),
            embroidery_params=EmbroideryParameters(fill_method="cross_stitch"),
            partitions={"p2": p_l2_band1},
        )
        plan_b1 = self.planner.plan_project([l1, l2_band1], hoop_size_inches=(5.0, 5.0))
        stats_b1 = plan_b1.compute_stats()
        self.assertEqual(len(plan_b1.blocks), 2)
        self.assertEqual(len(plan_b1.coalesced_export_blocks()), 1)
        self.assertEqual(stats_b1.total_jumps, 0)
        self.assertEqual(stats_b1.total_trims, 0)
        self.assertEqual(stats_b1.color_changes, 0)
        # 2 tie-in + 5 (l1) + 5 (l2) + 2 tie-off = 14 stitches (no boundary locks)
        self.assertEqual(stats_b1.total_stitches, 14)
        self.assertEqual(
            sum(b.needle_stitch_count for b in plan_b1.blocks),
            sum(b.needle_stitch_count for b in plan_b1.coalesced_export_blocks()),
        )

        # Case B: Band 2 across two #FF0000 layers (~1.96 mm gap at Rect(1, 0))
        p_l2_band2 = Partition(name="p2", color="#FF0000", route=[Rect(1, 0)])
        l2_band2 = _make_image_layer(
            name="l2_b2",
            pixel_size_mm=(1.5, 1.5),
            embroidery_params=EmbroideryParameters(fill_method="cross_stitch"),
            partitions={"p2": p_l2_band2},
        )
        plan_b2 = self.planner.plan_project([l1, l2_band2], hoop_size_inches=(5.0, 5.0))
        stats_b2 = plan_b2.compute_stats()
        self.assertEqual(stats_b2.total_jumps, 1)
        self.assertEqual(stats_b2.total_trims, 0)
        self.assertEqual(stats_b2.total_stitches, 14)
        self.assertEqual(
            sum(b.needle_stitch_count for b in plan_b2.blocks),
            sum(b.needle_stitch_count for b in plan_b2.coalesced_export_blocks()),
        )

        # Case C: Band 3 across two #FF0000 layers (Rect(6, 0), > 3.0 mm)
        p_l2_band3 = Partition(name="p2", color="#FF0000", route=[Rect(6, 0)])
        l2_band3 = _make_image_layer(
            name="l2_b3",
            pixel_size_mm=(1.5, 1.5),
            embroidery_params=EmbroideryParameters(fill_method="cross_stitch"),
            partitions={"p2": p_l2_band3},
        )
        plan_b3 = self.planner.plan_project([l1, l2_band3], hoop_size_inches=(5.0, 5.0))
        stats_b3 = plan_b3.compute_stats()
        self.assertEqual(stats_b3.total_trims, 1)
        self.assertEqual(stats_b3.total_stitches, 18)
        self.assertEqual(
            sum(b.needle_stitch_count for b in plan_b3.blocks),
            sum(b.needle_stitch_count for b in plan_b3.coalesced_export_blocks()),
        )

        # Case D: Adjacent layers with DIFFERENT colors (still 0.24 mm apart) force color change
        p_l2_diff = Partition(name="p2", color="#0000FF", route=[Rect(0, 0)])
        l2_diff = _make_image_layer(
            name="l2_diff",
            position_mm=(0.0, -1.5),
            pixel_size_mm=(1.5, 1.5),
            embroidery_params=EmbroideryParameters(fill_method="cross_stitch"),
            partitions={"p2": p_l2_diff},
        )
        plan_diff = self.planner.plan_project([l1, l2_diff], hoop_size_inches=(5.0, 5.0))
        stats_diff = plan_diff.compute_stats()
        self.assertEqual(stats_diff.color_changes, 1)
        self.assertEqual(stats_diff.total_stitches, 18)

    def test_ep08b_band1_exact_dup_empty_guard_and_pes_color_warning(self) -> None:
        """EP-08b: Cross-layer exact dup strips, empty in_s stays safe, and >=255 stops warn."""
        # 1. Cross-layer Band 1 exact duplicate coordinate (< 1e-6 mm) drops redundant entry stitch
        l1 = _make_image_layer(
            name="l1",
            pixel_size_mm=(1.0, 1.0),
            embroidery_params=EmbroideryParameters(fill_method="contour_fill"),
            partitions={"p1": Partition(name="p1", color="#FF0000", route=[Rect(0, 0)])},
        )
        l2 = _make_image_layer(
            name="l2",
            pixel_size_mm=(1.0, 1.0),
            embroidery_params=EmbroideryParameters(fill_method="contour_fill"),
            partitions={"p2": Partition(name="p2", color="#FF0000", route=[Rect(0, 0)])},
        )
        plan_exact = self.planner.plan_project([l1, l2], hoop_size_inches=(5.0, 5.0))
        b0_end = plan_exact.blocks[0].runs[-1].stitches[-1]
        b1_start = plan_exact.blocks[1].runs[0].stitches[0]
        self.assertGreater(
            math.hypot(b1_start.x_mm - b0_end.x_mm, b1_start.y_mm - b0_end.y_mm),
            0.1,
        )

        # 2. route_seam_or_jump empty guard + 1-stitch overlap across partition boundary stays safe
        out_s, in_s, trim_b, merged = self.planner.route_seam_or_jump(
            [], [Stitch(1.0, 1.0)], (1.0, 1.0), (1.0, 1.0), 3.0
        )
        self.assertEqual(out_s, [])
        self.assertEqual(len(in_s), 1)
        self.assertFalse(trim_b)
        self.assertFalse(merged)

        routed_runs = self.planner._route_intra_block_runs(
            local_runs=[
                LocalStitchRun(
                    stitches=[Stitch(0.0, 0.0), Stitch(1.0, 0.0)],
                    partition_uuid="part_a",
                    rect_size_mm=(1.0, 1.0),
                ),
                LocalStitchRun(
                    stitches=[Stitch(1.0, 0.0)],
                    partition_uuid="part_b",
                    rect_size_mm=(1.0, 1.0),
                ),
                LocalStitchRun(
                    stitches=[Stitch(2.0, 0.0), Stitch(3.0, 0.0)],
                    partition_uuid="part_c",
                    rect_size_mm=(1.0, 1.0),
                ),
            ],
            jump_threshold_mm=3.0,
            add_start_tie_in=True,
            add_end_tie_off=True,
            cross_block_mode=None,
        )
        self.assertEqual(len(routed_runs), 2)
        self.assertGreater(len(routed_runs[-1].stitches), 2)

        # 3. 256 stops (255 color changes) emits ONE unified warning referencing 127 & 255/256
        stops: dict[str, Partition] = {}
        for i in range(256):
            color = f"#{i:02x}{(255 - i):02x}{(i * 7) % 256:02x}"
            stops[f"p_{i}"] = Partition(name=f"p_{i}", color=color, route=[Rect(0, 0)])
        many_layer = _make_image_layer(pixel_size_mm=(1.5, 1.5), partitions=stops)
        many_plan = self.planner.plan_project([many_layer], hoop_size_inches=(5.0, 5.0))
        self.assertEqual(many_plan.compute_stats().color_changes, 255)
        self.assertEqual(len(many_plan.warnings), 1)
        self.assertIn("255", many_plan.warnings[0])
        self.assertIn("256", many_plan.warnings[0])
        self.assertIn("127", many_plan.warnings[0])

    def test_ep10_single_source_hoop_and_pes_color_warnings_no_duplicates(self) -> None:
        """EP-10: Planner and collect_stitch_plan_warnings share canonical deduplicated warnings."""
        self.assertEqual(PES_MAX_COLOR_STOPS, 127)
        self.assertEqual(PES_MAX_COLOR_CHANGES, 255)
        self.assertEqual(PES_MAX_ENCODER_COLOR_STOPS, 256)

        # Case A: Out-of-hoop + 127 color stops -> only hoop warning (no color warning)
        parts_127 = {
            f"p_{i}": Partition(
                name=f"p_{i}",
                color="#ff0000" if i % 2 == 0 else "#0000ff",
                route=[Rect(i, 0)],
            )
            for i in range(127)
        }
        layer_127 = _make_image_layer(pixel_size_mm=(2.0, 2.0), partitions=parts_127)
        plan_127 = self.planner.plan_project([layer_127], hoop_size_inches=(4.0, 4.0))
        stats_127 = plan_127.compute_stats()
        warnings_127 = collect_stitch_plan_warnings(
            plan_127, stats=stats_127, hoop_size_mm=plan_127.hoop_size_mm
        )
        self.assertEqual(len(warnings_127), 1)
        self.assertIn("exceeds hoop", warnings_127[0])
        self.assertEqual(warnings_127, plan_127.warnings)

        # Case B: Out-of-hoop + 130 color stops -> 1 hoop + 1 palette warning (>127, <256)
        parts_130 = {
            f"p_{i}": Partition(
                name=f"p_{i}",
                color="#ff0000" if i % 2 == 0 else "#0000ff",
                route=[Rect(i, 0)],
            )
            for i in range(130)
        }
        layer_130 = _make_image_layer(pixel_size_mm=(2.0, 2.0), partitions=parts_130)
        plan_130 = self.planner.plan_project([layer_130], hoop_size_inches=(4.0, 4.0))
        stats_130 = plan_130.compute_stats()
        warnings_130 = collect_stitch_plan_warnings(
            plan_130, stats=stats_130, hoop_size_mm=plan_130.hoop_size_mm
        )
        self.assertEqual(len(warnings_130), 2)
        self.assertEqual(sum(1 for w in warnings_130 if "exceeds hoop" in w), 1)
        self.assertEqual(sum(1 for w in warnings_130 if "color stops" in w), 1)
        self.assertIn("130 color stops", warnings_130[1])
        self.assertIn("127", warnings_130[1])
        self.assertIn("255 color changes / 256 stops", warnings_130[1])
        self.assertNotIn("allow at most 127", warnings_130[1])

        # Case C: Out-of-hoop + 256 stops (255 color changes) -> exact 2 non-contradictory warnings
        parts_256 = {
            f"p_{i}": Partition(
                name=f"p_{i}",
                color="#ff0000" if i % 2 == 0 else "#0000ff",
                route=[Rect(i, 0)],
            )
            for i in range(256)
        }
        layer_256 = _make_image_layer(pixel_size_mm=(1.0, 1.0), partitions=parts_256)
        plan_256 = self.planner.plan_project([layer_256], hoop_size_inches=(7.0, 5.0))
        stats_256 = plan_256.compute_stats()
        self.assertEqual(stats_256.color_changes, 255)
        warnings_256 = collect_stitch_plan_warnings(
            plan_256, stats=stats_256, hoop_size_mm=plan_256.hoop_size_mm
        )
        self.assertEqual(len(warnings_256), 2)
        self.assertEqual(sum(1 for w in warnings_256 if "exceeds hoop" in w), 1)
        self.assertEqual(sum(1 for w in warnings_256 if "color stops" in w), 1)
        self.assertIn("256 color stops (255 color changes)", warnings_256[1])
        self.assertIn("127-stop", warnings_256[1])
        self.assertIn("255 color-change (256-stop) encoder hard limit", warnings_256[1])
        self.assertNotIn("allow at most 127", warnings_256[1])
        self.assertNotIn("255-stop", warnings_256[1])

        # Case D: 257 stops (256 color changes) -> hard export-failure warning, zero duplicates
        parts_257 = {
            **parts_256,
            "p_256": Partition(name="p_256", color="#ff0000", route=[Rect(256, 0)]),
        }
        layer_257 = _make_image_layer(pixel_size_mm=(1.0, 1.0), partitions=parts_257)
        plan_257 = self.planner.plan_project([layer_257], hoop_size_inches=(7.0, 5.0))
        stats_257 = plan_257.compute_stats()
        warnings_257 = collect_stitch_plan_warnings(
            plan_257, stats=stats_257, hoop_size_mm=plan_257.hoop_size_mm
        )
        self.assertEqual(len(warnings_257), 2)
        self.assertIn("export will fail", warnings_257[1])

        # Case E: Overriding hoop_size_mm in collect_stitch_plan_warnings
        # suppresses stale hoop warning.
        overridden = collect_stitch_plan_warnings(
            plan_256, stats=stats_256, hoop_size_mm=(50.0, 50.0)
        )
        self.assertEqual(len(overridden), 2)
        self.assertEqual(sum(1 for w in overridden if "exceeds hoop" in w), 1)
        self.assertIn("50.0 x 50.0 mm", overridden[0])

        # Case F: Stale planner hoop (including bounds_mm=None) & PES warnings in plan.warnings
        # never duplicate or contradict overridden stats/hoop, while custom warnings deduplicate.
        plan_130.warnings.extend(
            [
                (
                    "Design exceeds hoop (50.0 x 50.0 mm); all stitches were"
                    " preserved without clipping."
                ),
                "Custom structural warning",
                "Custom structural warning",
            ]
        )
        fit_256_stats = StitchStats(
            total_stitches=500,
            total_trims=0,
            total_jumps=0,
            color_changes=255,
            total_thread_length_mm=100.0,
            estimated_duration_sec=10.0,
            bounds_mm=(10.0, 10.0, 20.0, 20.0),
            exceeds_hoop=False,
        )
        fit_warnings = collect_stitch_plan_warnings(
            plan_130, stats=fit_256_stats, hoop_size_mm=(100.0, 100.0)
        )
        self.assertEqual(sum(1 for w in fit_warnings if "exceeds hoop" in w), 0)
        self.assertEqual(sum(1 for w in fit_warnings if "color stops" in w), 1)
        self.assertIn("256 color stops (255 color changes)", fit_warnings[0])
        self.assertEqual(fit_warnings.count("Custom structural warning"), 1)
        self.assertEqual(len(fit_warnings), 2)

        exceed_257_stats = StitchStats(
            total_stitches=500,
            total_trims=0,
            total_jumps=0,
            color_changes=256,
            total_thread_length_mm=100.0,
            estimated_duration_sec=10.0,
            bounds_mm=(0.0, 0.0, 120.0, 10.0),
            exceeds_hoop=True,
        )
        exceed_warnings = collect_stitch_plan_warnings(
            plan_130, stats=exceed_257_stats, hoop_size_mm=(100.0, 100.0)
        )
        self.assertEqual(sum(1 for w in exceed_warnings if "exceeds hoop" in w), 1)
        self.assertEqual(sum(1 for w in exceed_warnings if "color stops" in w), 1)
        self.assertIn("100.0 x 100.0 mm", exceed_warnings[0])
        self.assertIn("257 color stops (256 color changes)", exceed_warnings[1])
        self.assertEqual(exceed_warnings.count("Custom structural warning"), 1)
        self.assertEqual(len(exceed_warnings), 3)

    def test_ep09_integration_example_projects_pacman_outrun_and_outrun_bis(self) -> None:
        """EP-09: Full digitization on pacman, outrun, and outrun_bis example projects."""
        pacman_state = State.load_from_filename(os.path.join(_EXAMPLES_DIR, "pacman.pixemproj"))
        pacman_plan = self.planner.plan_project(pacman_state.layers, pacman_state.hoop_size)
        pacman_stats = pacman_plan.compute_stats()
        coalesced = pacman_plan.coalesced_export_blocks()
        self.assertEqual(len(coalesced), 6)
        self.assertEqual(pacman_stats.color_changes, 5)
        self.assertGreater(pacman_stats.total_stitches, 10000)
        self.assertGreater(pacman_stats.total_thread_length_mm, 10000.0)
        self.assertEqual(
            sum(b.needle_stitch_count for b in pacman_plan.blocks),
            sum(b.needle_stitch_count for b in coalesced),
        )

        # Verify all 8 ghost eyes (#dedeff_0..7) coalesce under one #dedeff ColorBlock
        eye_uuids = {
            uuid
            for uuid, part in pacman_state.layers[0].partitions.items()
            if part.color.lower() == "#dedeff" and part.name.startswith("#dedeff_")
        }
        self.assertEqual(len(eye_uuids), 8)
        eye_blocks = [b for b in coalesced if b.color_hex == "#dedeff"]
        self.assertEqual(len(eye_blocks), 1)
        self.assertEqual(set(eye_blocks[0].partition_uuids), eye_uuids)
        self.assertEqual(
            {r.partition_uuid for r in eye_blocks[0].runs if r.partition_uuid}, eye_uuids
        )

        for fname in ("outrun.pixemproj", "outrun_bis.pixemproj"):
            with self.subTest(project=fname):
                state = State.load_from_filename(os.path.join(_EXAMPLES_DIR, fname))
                plan = self.planner.plan_project(state.layers, state.hoop_size)
                stats = plan.compute_stats()
                self.assertEqual(len(plan.coalesced_export_blocks()), 16)
                self.assertEqual(stats.color_changes, 15)
                self.assertGreater(stats.total_stitches, 50000)

    def test_ep10_leading_path_orients_toward_next_shape_and_snap_coalesces_blocks(self) -> None:
        """Leading paths orient toward the next shape, and snap_to_pec coalesces layer blocks."""
        layer = _DuckLayer(
            uuid="lead-path",
            properties=_DuckProps(pixel_size=(2.0, 2.0)),
            embroidery_params=_DuckParams(fill_method="contour_fill"),
            partitions={
                "p1": _DuckPartition(
                    name="p1",
                    color="#fe0000",
                    route=[
                        Path([Point(5, 0), Point(0, 0)]),
                        Rect(5, 0),
                    ],
                ),
                "p2": _DuckPartition(
                    name="p2",
                    color="#ff0101",
                    route=[Rect(6, 0)],
                ),
            },
        )
        local_plan = self.planner.digitize_local_layer(layer)
        first_run = local_plan.runs[0]
        # Path(5->0) at 2 mm/px spans 10->0 mm; before Rect(5,0) centered at x=11 mm,
        # it should reverse to 0->10 mm so its exit lies close to Rect(5,0).
        self.assertLess(first_run.stitches[0].x_mm, first_run.stitches[-1].x_mm)
        self.assertAlmostEqual(first_run.stitches[-1].x_mm, 10.0)

        snapped_plan = EmbroideryExporter().resolve_export_plan(
            self.planner.plan_project([layer], (4.0, 4.0)),
            snap_to_pec=True,
        )
        self.assertEqual(len(snapped_plan.blocks), 1)
        self.assertEqual(snapped_plan.compute_stats().color_changes, 0)

    def test_ep11_large_run_assembly_scales_linearly(self) -> None:
        """Assembling thousands of contiguous runs completes quickly in linear time."""
        runs = [
            LocalStitchRun(
                stitches=[
                    Stitch(float(idx % 50) * 1.0, float(idx // 50) * 1.0),
                    Stitch(float((idx % 50) + 1) * 1.0, float(idx // 50) * 1.0),
                ],
                partition_uuid="p0",
                color_hex="#ff0000",
                rect_size_mm=(1.0, 1.0),
            )
            for idx in range(4000)
        ]
        layer = _DuckLayer(
            uuid="perf",
            properties=_DuckProps(pixel_size=(1.0, 1.0)),
            embroidery_params=_DuckParams(),
            partitions={},
        )
        local_plan = LocalLayerPlan(layer_uuid="perf", runs=runs)
        t0 = time.perf_counter()
        plan = self.planner.assemble_project([layer], {"perf": local_plan}, (8.0, 8.0))
        elapsed = time.perf_counter() - t0

        self.assertLess(elapsed, 2.0)
        self.assertEqual(len(plan.blocks), 1)
        self.assertGreaterEqual(plan.compute_stats().total_stitches, 4000)

    def test_diagonal_1pt_paths_and_empty_paths_avoid_spurious_jumps_and_trims(self) -> None:
        """1-point Path corner bridges and empty Paths do not insert spurious jumps or trims."""
        for fill_method in (
            "auto_fill",
            "circular_fill",
            "contour_fill",
            "legacy_fill",
            "cross_stitch",
        ):
            with self.subTest(fill_method=fill_method):
                layer = _DuckLayer(
                    uuid=f"diag-{fill_method}",
                    properties=_DuckProps(pixel_size=(2.0, 2.0)),
                    embroidery_params=_DuckParams(
                        fill_method=fill_method,
                        fill_underlay=False,
                        min_jump_stitch_length_mm=3.0,
                    ),
                    partitions={
                        "p": _DuckPartition(
                            name="p",
                            color="#ff0000",
                            route=[
                                Rect(0, 0),
                                Path([]),
                                Path([Point(1, 1)]),
                                Path([]),
                                Rect(1, 1),
                            ],
                        )
                    },
                )
                plan = self.planner.plan_project([layer], (4.0, 4.0))
                stats = plan.compute_stats()
                self.assertEqual(stats.total_trims, 0, msg=f"{fill_method} produced trims")
                self.assertEqual(stats.total_jumps, 0, msg=f"{fill_method} produced jumps")
                self.assertGreater(stats.total_stitches, 4)

    def test_cross_stitch_path_bridges_zigzag_same_color_and_jump_foreign(self) -> None:
        """Option 1a: cross_stitch zig-zags same-color Paths via centers and jumps foreign gaps."""
        # 1. Same-color backtrack Path visits pixel centers with zero straight >0.35 mm edge lines.
        same_color_layer = _make_image_layer(
            pixel_size_mm=(2.0, 2.0),
            embroidery_params=EmbroideryParameters(fill_method="cross_stitch"),
            partitions={
                "p": Partition(
                    name="p",
                    color="#ff0000",
                    route=[
                        Rect(0, 0),
                        Rect(1, 0),
                        Rect(2, 0),
                        Path([Point(3, 1), Point(1, 1)]),
                        Rect(0, 1),
                    ],
                )
            },
        )
        same_plan = self.planner.plan_project([same_color_layer], (4.0, 4.0))
        same_stats = same_plan.compute_stats()
        self.assertEqual(same_stats.total_jumps, 0)
        self.assertEqual(same_stats.total_trims, 0)
        self.assertEqual(len(same_plan.blocks[0].runs), 1)
        pts = [(s.x_mm, s.y_mm) for s in same_plan.blocks[0].runs[0].stitches]
        self.assertTrue(any(math.hypot(x - 3.0, y - 1.0) < 1e-6 for x, y in pts))
        self.assertTrue(any(math.hypot(x - 5.0, y - 1.0) < 1e-6 for x, y in pts))
        for a, b in itertools.pairwise(pts):
            dx = abs(b[0] - a[0])
            dy = abs(b[1] - a[1])
            if math.hypot(dx, dy) > 0.35:
                self.assertGreater(dx, 0.1, msg=f"Unexpected vertical segment {a} -> {b}")
                self.assertGreater(dy, 0.1, msg=f"Unexpected horizontal segment {a} -> {b}")

        # 2. Foreign/empty gap Path in cross_stitch drops bridge and honors Band 2/3 threshold.
        foreign_route = [Rect(0, 0), Path([Point(1, 1), Point(4, 1)]), Rect(4, 0)]
        for thresh, exp_trims, exp_jumps in ((3.0, 1, 0), (10.0, 0, 1)):
            with self.subTest(thresh=thresh):
                f_layer = _make_image_layer(
                    pixel_size_mm=(2.0, 2.0),
                    embroidery_params=EmbroideryParameters(
                        fill_method="cross_stitch",
                        min_jump_stitch_length_mm=thresh,
                    ),
                    partitions={"p": Partition(name="p", color="#ff0000", route=foreign_route)},
                )
                f_plan = self.planner.plan_project([f_layer], (4.0, 4.0))
                f_stats = f_plan.compute_stats()
                self.assertEqual(f_stats.total_trims, exp_trims)
                self.assertEqual(f_stats.total_jumps, exp_jumps)
                needle_pts = [
                    s
                    for s in _all_stitches_in_block(f_plan.blocks[0])
                    if s.command == StitchCommand.STITCH
                ]
                self.assertFalse(
                    any(2.0 < s.x_mm < 8.0 for s in needle_pts),
                    msg="cross_stitch should not sew stitches across foreign gap",
                )

        # 3. Other fill methods still sew that bridge Path directly as a running stitch.
        for method in ("auto_fill", "contour_fill"):
            with self.subTest(fill_method=method):
                other_layer = _make_image_layer(
                    pixel_size_mm=(2.0, 2.0),
                    embroidery_params=EmbroideryParameters(
                        fill_method=method,
                        min_jump_stitch_length_mm=3.0,
                    ),
                    partitions={"p": Partition(name="p", color="#ff0000", route=foreign_route)},
                )
                o_stats = self.planner.plan_project([other_layer], (4.0, 4.0)).compute_stats()
                self.assertEqual(o_stats.total_trims, 0)
                self.assertEqual(o_stats.total_jumps, 0)

    def test_ep12_diagonal_rect_pair_auto_fill_and_legacy_fill_zero_jumps(self) -> None:
        """Diagonal adjacent Rects emit 0 jumps and 0 trims in auto_fill and legacy_fill."""
        for fill_method in ("auto_fill", "legacy_fill"):
            for fill_underlay in (False, True):
                with self.subTest(fill_method=fill_method, fill_underlay=fill_underlay):
                    layer = _make_image_layer(
                        pixel_size_mm=(2.5, 2.5),
                        embroidery_params=EmbroideryParameters(
                            fill_method=fill_method,
                            fill_underlay=fill_underlay,
                            min_jump_stitch_length_mm=3.0,
                        ),
                        partitions={
                            "p": Partition(
                                name="p",
                                color="#ff0000",
                                route=[Rect(0, 0), Rect(1, 1)],
                            )
                        },
                    )
                    plan = self.planner.plan_project([layer], (4.0, 4.0))
                    stats = plan.compute_stats()
                    self.assertEqual(stats.total_jumps, 0)
                    self.assertEqual(stats.total_trims, 0)

    def test_ep13_orthogonal_rect_exit_bounds_avoids_midpoint_detour(self) -> None:
        """Orthogonal Rect(0, 0) -> Rect(1, 0) exits near shared corner instead of midpoint."""
        params = EmbroideryParameters(
            fill_method="auto_fill",
            fill_underlay=False,
            pull_compensation_mm=0.0,
            even_pixel_angle_degrees=0,
            odd_pixel_angle_degrees=0,
            min_jump_stitch_length_mm=3.0,
        )
        layer = _make_image_layer(
            pixel_size_mm=(2.5, 2.5),
            embroidery_params=params,
            partitions={
                "p": Partition(
                    name="p",
                    color="#ff0000",
                    route=[Rect(0, 0), Rect(1, 0)],
                )
            },
        )
        plan = self.planner.plan_project([layer], (4.0, 4.0))
        stats = plan.compute_stats()
        self.assertEqual(stats.total_jumps, 0)
        self.assertEqual(stats.total_trims, 0)

        local_plan = self.planner.digitize_local_layer(layer)
        self.assertEqual(len(local_plan.runs), 2)
        first_run_pts = [(s.x_mm, s.y_mm) for s in local_plan.runs[0].stitches]
        second_run_pts = [(s.x_mm, s.y_mm) for s in local_plan.runs[1].stitches]

        # Exit of Rect(0, 0) and entry of Rect(1, 0) stay near the bottom/top corner
        # (never detouring to the shared-edge midpoint y = 1.25).
        self.assertNotAlmostEqual(first_run_pts[-1][1], 1.25, delta=0.5)
        self.assertNotAlmostEqual(second_run_pts[0][1], 1.25, delta=0.5)

        # Local stitch count must be strictly lower than an un-clamped midpoint detour.
        fill_params = FillParams.from_obj(params)
        unclamped_r1 = generate_rect_stitches(
            PixelRect(0, 0, 2.5, 2.5),
            angle_deg=0.0,
            params=fill_params,
            exit_hint=(3.75, 1.25),
            exit_bounds=None,
        )
        unclamped_end = (unclamped_r1[-1].stitches[-1].x_mm, unclamped_r1[-1].stitches[-1].y_mm)
        unclamped_r2 = generate_rect_stitches(
            PixelRect(1, 0, 2.5, 2.5),
            angle_deg=0.0,
            params=fill_params,
            entry_hint=unclamped_end,
            exit_hint=None,
            exit_bounds=None,
        )
        local_count = sum(len(r.stitches) for r in local_plan.runs)
        unclamped_count = sum(len(r.stitches) for r in unclamped_r1 + unclamped_r2)
        self.assertLess(local_count, unclamped_count)


if __name__ == "__main__":
    unittest.main()
