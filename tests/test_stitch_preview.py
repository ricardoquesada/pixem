# Pixem
# Copyright 2025 - Ricardo Quesada

"""Unit tests SP-01..SP-09 for Two-Tier StitchPlanCache and Canvas stitch preview."""

from __future__ import annotations

import copy
import itertools
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication, QScrollArea

import canvas as canvas_mod
import state as state_mod
import stitch_rendering
from canvas import (
    Canvas,
    ViewMode,
    _draw_realistic_segments,
    contrasting_thread_color,
    relative_luminance,
    wcag_contrast_ratio,
)
from embroidery import ColorBlock, Stitch, StitchCommand, StitchPlanner, StitchRun, ThreadMatcher
from layer import EmbroideryParameters, Layer, LayerProperties
from partition import Partition
from shape import Rect
from state import State
from stitch_cache import StitchPlanCache

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = PROJECT_ROOT / "examples"


class _FakePreferences(QObject):
    """Hermetic preferences stub so tests run independently of host QSettings."""

    partition_background_color_changed = Signal(str)
    canvas_background_color_changed = Signal(str)
    canvas_hoop_color_changed = Signal(str)
    canvas_handle_color_changed = Signal(str)
    hoop_visible_changed = Signal(bool)
    hoop_size_changed = Signal(tuple)
    grid_visible_changed = Signal(bool)
    grid_size_changed = Signal(float)

    def get_hoop_size(self) -> tuple[float, float]:
        return (4.0, 4.0)

    def get_hoop_color_name(self) -> str:
        return "#ff0000"

    def get_hoop_visible(self) -> bool:
        return False

    def get_canvas_background_color_name(self) -> str:
        return "#000000"

    def get_partition_foreground_color_name(self) -> str:
        return "#ffffff"

    def get_partition_background_color_name(self) -> str:
        return "#00ff00"

    def get_canvas_handle_color_name(self) -> str:
        return "#ffaa00"

    def get_grid_visible(self) -> bool:
        return False

    def get_grid_size_mm(self) -> float:
        return 10.0

    def get_snap_to_grid(self) -> bool:
        return False

    def get_snap_to_hoop(self) -> bool:
        return False

    def get_snap_to_layers(self) -> bool:
        return False


def _image_bytes(image: QImage) -> bytes:
    return bytes(image.constBits()[: image.sizeInBytes()])


def _count_non_bg_pixels(
    image: QImage, bg: QColor, rect: tuple[int, int, int, int] | None = None
) -> int:
    x0, y0, x1, y1 = (0, 0, image.width(), image.height()) if rect is None else rect
    x0 = max(0, x0)
    y0 = max(0, y0)
    x1 = min(image.width(), x1)
    y1 = min(image.height(), y1)
    bg_rgb = bg.rgb()
    count = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            if image.pixel(x, y) != bg_rgb:
                count += 1
    return count


def _count_non_transparent_pixels(image: QImage) -> int:
    count = 0
    for y in range(image.height()):
        for x in range(image.width()):
            if image.pixelColor(x, y).alpha() > 0:
                count += 1
    return count


def _non_bg_bbox_and_centroid(
    image: QImage, bg: QColor, rect: tuple[int, int, int, int]
) -> tuple[float, float, float, float, float, float] | None:
    """Return (min_x, min_y, max_x, max_y, cx, cy) for non-bg pixels inside ``rect``."""
    x0, y0, x1, y1 = rect
    x0 = max(0, x0)
    y0 = max(0, y0)
    x1 = min(image.width(), x1)
    y1 = min(image.height(), y1)
    bg_rgb = bg.rgb()
    min_x = x1
    min_y = y1
    max_x = -1
    max_y = -1
    sum_x = 0
    sum_y = 0
    total = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            if image.pixel(x, y) != bg_rgb:
                min_x = min(min_x, x)
                max_x = max(max_x, x)
                min_y = min(min_y, y)
                max_y = max(max_y, y)
                sum_x += x
                sum_y += y
                total += 1
    if total == 0:
        return None
    return (float(min_x), float(min_y), float(max_x), float(max_y), sum_x / total, sum_y / total)


def _make_solid_layer(
    color: str = "#ff4422",
    w: int = 4,
    h: int = 4,
    position: tuple[float, float] = (5.0, 5.0),
    pixel_size: tuple[float, float] = (2.5, 2.5),
    rotation: int = 0,
    fill_method: str = "contour_fill",
    fill_underlay: bool = False,
) -> Layer:
    image = QImage(w, h, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    layer = Layer(image)
    layer.name = f"Layer_{color}"
    layer.properties = LayerProperties(
        position=position,
        pixel_size=pixel_size,
        rotation=rotation,
    )
    layer.embroidery_params = EmbroideryParameters(
        fill_method=fill_method,
        fill_underlay=fill_underlay,
    )
    layer.create_partitions(QColor("#000000"))
    return layer


def _render_via_paint_to_qimage(
    canvas: Canvas,
    show_handles: bool = False,
    show_selected_partition: bool = True,
    show_reticle: bool = True,
) -> QImage:
    qimage = QImage(canvas.sizeHint(), QImage.Format.Format_ARGB32_Premultiplied)
    canvas._paint_to_qimage(
        qimage,
        True,
        show_selected_partition,
        False,
        show_handles=show_handles,
        show_reticle=show_reticle,
    )
    return qimage


class TestStitchPreview(unittest.TestCase):
    """Tests SP-01 through SP-09 covering stitch preview modes, contrast, caching, and drag."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._fake_prefs = _FakePreferences()
        self._patch_state_prefs = patch.object(
            state_mod, "get_global_preferences", return_value=self._fake_prefs, autospec=True
        )
        self._patch_canvas_prefs = patch.object(
            canvas_mod, "get_global_preferences", return_value=self._fake_prefs, autospec=True
        )
        self._patch_state_prefs.start()
        self._patch_canvas_prefs.start()
        self.addCleanup(self._patch_state_prefs.stop)
        self.addCleanup(self._patch_canvas_prefs.stop)

    def test_sp01_view_mode_int_enum_signal_fidelity(self) -> None:
        """SP-01: view_mode_changed emits true ViewMode instances rather than bare ints."""
        state = State()
        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)

        received: list[object] = []
        canvas.view_mode_changed.connect(received.append)

        canvas.view_mode = ViewMode.REALISTIC_STITCH
        canvas.view_mode = ViewMode.TECHNICAL_STITCH
        canvas.view_mode = 0  # Coerce plain int back to ViewMode.PIXEL

        self.assertEqual(len(received), 3)
        self.assertIs(received[0], ViewMode.REALISTIC_STITCH)
        self.assertIs(received[1], ViewMode.TECHNICAL_STITCH)
        self.assertIs(received[2], ViewMode.PIXEL)
        for item in received:
            self.assertIsInstance(item, ViewMode)

    def test_sp02_offscreen_render_all_view_modes_and_underlay_toggle(self) -> None:
        """SP-02: All 3 ViewModes and faint pixel underlay toggle produce distinct renders."""
        state = State()
        layer = _make_solid_layer("#4090ff", w=4, h=4, position=(10.0, 10.0), pixel_size=(4.0, 4.0))
        state.add_layer(layer)

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        scroll = QScrollArea()
        scroll.setWidget(canvas)
        scroll.resize(300, 300)

        self.assertFalse(canvas.show_pixel_underlay_in_stitch_view)

        canvas.view_mode = ViewMode.PIXEL
        img_pixel = canvas.render_to_qimage()

        canvas.view_mode = ViewMode.REALISTIC_STITCH
        img_real = canvas.render_to_qimage()

        canvas.view_mode = ViewMode.TECHNICAL_STITCH
        img_tech = canvas.render_to_qimage()

        canvas.view_mode = ViewMode.REALISTIC_STITCH
        canvas.show_pixel_underlay_in_stitch_view = True
        img_real_underlay = canvas.render_to_qimage()

        for img in (img_pixel, img_real, img_tech, img_real_underlay):
            self.assertIsNotNone(img)
            self.assertFalse(img.isNull())
            self.assertEqual(img.size(), canvas.sizeHint())

        bufs = [
            _image_bytes(img_pixel),
            _image_bytes(img_real),
            _image_bytes(img_tech),
            _image_bytes(img_real_underlay),
        ]
        self.assertNotEqual(bufs[0], bufs[1])
        self.assertNotEqual(bufs[0], bufs[2])
        self.assertNotEqual(bufs[1], bufs[2])
        self.assertNotEqual(bufs[1], bufs[3])

    def test_sp03_realistic_3pass_high_and_low_zoom_branches(self) -> None:
        """SP-03: 3-pass shader activates at >=2.2 px width and falls back at low zoom."""
        state = State()
        body_hex = "#406080"
        layer = _make_solid_layer(
            body_hex,
            w=2,
            h=2,
            position=(10.0, 10.0),
            pixel_size=(6.0, 6.0),
            fill_method="auto_fill",
        )
        state.add_layer(layer)
        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        canvas.view_mode = ViewMode.REALISTIC_STITCH

        # Low zoom: 0.25 * 5.0 = 1.25 px/mm -> w = 0.475 px < 2.2 px -> single-pass fallback
        state.zoom_factor = 0.25
        low_img = canvas.render_to_qimage()
        self.assertIsNotNone(low_img)
        self.assertGreater(_count_non_bg_pixels(low_img, QColor("#000000")), 0)

        # High zoom: 2.0 * 5.0 = 10.0 px/mm -> w = 3.8 px >= 2.2 px -> 3-pass shadow/body/highlight
        state.zoom_factor = 2.0
        high_img = canvas.render_to_qimage()
        self.assertIsNotNone(high_img)

        body_lum = relative_luminance(QColor(body_hex))
        found_highlight = False
        found_shadow = False
        bg_rgb = QColor("#000000").rgb()
        for y in range(high_img.height()):
            for x in range(high_img.width()):
                px = high_img.pixel(x, y)
                if px == bg_rgb:
                    continue
                lum = relative_luminance(QColor.fromRgb(px))
                if lum > body_lum + 0.03:
                    found_highlight = True
                elif 0.0 < lum < body_lum - 0.01:
                    found_shadow = True
                if found_highlight and found_shadow:
                    break
            if found_highlight and found_shadow:
                break

        self.assertTrue(found_highlight, "Expected brighter specular highlight pixels at zoom=2.0")
        self.assertTrue(found_shadow, "Expected darker shadow edge pixels at zoom=2.0")

    def test_sp04_technical_view_wcag_contrast_and_bg_invalidation(self) -> None:
        """SP-04: Technical View satisfies WCAG >= 2.2 and invalidates Tier-2 on bg change."""
        state = State()
        state.canvas_background_color = "#111111"
        state.zoom_factor = 2.5  # scale = 12.5 px/mm > 10.0 threshold -> also exercises dots
        # Make image with explicit transparent bg and pure black shape so parser keeps #000000
        image = QImage(3, 3, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        for y in range(3):
            for x in range(3):
                image.setPixelColor(x, y, QColor("#000000"))
        layer = Layer(image)
        layer.properties = LayerProperties(position=(8.0, 8.0), pixel_size=(3.0, 3.0))
        layer.embroidery_params = EmbroideryParameters(
            fill_method="contour_fill", fill_underlay=False
        )
        layer.create_partitions(QColor("#ffffff"))
        state.add_layer(layer)

        # Verify contrast helper mathematically
        adjusted_dark_bg = contrasting_thread_color(QColor("#000000"), QColor("#111111"))
        self.assertGreaterEqual(wcag_contrast_ratio(adjusted_dark_bg, QColor("#111111")), 2.2)

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        canvas.view_mode = ViewMode.TECHNICAL_STITCH

        dark_img = canvas.render_to_qimage()
        self.assertGreater(canvas.stitch_cache.tier2_count, 0)
        # Ensure visible bright pixels appear on #111111 background
        max_lum = 0.0
        for y in range(dark_img.height()):
            for x in range(dark_img.width()):
                c = dark_img.pixelColor(x, y)
                if c.name() != "#111111":
                    max_lum = max(max_lum, relative_luminance(c))
        self.assertGreater(max_lum, relative_luminance(QColor("#111111")) + 0.05)

        # Switch background to pure white; Tier-2 must invalidate and pixels must change
        state.canvas_background_color = "#ffffff"
        self.assertEqual(canvas.stitch_cache.tier2_count, 0)

        white_img = canvas.render_to_qimage()
        self.assertNotEqual(_image_bytes(dark_img), _image_bytes(white_img))
        min_lum = 1.0
        for y in range(white_img.height()):
            for x in range(white_img.width()):
                c = white_img.pixelColor(x, y)
                if c.name() != "#ffffff":
                    min_lum = min(min_lum, relative_luminance(c))
        self.assertLess(min_lum, 0.25)

    def test_sp05_partition_uuid_dimming_and_highlight(self) -> None:
        """SP-05: Non-selected partitions dim cleanly to ~35% while selected stays opaque."""
        state = State.load_from_filename(str(EXAMPLES_DIR / "pacman.pixemproj"))
        self.assertIsNotNone(state)
        state.zoom_factor = 1.5

        target_layer = state.layers[0]
        part0_uuid = next(
            uuid for uuid, part in target_layer.partitions.items() if part.name == "#dedeff_0"
        )
        part1_uuid = next(
            uuid for uuid, part in target_layer.partitions.items() if part.name == "#dedeff_1"
        )
        state.selected_layer_uuid = target_layer.uuid

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        canvas.view_mode = ViewMode.REALISTIC_STITCH

        # Render full un-dimmed reference
        target_layer.selected_partition_uuid = None
        img_full = _render_via_paint_to_qimage(
            canvas, show_handles=False, show_selected_partition=True
        )

        # Render with #dedeff_0 selected -> #dedeff_1 dims to ~35%
        target_layer.selected_partition_uuid = part0_uuid
        img_dimmed = _render_via_paint_to_qimage(
            canvas, show_handles=False, show_selected_partition=True
        )

        def part_mean_luma(img: QImage, part_uuid: str) -> float:
            part = target_layer.partitions[part_uuid]
            rects = [s for s in part.route if hasattr(s, "x") and not hasattr(s, "path")]
            scale = state.zoom_factor * 5.0
            ox, oy = target_layer.position.x(), target_layer.position.y()
            pw, ph = target_layer.pixel_size.width(), target_layer.pixel_size.height()
            xs = [ox + (r.x + 0.5) * pw for r in rects]
            ys = [oy + (r.y + 0.5) * ph for r in rects]
            rx0 = int(min(xs) * scale) - 4
            ry0 = int(min(ys) * scale) - 4
            rx1 = int(max(xs) * scale) + 4
            ry1 = int(max(ys) * scale) + 4
            total = 0.0
            count = 0
            for y in range(max(0, ry0), min(img.height(), ry1)):
                for x in range(max(0, rx0), min(img.width(), rx1)):
                    total += relative_luminance(img.pixelColor(x, y))
                    count += 1
            return total / max(1, count)

        luma0_full = part_mean_luma(img_full, part0_uuid)
        luma0_sel = part_mean_luma(img_dimmed, part0_uuid)
        luma1_full = part_mean_luma(img_full, part1_uuid)
        luma1_sel = part_mean_luma(img_dimmed, part1_uuid)

        # Selected partition stays un-dimmed; unselected dims sharply toward background (#000000)
        self.assertGreater(luma0_sel, luma0_full * 0.90)
        self.assertLess(luma1_sel, luma1_full * 0.50)

        # Headless export render_to_qimage ignores selection dimming
        img_export = canvas.render_to_qimage()
        self.assertEqual(_image_bytes(img_export), _image_bytes(img_full))

    def test_sp06_partial_stitch_limit_and_reticle(self) -> None:
        """SP-06: stitch_limit=0 draws nothing; N//2 draws subset + needle reticle at N//2."""
        state = State()
        layer = _make_solid_layer(
            "#00ddff",
            w=4,
            h=4,
            position=(10.0, 10.0),
            pixel_size=(4.0, 4.0),
            fill_method="auto_fill",
        )
        state.add_layer(layer)
        plan = StitchPlanner().plan_project(state.layers, state.hoop_size)
        total_stitches = plan.compute_stats().total_stitches
        self.assertGreaterEqual(total_stitches, 20)

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        canvas.view_mode = ViewMode.REALISTIC_STITCH
        bg = QColor(state.canvas_background_color)

        canvas.stitch_limit = 0
        img_zero = _render_via_paint_to_qimage(canvas, show_handles=False, show_reticle=True)
        self.assertEqual(_count_non_bg_pixels(img_zero, bg), 0)

        half = total_stitches // 2
        canvas.stitch_limit = half
        img_half_reticle = _render_via_paint_to_qimage(
            canvas, show_handles=False, show_reticle=True
        )
        img_half_no_reticle = canvas.render_stitch_preview_qimage(
            ViewMode.REALISTIC_STITCH, max_stitches=half
        )

        canvas.stitch_limit = None
        img_full = _render_via_paint_to_qimage(canvas, show_handles=False, show_reticle=True)

        count_half = _count_non_bg_pixels(img_half_no_reticle, bg)
        count_full = _count_non_bg_pixels(img_full, bg)
        self.assertGreater(count_half, 0)
        self.assertLess(count_half, count_full)
        # Reticle renders around exact half-th STITCH coordinate
        needle_coords: list[tuple[float, float]] = []
        for blk in plan.blocks:
            for run in blk.runs:
                needle_coords.extend(
                    (stitch.x_mm, stitch.y_mm)
                    for stitch in run.stitches
                    if stitch.command == StitchCommand.STITCH
                )
        rx_mm, ry_mm = needle_coords[half - 1]
        scale = state.zoom_factor * 5.0
        rx_px = round(rx_mm * scale)
        ry_px = round(ry_mm * scale)
        diff_near_reticle = False
        for y in range(max(0, ry_px - 8), min(img_half_reticle.height(), ry_px + 9)):
            for x in range(max(0, rx_px - 8), min(img_half_reticle.width(), rx_px + 9)):
                if img_half_reticle.pixel(x, y) != img_half_no_reticle.pixel(x, y):
                    diff_near_reticle = True
                    break
            if diff_near_reticle:
                break
        self.assertTrue(diff_near_reticle, "Expected needle reticle pixels around N//2 coordinate")

    def test_sp07_live_drag_rotate_scale_and_dynamic_jumps(self) -> None:
        """SP-07: Interactive MOVING/ROTATING/SCALING hit Tier-1/2 caches & move jump endpoint."""
        state = State()
        l1 = _make_solid_layer(
            "#ff3333", w=3, h=3, position=(10.0, 10.0), pixel_size=(3.0, 3.0), rotation=35
        )
        l2 = _make_solid_layer(
            "#33ff33", w=3, h=3, position=(60.0, 40.0), pixel_size=(3.0, 3.0), rotation=0
        )
        state.add_layer(l1)
        state.add_layer(l2)
        state.selected_layer_uuid = l1.uuid

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        canvas.resize(canvas.sizeHint())
        canvas.view_mode = ViewMode.REALISTIC_STITCH
        canvas.show_jump_stitches = True
        # Wire position_changed like MainWindow so release commits cleanly
        canvas.position_changed.connect(
            lambda pos: state.set_layer_properties(
                l1,
                LayerProperties(**{**l1.properties.__dict__, "position": (pos.x(), pos.y())}),
            )
        )

        # Warm Tier-1 + Tier-2 caches
        img_before = _render_via_paint_to_qimage(canvas, show_handles=False)
        scale = state.zoom_factor * 5.0
        bg = QColor("#000000")

        with patch.object(
            canvas.stitch_cache._planner,
            "digitize_local_layer",
            autospec=True,
            wraps=canvas.stitch_cache._planner.digitize_local_layer,
        ) as spy_digitize:
            # 1) Simulate MOVING mousePress + mouseMove BEFORE mouseRelease
            start_pt = canvas.world_to_screen(QPointF(14.5, 14.5))
            move_delta_px = QPointF(25.0 * scale, 15.0 * scale)
            canvas.mousePressEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    start_pt,
                    start_pt,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            canvas.mouseMoveEvent(
                QMouseEvent(
                    QEvent.Type.MouseMove,
                    start_pt + move_delta_px,
                    start_pt + move_delta_px,
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertEqual(canvas._mode_status, Canvas.ModeStatus.MOVING)
            img_dragging = _render_via_paint_to_qimage(canvas, show_handles=False)
            self.assertEqual(spy_digitize.call_count, 0)

            # Old L1 area (around 10..19 mm) cleared; new dragged L1 area (35..44 mm) populated
            old_box = (round(10 * scale), round(10 * scale), round(19 * scale), round(19 * scale))
            new_box = (round(34 * scale), round(24 * scale), round(46 * scale), round(36 * scale))
            self.assertEqual(_count_non_bg_pixels(img_dragging, bg, old_box), 0)
            self.assertGreater(_count_non_bg_pixels(img_dragging, bg, new_box), 20)
            self.assertNotEqual(_image_bytes(img_before), _image_bytes(img_dragging))
            # Dynamic jump connector pixels must move out of the old ~22mm exit zone
            old_jump_zone = (
                round(20 * scale),
                round(18 * scale),
                round(25 * scale),
                round(22 * scale),
            )
            self.assertGreater(_count_non_bg_pixels(img_before, bg, old_jump_zone), 0)
            self.assertEqual(_count_non_bg_pixels(img_dragging, bg, old_jump_zone), 0)

            # Release commits position -> assemble_project runs with ZERO Tier-1 re-digitization!
            canvas.mouseReleaseEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    start_pt + move_delta_px,
                    start_pt + move_delta_px,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            img_after_move = _render_via_paint_to_qimage(canvas, show_handles=False)
            self.assertEqual(spy_digitize.call_count, 0)
            self.assertGreater(_count_non_bg_pixels(img_after_move, bg, new_box), 20)

            # 2) Simulate ROTATING preview + release
            handles = canvas._get_layer_handles(l1)
            rot_pt = canvas.world_to_screen(handles[Canvas.HandleType.ROTATION])
            canvas.mousePressEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    rot_pt,
                    rot_pt,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            canvas.mouseMoveEvent(
                QMouseEvent(
                    QEvent.Type.MouseMove,
                    rot_pt + QPointF(30.0, 20.0),
                    rot_pt + QPointF(30.0, 20.0),
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertEqual(canvas._mode_status, Canvas.ModeStatus.ROTATING)
            img_rotating = _render_via_paint_to_qimage(canvas, show_handles=False)
            self.assertEqual(spy_digitize.call_count, 0)
            self.assertNotEqual(_image_bytes(img_after_move), _image_bytes(img_rotating))

            canvas.mouseReleaseEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    rot_pt + QPointF(30.0, 20.0),
                    rot_pt + QPointF(30.0, 20.0),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            _render_via_paint_to_qimage(canvas, show_handles=False)
            self.assertEqual(spy_digitize.call_count, 0)

            # 3) Simulate SCALING preview + mouseReleaseEvent on rotated L1
            handles = canvas._get_layer_handles(l1)
            anchor_tl_before = handles[Canvas.HandleType.TOP_LEFT]
            scale_pt = canvas.world_to_screen(handles[Canvas.HandleType.BOTTOM_RIGHT])
            scale_drag_pt = scale_pt + QPointF(25.0, 25.0)
            canvas.mousePressEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    scale_pt,
                    scale_pt,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            canvas.mouseMoveEvent(
                QMouseEvent(
                    QEvent.Type.MouseMove,
                    scale_drag_pt,
                    scale_drag_pt,
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertEqual(canvas._mode_status, Canvas.ModeStatus.SCALING)
            img_scaling_preview = _render_via_paint_to_qimage(canvas, show_handles=False)
            self.assertEqual(spy_digitize.call_count, 0)

            # Release commits new pixel_size and re-digitizes ONLY rotated L1 (never L2)
            canvas.mouseReleaseEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    scale_drag_pt,
                    scale_drag_pt,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertEqual(canvas._mode_status, Canvas.ModeStatus.IDLE)
            self.assertNotAlmostEqual(l1.pixel_size.width(), 3.0, places=2)
            img_scaling_committed = _render_via_paint_to_qimage(canvas, show_handles=False)
            self.assertEqual(spy_digitize.call_count, 1)
            self.assertEqual([call.args[0].uuid for call in spy_digitize.call_args_list], [l1.uuid])

            # Opposite TOP_LEFT anchor stays pinned and rotated drag preview aligns
            # with committed render.
            handles_after = canvas._get_layer_handles(l1)
            anchor_tl_after = handles_after[Canvas.HandleType.TOP_LEFT]
            self.assertLess(abs(anchor_tl_after.x() - anchor_tl_before.x()), 0.05)
            self.assertLess(abs(anchor_tl_after.y() - anchor_tl_before.y()), 0.05)

            l1_roi = (0, 0, round(53 * scale), img_scaling_preview.height())
            prev_stats = _non_bg_bbox_and_centroid(img_scaling_preview, bg, l1_roi)
            comm_stats = _non_bg_bbox_and_centroid(img_scaling_committed, bg, l1_roi)
            self.assertIsNotNone(prev_stats)
            self.assertIsNotNone(comm_stats)
            for p_val, c_val in zip(prev_stats, comm_stats, strict=True):
                self.assertLessEqual(abs(p_val - c_val), 3.5)

            # 4) Edit L1.embroidery_params -> re-digitizes ONLY L1, NEVER L2!
            spy_digitize.reset_mock()
            new_params = copy.deepcopy(l1.embroidery_params)
            new_params.fill_method = "cross_stitch"
            state.set_layer_embroidery_params(l1, new_params)
            _render_via_paint_to_qimage(canvas, show_handles=False)
            self.assertEqual(spy_digitize.call_count, 1)
            digitized_uuids = [call.args[0].uuid for call in spy_digitize.call_args_list]
            self.assertEqual(digitized_uuids, [l1.uuid])

    def test_sp08_space_drag_pan_in_stitch_views(self) -> None:
        """SP-08: Hold Space + Left drag pans free-camera Canvas cleanly in stitch views."""
        state = State()
        state.zoom_factor = 3.0
        state.add_layer(_make_solid_layer("#ff00aa", w=4, h=4))

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        self.addCleanup(canvas.close)
        canvas.resize(400, 300)
        canvas.show()
        self.app.processEvents()

        for mode in (ViewMode.REALISTIC_STITCH, ViewMode.TECHNICAL_STITCH):
            with self.subTest(view_mode=mode):
                canvas.view_mode = mode
                canvas.center_on_hoop()
                before_center = canvas.view_center_mm

                canvas.keyPressEvent(
                    QKeyEvent(
                        QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier
                    )
                )
                self.assertTrue(canvas._space_held)
                self.assertEqual(canvas.cursor().shape(), Qt.CursorShape.OpenHandCursor)

                p0 = QPointF(120.0, 120.0)
                p1 = QPointF(70.0, 80.0)
                canvas.mousePressEvent(
                    QMouseEvent(
                        QEvent.Type.MouseButtonPress,
                        p0,
                        p0,
                        Qt.MouseButton.LeftButton,
                        Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier,
                    )
                )
                canvas.mouseMoveEvent(
                    QMouseEvent(
                        QEvent.Type.MouseMove,
                        p1,
                        p1,
                        Qt.MouseButton.NoButton,
                        Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier,
                    )
                )
                canvas.mouseReleaseEvent(
                    QMouseEvent(
                        QEvent.Type.MouseButtonRelease,
                        p1,
                        p1,
                        Qt.MouseButton.LeftButton,
                        Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier,
                    )
                )
                after_center = canvas.view_center_mm
                scale = state.zoom_factor * 5.0
                self.assertAlmostEqual(after_center.x() - before_center.x(), 50.0 / scale)
                self.assertAlmostEqual(after_center.y() - before_center.y(), 40.0 / scale)

                canvas.keyReleaseEvent(
                    QKeyEvent(
                        QEvent.Type.KeyRelease, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier
                    )
                )
                self.assertFalse(canvas._space_held)

    def test_sp09_stateless_preview_qimage_and_negative_coords(self) -> None:
        """SP-09: Negative layer coords do not crash QImage; stateless preview preserves state."""
        state = State()
        neg_partial = _make_solid_layer(
            "#ff8800",
            w=4,
            h=3,
            position=(-15.0, -10.0),
            pixel_size=(8.0, 8.0),
            fill_method="cross_stitch",
        )
        neg_only = _make_solid_layer(
            "#00ffcc",
            w=2,
            h=2,
            position=(-30.0, -25.0),
            pixel_size=(2.0, 2.0),
            fill_method="contour_fill",
        )
        state.add_layer(neg_partial)
        state.add_layer(neg_only)
        state.selected_layer_uuid = neg_partial.uuid

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        self.assertIs(canvas.view_mode, ViewMode.PIXEL)
        self.assertIsNone(canvas.stitch_limit)

        preview = canvas.render_stitch_preview_qimage(ViewMode.TECHNICAL_STITCH, max_stitches=40)
        self.assertIsNotNone(preview)
        self.assertGreater(preview.width(), 0)
        self.assertGreater(preview.height(), 0)
        self.assertGreater(_count_non_bg_pixels(preview, QColor("#000000")), 0)

        # Canvas properties must stay completely untouched after stateless render
        self.assertIs(canvas.view_mode, ViewMode.PIXEL)
        self.assertIsNone(canvas.stitch_limit)

        # Compare interactive (with handles) vs render_to_qimage (no handles) vs stateless preview
        canvas.view_mode = ViewMode.REALISTIC_STITCH
        interactive_with_handles = _render_via_paint_to_qimage(canvas, show_handles=True)
        exported_no_handles = canvas.render_to_qimage()
        stateless_real = canvas.render_stitch_preview_qimage(ViewMode.REALISTIC_STITCH)

        self.assertEqual(_image_bytes(exported_no_handles), _image_bytes(stateless_real))
        self.assertNotEqual(
            _image_bytes(exported_no_handles), _image_bytes(interactive_with_handles)
        )

    def test_async_digitization_generation_discard_and_cleanup(self) -> None:
        """Async >2,500 px digitization discards stale generation_ids and survives cleanup."""
        state = State.load_from_filename(str(EXAMPLES_DIR / "outrun.pixemproj"))
        self.assertIsNotNone(state)
        cache = StitchPlanCache(state)
        updated_plans = []
        cache.plan_updated.connect(updated_plans.append)

        # Trigger async digitization (> 2,500 Rects in outrun.pixemproj)
        cache.request_plan(state, allow_async=True)
        self.assertTrue(cache.is_digitizing)
        gen1 = cache.generation_id

        # Deliver an artificial stale worker completion matching old gen_id after bump
        cache._generation_id += 1
        cache._on_worker_finished(gen1, {})
        self.assertEqual(len(updated_plans), 0)

        # ensure_up_to_date synchronously returns latest full StitchPlan even while worker in flight
        sync_plan = cache.ensure_up_to_date(state)
        self.assertGreater(sync_plan.compute_stats().total_stitches, 0)
        self.assertFalse(cache.is_digitizing)

        # Start another async run on a fresh cache and tear down mid-flight safely
        cache2 = StitchPlanCache(state)
        cache2.request_plan(state, allow_async=True)
        cache2.cleanup()
        cache2.deleteLater()
        QThreadPool.globalInstance().waitForDone(3000)
        self.app.processEvents()
        cache.cleanup()

    def test_realistic_shader_diagonal_normal_and_tinted_shadow_highlight(self) -> None:
        """Realistic Pass 3 shifts along perp normal on 45 deg and Pass 1/3 mix thread tint."""
        scale = 50.0  # w_mm = 0.38 -> w_px = 19.0 px; clears 0.5 px AA between body and highlight
        thread = QColor("#2050c0")
        expected_shadow = QColor(16, 40, 96)  # 50% mixed toward #000000
        expected_highlight = QColor(132, 159, 220)  # 45% mixed toward #ffffff

        for bg_hex in ("#ffffff", "#000000"):
            img = QImage(600, 600, QImage.Format.Format_ARGB32)
            bg = QColor(bg_hex)
            img.fill(bg)
            painter = QPainter(img)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.scale(scale, scale)
            _draw_realistic_segments(
                painter,
                segments=[((2.0, 2.0), (10.0, 10.0))],
                color=thread,
                scale=scale,
            )
            painter.end()

            # Midpoint (6, 6) -> (300, 300) sits within body hue (#2050c0) rather than highlight
            center_c = img.pixelColor(300, 300)
            self.assertLessEqual(abs(center_c.red() - thread.red()), 4)
            self.assertLessEqual(abs(center_c.green() - thread.green()), 4)
            self.assertLessEqual(abs(center_c.blue() - thread.blue()), 4)

            # Upper-right normal (+2.8 px offset) -> Pass 3 tinted highlight (#849fdc)
            hi_c = img.pixelColor(302, 298)
            self.assertEqual(
                (hi_c.red(), hi_c.green(), hi_c.blue()),
                (expected_highlight.red(), expected_highlight.green(), expected_highlight.blue()),
            )

            # Lower-left shadow shoulder (~8.5 px offset) -> Pass 1 tinted shadow (#102860)
            sh_c = img.pixelColor(294, 306)
            self.assertLessEqual(abs(sh_c.red() - expected_shadow.red()), 2)
            self.assertLessEqual(abs(sh_c.green() - expected_shadow.green()), 2)
            self.assertLessEqual(abs(sh_c.blue() - expected_shadow.blue()), 2)
            self.assertGreater(sh_c.blue(), sh_c.red() * 3)

            # Anti-diagonal (-45 deg) segment highlights symmetrically on its top-left shoulder
            img_anti = QImage(600, 600, QImage.Format.Format_ARGB32)
            img_anti.fill(bg)
            p_anti = QPainter(img_anti)
            p_anti.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p_anti.scale(scale, scale)
            _draw_realistic_segments(
                p_anti,
                segments=[((10.0, 2.0), (2.0, 10.0))],
                color=thread,
                scale=scale,
            )
            p_anti.end()
            anti_hi = img_anti.pixelColor(298, 298)
            self.assertEqual(
                (anti_hi.red(), anti_hi.green(), anti_hi.blue()),
                (expected_highlight.red(), expected_highlight.green(), expected_highlight.blue()),
            )

            # Neutral gray (127, 127, 127) alpha-black halos must never appear
            neutral_gray_found = False
            for y in range(280, 320):
                for x in range(280, 320):
                    px = img.pixelColor(x, y)
                    if (
                        abs(px.red() - px.green()) <= 2
                        and abs(px.green() - px.blue()) <= 2
                        and 80 <= px.red() <= 180
                    ):
                        neutral_gray_found = True
            self.assertFalse(neutral_gray_found, f"Unexpected neutral gray halo on {bg_hex}")

    def test_underlay_opacity_parity_across_playback_states(self) -> None:
        """Underlay keeps exact 0.15 * layer.opacity across full, partial, and stitch_limit=0."""
        state = State()
        layer = _make_solid_layer(
            "#ff0000",
            w=1,
            h=1,
            position=(5.0, 5.0),
            pixel_size=(8.0, 8.0),
            fill_method="cross_stitch",
            fill_underlay=False,
        )
        props = copy.deepcopy(layer.properties)
        props.opacity = 0.5
        layer.properties = props
        state.add_layer(layer)

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        canvas.resize(canvas.sizeHint())
        canvas.view_mode = ViewMode.REALISTIC_STITCH
        canvas.show_pixel_underlay_in_stitch_view = True

        # Top-center interior point (9.0 mm, 7.0 mm) is clear of cross_stitch diagonals & edges
        scale = state.zoom_factor * 5.0
        sx = round(9.0 * scale)
        sy = round(7.0 * scale)

        canvas.stitch_limit = None
        img_full = _render_via_paint_to_qimage(canvas, show_handles=False, show_reticle=False)
        canvas.stitch_limit = 2
        img_partial = _render_via_paint_to_qimage(canvas, show_handles=False, show_reticle=False)
        canvas.stitch_limit = 0
        img_zero = _render_via_paint_to_qimage(canvas, show_handles=False, show_reticle=False)

        c_full = img_full.pixelColor(sx, sy)
        c_partial = img_partial.pixelColor(sx, sy)
        c_zero = img_zero.pixelColor(sx, sy)

        # Effective opacity on #000000 background: round(255 * 0.5 * 0.15) == 19
        # (+/- 1 LSB; never 38).
        for sample in (c_full, c_partial, c_zero):
            self.assertGreaterEqual(sample.red(), 17)
            self.assertLessEqual(sample.red(), 21)
            self.assertEqual(sample.green(), 0)
            self.assertEqual(sample.blue(), 0)
        self.assertEqual(c_full.red(), c_partial.red())
        self.assertLessEqual(abs(c_partial.red() - c_zero.red()), 1)

    def test_disposed_stitch_cache_ignores_bind_and_ensure_up_to_date(self) -> None:
        """Calling bind_state() or ensure_up_to_date() after cleanup() stays a clean no-op."""
        state = State()
        layer = _make_solid_layer("#22cc88", w=3, h=3)
        state.add_layer(layer)

        cache = StitchPlanCache(state)
        warm_plan = cache.ensure_up_to_date(state)
        self.assertGreater(warm_plan.compute_stats().total_stitches, 0)

        cache.cleanup()
        self.assertIsNone(cache._state)
        self.assertEqual(cache.tier1_count, 0)

        with patch.object(
            cache._planner,
            "digitize_local_layer",
            autospec=True,
            wraps=cache._planner.digitize_local_layer,
        ) as spy_digitize:
            cache.bind_state(state)
            self.assertIsNone(cache._state)

            disposed_plan = cache.ensure_up_to_date(state)
            self.assertEqual(disposed_plan.compute_stats().total_stitches, 0)
            self.assertIsNone(cache._state)
            self.assertEqual(spy_digitize.call_count, 0)

            new_params = copy.deepcopy(layer.embroidery_params)
            new_params.fill_method = "cross_stitch"
            state.set_layer_embroidery_params(layer, new_params)
            self.assertEqual(cache.tier1_count, 0)
            self.assertEqual(spy_digitize.call_count, 0)

    def test_async_rebind_unbind_canvas_state_and_empty_sync_reset_is_digitizing(self) -> None:
        """Mid-worker bind/unbind, Canvas.state=, and empty sync reset is_digitizing."""

        def make_large_state() -> State:
            st = State()
            st.add_layer(
                _make_solid_layer(
                    "#3388ff",
                    w=60,
                    h=60,
                    position=(2.0, 2.0),
                    pixel_size=(1.0, 1.0),
                    fill_method="contour_fill",
                )
            )
            return st

        # 1. bind_state(empty_state) mid-async-worker resets is_digitizing immediately & stays False
        large_state = make_large_state()
        empty_state = State()
        cache = StitchPlanCache(large_state)
        self.addCleanup(cache.cleanup)
        started_count = 0
        finished_count = 0

        def on_started() -> None:
            nonlocal started_count
            started_count += 1

        def on_finished() -> None:
            nonlocal finished_count
            finished_count += 1

        cache.digitization_started.connect(on_started)
        cache.digitization_finished.connect(on_finished)

        entered = threading.Event()
        release = threading.Event()
        orig_digitize = cache.planner.digitize_local_layer

        def gated_digitize(layer: object, cancel_event: object = None) -> object:
            entered.set()
            release.wait(timeout=3.0)
            return orig_digitize(layer, cancel_event=cancel_event)

        with patch.object(
            cache.planner, "digitize_local_layer", autospec=True, side_effect=gated_digitize
        ):
            cache.request_plan(large_state, allow_async=True)
            self.assertTrue(entered.wait(timeout=2.0))
            self.assertTrue(cache.is_digitizing)
            self.assertEqual(started_count, 1)
            self.assertEqual(finished_count, 0)

            cache.bind_state(empty_state)
            self.assertFalse(cache.is_digitizing)
            self.assertIsNone(cache.plan)
            self.assertEqual(finished_count, 1)

            release.set()
            QThreadPool.globalInstance().waitForDone(3000)
            self.app.processEvents()
            self.assertFalse(cache.is_digitizing)
            self.assertEqual(finished_count, 1)

            post_plan = cache.request_plan(empty_state, allow_async=True)
            self.assertIsNotNone(post_plan)
            self.assertEqual(post_plan.compute_stats().total_stitches, 0)
            self.assertFalse(cache.is_digitizing)
            self.assertEqual(finished_count, 1)

        # 2. unbind_state() mid-async-worker resets is_digitizing immediately & discards worker
        cache_unbind = StitchPlanCache(large_state)
        self.addCleanup(cache_unbind.cleanup)
        unbind_finished = 0

        def on_unbind_finished() -> None:
            nonlocal unbind_finished
            unbind_finished += 1

        cache_unbind.digitization_finished.connect(on_unbind_finished)
        entered.clear()
        release.clear()
        orig_unbind_digitize = cache_unbind.planner.digitize_local_layer

        def gated_unbind_digitize(layer: object, cancel_event: object = None) -> object:
            entered.set()
            release.wait(timeout=3.0)
            return orig_unbind_digitize(layer, cancel_event=cancel_event)

        with patch.object(
            cache_unbind.planner,
            "digitize_local_layer",
            autospec=True,
            side_effect=gated_unbind_digitize,
        ):
            cache_unbind.request_plan(large_state, allow_async=True)
            self.assertTrue(entered.wait(timeout=2.0))
            self.assertTrue(cache_unbind.is_digitizing)

            cache_unbind.unbind_state()
            self.assertFalse(cache_unbind.is_digitizing)
            self.assertEqual(unbind_finished, 1)

            release.set()
            QThreadPool.globalInstance().waitForDone(3000)
            self.app.processEvents()
            self.assertFalse(cache_unbind.is_digitizing)
            self.assertEqual(unbind_finished, 1)

            rebound_plan = cache_unbind.request_plan(empty_state, allow_async=True)
            self.assertIsNotNone(rebound_plan)
            self.assertEqual(rebound_plan.compute_stats().total_stitches, 0)
            self.assertFalse(cache_unbind.is_digitizing)

        # 3. Canvas.state = new_empty_state mid-async-worker resets
        # canvas.stitch_cache.is_digitizing.
        canvas = Canvas(large_state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        canvas_finished = 0

        def on_canvas_finished() -> None:
            nonlocal canvas_finished
            canvas_finished += 1

        canvas.stitch_cache.digitization_finished.connect(on_canvas_finished)
        entered.clear()
        release.clear()
        orig_canvas_digitize = canvas.stitch_cache.planner.digitize_local_layer

        def gated_canvas_digitize(layer: object, cancel_event: object = None) -> object:
            entered.set()
            release.wait(timeout=3.0)
            return orig_canvas_digitize(layer, cancel_event=cancel_event)

        with patch.object(
            canvas.stitch_cache.planner,
            "digitize_local_layer",
            autospec=True,
            side_effect=gated_canvas_digitize,
        ):
            canvas.stitch_cache.request_plan(large_state, allow_async=True)
            self.assertTrue(entered.wait(timeout=2.0))
            self.assertTrue(canvas.stitch_cache.is_digitizing)

            canvas.state = empty_state
            self.assertFalse(canvas.stitch_cache.is_digitizing)
            self.assertEqual(canvas_finished, 1)

            release.set()
            QThreadPool.globalInstance().waitForDone(3000)
            self.app.processEvents()
            self.assertFalse(canvas.stitch_cache.is_digitizing)
            self.assertEqual(canvas_finished, 1)

            empty_canvas_plan = canvas.stitch_cache.request_plan(empty_state, allow_async=True)
            self.assertIsNotNone(empty_canvas_plan)
            self.assertFalse(canvas.stitch_cache.is_digitizing)

        # 4. Deleting the dirty layer mid-worker + request_plan(same_state) clears is_digitizing
        same_state = make_large_state()
        cache_sync = StitchPlanCache(same_state)
        self.addCleanup(cache_sync.cleanup)
        sync_finished = 0

        def on_sync_finished() -> None:
            nonlocal sync_finished
            sync_finished += 1

        cache_sync.digitization_finished.connect(on_sync_finished)
        entered.clear()
        release.clear()
        orig_sync_digitize = cache_sync.planner.digitize_local_layer

        def gated_sync_digitize(layer: object, cancel_event: object = None) -> object:
            entered.set()
            release.wait(timeout=3.0)
            return orig_sync_digitize(layer, cancel_event=cancel_event)

        with patch.object(
            cache_sync.planner,
            "digitize_local_layer",
            autospec=True,
            side_effect=gated_sync_digitize,
        ):
            cache_sync.request_plan(same_state, allow_async=True)
            self.assertTrue(entered.wait(timeout=2.0))
            self.assertTrue(cache_sync.is_digitizing)

            same_state.delete_layer(same_state.layers[0])
            synced_plan = cache_sync.request_plan(same_state, allow_async=True)
            self.assertIsNotNone(synced_plan)
            self.assertEqual(synced_plan.compute_stats().total_stitches, 0)
            self.assertFalse(cache_sync.is_digitizing)
            self.assertEqual(sync_finished, 1)

            release.set()
            QThreadPool.globalInstance().waitForDone(3000)
            self.app.processEvents()
            self.assertFalse(cache_sync.is_digitizing)
            self.assertEqual(sync_finished, 1)

        # 5. Superseding an in-flight worker keeps is_digitizing True
        # continuously; cleanup is silent.
        cache_replace = StitchPlanCache(large_state)
        self.addCleanup(cache_replace.cleanup)
        rep_events: list[str] = []
        cache_replace.digitization_started.connect(lambda: rep_events.append("start"))
        cache_replace.digitization_finished.connect(lambda: rep_events.append("finish"))
        cache_replace.request_plan(large_state, allow_async=True)
        self.assertTrue(cache_replace.is_digitizing)
        large_layer = large_state.layers[0]
        alt_params = copy.deepcopy(large_layer.embroidery_params)
        alt_params.fill_method = "cross_stitch"
        large_state.set_layer_embroidery_params(large_layer, alt_params)
        cache_replace.request_plan(large_state, allow_async=True)
        self.assertTrue(cache_replace.is_digitizing)
        self.assertEqual(rep_events, ["start"])
        QThreadPool.globalInstance().waitForDone(3000)
        self.app.processEvents()
        self.assertFalse(cache_replace.is_digitizing)
        self.assertEqual(rep_events, ["start", "finish"])

        cache_dispose = StitchPlanCache(large_state)
        disposed_finished = 0

        def on_disposed_finished() -> None:
            nonlocal disposed_finished
            disposed_finished += 1

        cache_dispose.digitization_finished.connect(on_disposed_finished)
        cache_dispose.request_plan(large_state, allow_async=True)
        self.assertTrue(cache_dispose.is_digitizing)
        cache_dispose.cleanup()
        self.assertFalse(cache_dispose.is_digitizing)
        QThreadPool.globalInstance().waitForDone(3000)
        self.app.processEvents()
        self.assertFalse(cache_dispose.is_digitizing)
        self.assertEqual(disposed_finished, 0)

    def test_sp10_low_zoom_circular_fill_hidpi_cache_keys_and_preview_cap(self) -> None:
        """Low-zoom circular_fill, HiDPI DPR cache keys, preview cap, and worker errors."""
        state = State()
        state.add_layer(
            _make_solid_layer(
                "#3399ff",
                w=4,
                h=4,
                pixel_size=(2.0, 2.0),
                fill_method="circular_fill",
            )
        )
        state.zoom_factor = 0.25
        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        img_low = canvas.render_stitch_preview_qimage(ViewMode.REALISTIC_STITCH, show_hoop=False)
        self.assertIsNotNone(img_low)
        self.assertGreater(_count_non_bg_pixels(img_low, QColor("#000000")), 10)

        # HiDPI (dpr=2.0) populates its own Tier-2 cache tile alongside dpr=1.0.
        state.zoom_factor = 1.0
        canvas.stitch_cache.invalidate_tier2()
        canvas.recalculate_fixed_size()
        canvas.stitch_cache.ensure_up_to_date(state)
        img1x = canvas.render_stitch_preview_qimage(ViewMode.REALISTIC_STITCH, show_hoop=False)
        self.assertIsNotNone(img1x)
        img2x = QImage(canvas.sizeHint() * 2, QImage.Format.Format_ARGB32_Premultiplied)
        img2x.setDevicePixelRatio(2.0)
        canvas._paint_to_qimage(
            img2x,
            True,
            False,
            False,
            show_handles=False,
            view_mode_override=ViewMode.REALISTIC_STITCH,
            show_reticle=False,
        )
        dpr1_entries = [
            entry
            for entry in canvas.stitch_cache._tier2_cache.values()
            if entry.stitch_image.devicePixelRatio() == 1.0
        ]
        dpr2_entries = [
            entry
            for entry in canvas.stitch_cache._tier2_cache.values()
            if entry.stitch_image.devicePixelRatio() == 2.0
        ]
        self.assertEqual(len(dpr1_entries), 1)
        self.assertEqual(len(dpr2_entries), 1)
        self.assertGreater(
            dpr2_entries[0].stitch_image.width(), dpr1_entries[0].stitch_image.width()
        )

        # Oversized zoom caps preview output to MAX_PREVIEW_IMAGE_DIM while still drawing content.
        state.zoom_factor = 40.0
        capped_img = canvas.render_stitch_preview_qimage(ViewMode.REALISTIC_STITCH, show_hoop=False)
        self.assertIsNotNone(capped_img)
        self.assertLessEqual(max(capped_img.width(), capped_img.height()), 4096)
        self.assertGreater(_count_non_bg_pixels(capped_img, QColor("#000000")), 50)

        # Non-finite layer geometry must not crash sizeHint().
        state.layers[0].properties.position = (float("nan"), 0.0)
        hint = canvas.sizeHint()
        self.assertGreater(hint.width(), 0)
        self.assertGreater(hint.height(), 0)

        # Worker exceptions record an empty local plan so is_digitizing settles cleanly.
        err_state = State()
        err_state.add_layer(
            _make_solid_layer(
                "#3388ff",
                w=60,
                h=60,
                position=(2.0, 2.0),
                pixel_size=(1.0, 1.0),
                fill_method="contour_fill",
            )
        )
        err_cache = StitchPlanCache(err_state)
        self.addCleanup(err_cache.cleanup)
        finished_hits = 0

        def on_err_finish() -> None:
            nonlocal finished_hits
            finished_hits += 1

        err_cache.digitization_finished.connect(on_err_finish)
        with patch.object(
            err_cache.planner,
            "digitize_local_layer",
            autospec=True,
            side_effect=RuntimeError("boom"),
        ):
            err_cache.request_plan(err_state, allow_async=True)
            QThreadPool.globalInstance().waitForDone(3000)
            self.app.processEvents()
        self.assertFalse(err_cache.is_digitizing)
        self.assertEqual(finished_hits, 1)

    def test_multi_layer_tier2_pruning_keeps_untouched_layers_and_high_zoom_falls_back(
        self,
    ) -> None:
        """Pruning one layer leaves untouched layers cached; oversized tiles fall back safely."""
        state = State()
        layer1 = _make_solid_layer("#ff3300", w=4, h=4, position=(0.0, 0.0), pixel_size=(2.0, 2.0))
        layer2 = _make_solid_layer("#00aa44", w=4, h=4, position=(12.0, 0.0), pixel_size=(2.0, 2.0))
        state.add_layer(layer1)
        state.add_layer(layer2)
        state.zoom_factor = 1.0

        canvas = Canvas(state)
        self.addCleanup(canvas.stitch_cache.cleanup)
        img_both = canvas.render_stitch_preview_qimage(ViewMode.REALISTIC_STITCH, show_hoop=False)
        self.assertIsNotNone(img_both)

        l1_entries = [
            (key, entry)
            for key, entry in canvas.stitch_cache._tier2_cache.items()
            if key[0] == layer1.uuid
        ]
        self.assertEqual(len(l1_entries), 1)
        orig_l1_key, orig_l1_entry = l1_entries[0]

        # Editing only layer 2 must preserve layer 1's cached Tier-2 tile instance.
        alt_params = copy.deepcopy(layer2.embroidery_params)
        alt_params.fill_method = "cross_stitch"
        state.set_layer_embroidery_params(layer2, alt_params)
        img_after = canvas.render_stitch_preview_qimage(ViewMode.REALISTIC_STITCH, show_hoop=False)
        self.assertIsNotNone(img_after)
        self.assertIn(orig_l1_key, canvas.stitch_cache._tier2_cache)
        self.assertIs(canvas.stitch_cache._tier2_cache[orig_l1_key], orig_l1_entry)

        # Exceeding MAX_TIER2_TILE_DIM skips Tier-2 tile allocation and falls back to live painting.
        canvas.stitch_cache.invalidate_tier2()
        with patch.object(canvas_mod, "MAX_TIER2_TILE_DIM", 16):
            fallback_img = canvas.render_stitch_preview_qimage(
                ViewMode.REALISTIC_STITCH, show_hoop=False
            )
        self.assertIsNotNone(fallback_img)
        self.assertEqual(len(canvas.stitch_cache._tier2_cache), 0)
        self.assertGreater(_count_non_bg_pixels(fallback_img, QColor("#000000")), 10)


class TestStitchRenderingPrimitives(unittest.TestCase):
    """Tests SR-01..SR-04 for extracted stitch_rendering primitives and canvas re-exports."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_sr01_view_mode_identity_and_reexport_parity(self) -> None:
        """SR-01: Canvas re-exports share exact object identity with stitch_rendering."""
        self.assertIs(canvas_mod.ViewMode, stitch_rendering.ViewMode)
        self.assertIs(Canvas.ViewMode, stitch_rendering.ViewMode)
        self.assertIs(ViewMode(0), ViewMode.PIXEL)

        identity_pairs = [
            ("THREAD_WIDTH_MM", "THREAD_WIDTH_MM"),
            ("THREE_PASS_MIN_WIDTH_PX", "THREE_PASS_MIN_WIDTH_PX"),
            ("HIGH_ZOOM_DOT_SCALE_THRESHOLD", "HIGH_ZOOM_DOT_SCALE_THRESHOLD"),
            ("WCAG_TECHNICAL_MIN_RATIO", "WCAG_TECHNICAL_MIN_RATIO"),
            ("relative_luminance", "relative_luminance"),
            ("wcag_contrast_ratio", "wcag_contrast_ratio"),
            ("contrasting_thread_color", "contrasting_thread_color"),
            ("_mix_color", "mix_color"),
            ("_draw_realistic_single_pass", "draw_realistic_single_pass"),
            ("_build_realistic_thread_lines", "build_realistic_thread_lines"),
            ("_draw_realistic_segments", "draw_realistic_segments"),
            ("_draw_technical_segments", "draw_technical_segments"),
            ("_draw_dashed_jumps", "draw_dashed_jumps"),
            ("_PrimitiveBucket", "PrimitiveBucket"),
            ("_extract_block_buckets", "extract_block_buckets"),
            ("_draw_primitive_bucket", "draw_primitive_bucket"),
        ]
        for canvas_attr, sr_attr in identity_pairs:
            with self.subTest(canvas_attr=canvas_attr, sr_attr=sr_attr):
                self.assertIs(getattr(canvas_mod, canvas_attr), getattr(stitch_rendering, sr_attr))

    def test_sr02_high_dpi_min_stroke_floor_and_dot_override(self) -> None:
        """SR-02: min_stroke_mm enforces visible strokes/markers/dashes at 1200 DPI."""
        scale_1200_dpi = 1200.0 / 25.4  # ~47.244 px/mm
        bg = QColor("#ffffff")
        thread = QColor("#0044aa")

        bucket = stitch_rendering.PrimitiveBucket()
        bucket.segments = [((2.0, 5.0), (12.0, 5.0))]
        # Place isolated penetration dot clear of the line so dot toggle is directly measurable.
        bucket.dot_points = [(7.0, 2.5)]
        bucket.start_points = [(2.0, 5.0)]
        bucket.trim_points = [(12.0, 5.0)]

        def render_bucket(min_stroke_mm: float, draw_dots: bool | None) -> QImage:
            img = QImage(700, 450, QImage.Format.Format_ARGB32)
            img.fill(bg)
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.scale(scale_1200_dpi, scale_1200_dpi)
            stitch_rendering.draw_primitive_bucket(
                p,
                bucket,
                color=thread,
                bg_color=bg,
                view_mode=ViewMode.TECHNICAL_STITCH,
                scale=scale_1200_dpi,
                min_stroke_mm=min_stroke_mm,
                draw_penetration_dots=draw_dots,
            )
            p.end()
            return img

        legacy_img = render_bucket(min_stroke_mm=0.0, draw_dots=None)
        report_img = render_bucket(min_stroke_mm=0.18, draw_dots=False)

        # Measure vertical stroke thickness at line midpoint x = 7.0 mm.
        mid_x = round(7.0 * scale_1200_dpi)
        mid_y = round(5.0 * scale_1200_dpi)

        def vertical_thickness(img: QImage) -> int:
            return sum(1 for y in range(mid_y - 15, mid_y + 16) if img.pixelColor(mid_x, y) != bg)

        legacy_thickness = vertical_thickness(legacy_img)
        report_thickness = vertical_thickness(report_img)
        self.assertLessEqual(legacy_thickness, 3)
        self.assertGreaterEqual(report_thickness, 6)

        # Legacy draws penetration dot at (7.0, 2.5) because scale > 10.0; report omits it.
        dot_roi = (
            round(7.0 * scale_1200_dpi) - 6,
            round(2.5 * scale_1200_dpi) - 6,
            round(7.0 * scale_1200_dpi) + 7,
            round(2.5 * scale_1200_dpi) + 7,
        )
        self.assertGreater(_count_non_bg_pixels(legacy_img, bg, dot_roi), 0)
        self.assertEqual(_count_non_bg_pixels(report_img, bg, dot_roi), 0)

        # Report mode enlarges start circle (radius ~17 px) & trim square (half-side ~17 px).
        start_ring_sample = report_img.pixelColor(
            round(2.0 * scale_1200_dpi),
            round((5.0 - 0.36) * scale_1200_dpi),
        )
        self.assertNotEqual(start_ring_sample, bg)
        trim_edge_sample = report_img.pixelColor(
            round((12.0 + 0.36) * scale_1200_dpi),
            round(5.0 * scale_1200_dpi),
        )
        self.assertNotEqual(trim_edge_sample, bg)

        # Dashed jumps at 1200 DPI with min_stroke_mm=0.18 produce visible painted & blank gaps.
        jump_img = QImage(700, 300, QImage.Format.Format_ARGB32)
        jump_img.fill(bg)
        jp = QPainter(jump_img)
        jp.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        jp.scale(scale_1200_dpi, scale_1200_dpi)
        stitch_rendering.draw_dashed_jumps(
            jp,
            [((2.0, 3.0), (12.0, 3.0))],
            scale=scale_1200_dpi,
            min_stroke_mm=0.18,
        )
        jp.end()

        jy = round(3.0 * scale_1200_dpi)
        jx0 = round(2.2 * scale_1200_dpi)
        jx1 = round(11.8 * scale_1200_dpi)
        row_states = [jump_img.pixelColor(x, jy) != bg for x in range(jx0, jx1)]
        transitions = sum(1 for a, b in itertools.pairwise(row_states) if a != b)
        self.assertTrue(any(row_states))
        self.assertFalse(all(row_states))
        self.assertGreaterEqual(transitions, 4)

    def test_sr03_draw_color_blocks_coalesced_jumps_and_modes(self) -> None:
        """SR-03: draw_color_blocks renders intra/cross-block jumps when layer_uuid is None."""
        matcher = ThreadMatcher()
        blk1 = ColorBlock(
            color_hex="#d02020",
            thread=matcher.match("#d02020", preserve_color=True),
            layer_uuid=None,
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(2.0, 4.0, StitchCommand.STITCH),
                        Stitch(6.0, 4.0, StitchCommand.STITCH),
                        Stitch(6.0, 10.0, StitchCommand.JUMP),
                        Stitch(8.0, 10.0, StitchCommand.STITCH),
                    ]
                )
            ],
        )
        blk2 = ColorBlock(
            color_hex="#2060d0",
            thread=matcher.match("#2060d0", preserve_color=True),
            layer_uuid=None,
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(13.0, 10.0, StitchCommand.STITCH),
                        Stitch(17.0, 10.0, StitchCommand.STITCH),
                    ]
                )
            ],
        )
        bg = QColor("#ffffff")
        scale = 10.0

        for mode in (ViewMode.REALISTIC_STITCH, ViewMode.TECHNICAL_STITCH):
            with self.subTest(view_mode=mode):
                img_no_jumps = QImage(200, 150, QImage.Format.Format_ARGB32)
                img_no_jumps.fill(bg)
                p1 = QPainter(img_no_jumps)
                p1.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                p1.scale(scale, scale)
                stitch_rendering.draw_color_blocks(
                    p1,
                    [blk1, blk2],
                    view_mode=mode,
                    bg_color=bg,
                    scale_px_per_mm=scale,
                    show_jumps=False,
                )
                p1.end()

                img_jumps = QImage(200, 150, QImage.Format.Format_ARGB32)
                img_jumps.fill(bg)
                p2 = QPainter(img_jumps)
                p2.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                p2.scale(scale, scale)
                stitch_rendering.draw_color_blocks(
                    p2,
                    [blk1, blk2],
                    view_mode=mode,
                    bg_color=bg,
                    scale_px_per_mm=scale,
                    show_jumps=True,
                )
                p2.end()

                # Intra-block jump region: x=6.0 mm, y in [5.0, 9.0] mm
                intra_roi = (58, 50, 63, 90)
                self.assertEqual(_count_non_bg_pixels(img_no_jumps, bg, intra_roi), 0)
                self.assertGreater(_count_non_bg_pixels(img_jumps, bg, intra_roi), 0)

                # Cross-block jump region (5.0 mm gap): x in [9.0, 12.0] mm, y=10.0 mm
                cross_roi = (90, 98, 120, 103)
                self.assertEqual(_count_non_bg_pixels(img_no_jumps, bg, cross_roi), 0)
                self.assertGreater(_count_non_bg_pixels(img_jumps, bg, cross_roi), 0)

    def test_sr04_ghost_silhouette_no_double_darkening_and_degenerate_bounds(self) -> None:
        """SR-04: Ghost silhouette has uniform alpha on overlaps & guards 0-span bounds."""
        matcher = ThreadMatcher()
        overlap_blocks = [
            ColorBlock(
                color_hex="#ff0000",
                thread=matcher.match("#ff0000", preserve_color=True),
                runs=[
                    StitchRun(
                        stitches=[
                            Stitch(0.0, 5.0, StitchCommand.STITCH),
                            Stitch(10.0, 5.0, StitchCommand.STITCH),
                        ]
                    ),
                    StitchRun(
                        stitches=[
                            Stitch(2.0, 5.0, StitchCommand.STITCH),
                            Stitch(8.0, 5.0, StitchCommand.STITCH),
                        ],
                        trim_before=True,
                    ),
                ],
            )
        ]
        ghost = stitch_rendering.render_design_ghost_silhouette(
            overlap_blocks,
            world_bounds_mm=(0.0, 0.0, 10.0, 10.0),
            target_size_px=240,
            stroke_color=QColor("#8c8c8c"),
        )
        self.assertEqual(ghost.width(), 240)
        self.assertEqual(ghost.height(), 240)

        # Centerline y=5.0 mm maps to pixel row 120; non-overlap (0..2) &
        # overlap (2..8) share alpha=255.
        non_overlap_alphas = {ghost.pixelColor(x, 120).alpha() for x in range(12, 36)}
        overlap_alphas = {ghost.pixelColor(x, 120).alpha() for x in range(72, 168)}
        self.assertEqual(non_overlap_alphas, {255})
        self.assertEqual(overlap_alphas, {255})

        # Background pixels remain fully transparent, and no colored start/trim markers appear.
        self.assertEqual(ghost.pixelColor(120, 20).alpha(), 0)
        for y in range(ghost.height()):
            for x in range(ghost.width()):
                c = ghost.pixelColor(x, y)
                if c.alpha() > 0:
                    self.assertEqual(c.red(), c.green())
                    self.assertEqual(c.green(), c.blue())

        # Degenerate zero-width vertical line (5, 0) -> (5, 10)
        vert_blocks = [
            ColorBlock(
                color_hex="#112233",
                thread=matcher.match("#112233", preserve_color=True),
                runs=[
                    StitchRun(
                        stitches=[
                            Stitch(5.0, 0.0, StitchCommand.STITCH),
                            Stitch(5.0, 10.0, StitchCommand.STITCH),
                        ]
                    )
                ],
            )
        ]
        vert_ghost = stitch_rendering.render_design_ghost_silhouette(
            vert_blocks,
            world_bounds_mm=(5.0, 0.0, 5.0, 10.0),
            target_size_px=120,
        )
        vert_non_empty = _count_non_transparent_pixels(vert_ghost)
        self.assertGreater(vert_non_empty, 0)

        # Degenerate zero-area single-point (5, 5, 5, 5)
        pt_blocks = [
            ColorBlock(
                color_hex="#112233",
                thread=matcher.match("#112233", preserve_color=True),
                runs=[StitchRun(stitches=[Stitch(5.0, 5.0, StitchCommand.STITCH)])],
            )
        ]
        pt_ghost = stitch_rendering.render_design_ghost_silhouette(
            pt_blocks,
            world_bounds_mm=(5.0, 5.0, 5.0, 5.0),
            target_size_px=120,
        )
        pt_non_empty = _count_non_transparent_pixels(pt_ghost)
        self.assertGreater(pt_non_empty, 0)
        self.assertEqual(pt_ghost.pixelColor(0, 0).alpha(), 0)

    def test_sr05_trimless_vs_trimmed_jump_rendering_and_simulator(self) -> None:
        """SR-05: Band-2 jumps render amber; Band-3/color jumps render gray."""
        matcher = ThreadMatcher()
        band2_block = ColorBlock(
            color_hex="#ff0000",
            thread=matcher.match("#ff0000", preserve_color=True),
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(2.0, 4.0, StitchCommand.STITCH),
                        Stitch(4.0, 4.0, StitchCommand.STITCH),
                    ]
                ),
                StitchRun(
                    stitches=[
                        Stitch(8.0, 4.0, StitchCommand.JUMP),
                        Stitch(8.0, 4.0, StitchCommand.STITCH),
                        Stitch(10.0, 4.0, StitchCommand.STITCH),
                    ],
                    trim_before=False,
                ),
            ],
        )
        band3_block = ColorBlock(
            color_hex="#ff0000",
            thread=matcher.match("#ff0000", preserve_color=True),
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(2.0, 8.0, StitchCommand.STITCH),
                        Stitch(4.0, 8.0, StitchCommand.STITCH),
                    ]
                ),
                StitchRun(
                    stitches=[
                        Stitch(8.0, 8.0, StitchCommand.STITCH),
                        Stitch(10.0, 8.0, StitchCommand.STITCH),
                    ],
                    trim_before=True,
                ),
            ],
        )
        primary2, _dim2, _c2, _l2 = stitch_rendering.extract_block_buckets(band2_block)
        self.assertEqual(primary2.intra_jumps, [((4.0, 4.0), (8.0, 4.0))])
        self.assertEqual(primary2.intra_trim_jumps, [])

        primary3, _dim3, _c3, _l3 = stitch_rendering.extract_block_buckets(band3_block)
        self.assertEqual(primary3.intra_jumps, [])
        self.assertEqual(primary3.intra_trim_jumps, [((4.0, 8.0), (8.0, 8.0))])

        # End-to-end Canvas check (Tier-2 full render + Simulator partial stitch_limit)
        img = QImage(10, 10, QImage.Format.Format_ARGB32)
        img.fill(0)
        state = State()
        state.hoop_size = (4.0, 4.0)
        layer = Layer(img)
        layer.properties = LayerProperties(position=(0.0, 0.0), pixel_size=(2.0, 2.0))
        layer.embroidery_params = EmbroideryParameters(
            fill_method="cross_stitch",
            min_jump_stitch_length_mm=8.0,
        )
        # p1: Rect(0,0) -> Rect(3,0) has ~4.24mm Band-2 gap (<= 8.0mm)
        # p2: Rect(3,3) is a different color (#0000ff), so cross-block trimmed jump from p1
        layer.partitions = {
            "p1": Partition(name="p1", color="#ff0000", route=[Rect(0, 0), Rect(3, 0)]),
            "p2": Partition(name="p2", color="#0000ff", route=[Rect(3, 3)]),
        }
        state.add_layer(layer)

        bg = QColor("#ffffff")
        state.properties.canvas_background_color = bg
        cache = StitchPlanCache(state)
        plan = cache.ensure_up_to_date(state)
        stats = plan.compute_stats()
        self.assertEqual(stats.total_jumps, 1)
        self.assertEqual(stats.total_trims, 0)

        with patch.object(
            canvas_mod, "get_global_preferences", autospec=True, return_value=_FakePreferences()
        ):
            canvas = Canvas(state, stitch_cache=cache)
            scale = 10.0

            def render_canvas(mode: ViewMode, show_jumps: bool, stitch_limit: int | None) -> QImage:
                canvas.view_mode = mode
                canvas.show_jump_stitches = show_jumps
                canvas.stitch_limit = stitch_limit
                out = QImage(160, 160, QImage.Format.Format_ARGB32)
                out.fill(bg)
                p = QPainter(out)
                p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                p.scale(scale, scale)
                canvas._paint_stitch_view_layers(
                    painter=p,
                    view_mode=mode,
                    bg_color=bg,
                    scale=scale,
                    selected_layer=None,
                    sel_offset=None,
                    sel_pixel_size=None,
                    sel_rotation=None,
                    show_selected_partition=False,
                    show_handles=False,
                    stitch_limit=canvas.stitch_limit,
                    show_reticle=False,
                    allow_async=False,
                )
                p.end()
                return out

            def has_amber_pixel(im: QImage, roi: tuple[int, int, int, int]) -> bool:
                x0, y0, x1, y1 = roi
                for yy in range(y0, y1):
                    for xx in range(x0, x1):
                        c = im.pixelColor(xx, yy)
                        if c != bg and c.red() > c.blue() + 40 and c.green() > 50:
                            return True
                return False

            def has_gray_pixel(im: QImage, roi: tuple[int, int, int, int]) -> bool:
                x0, y0, x1, y1 = roi
                for yy in range(y0, y1):
                    for xx in range(x0, x1):
                        c = im.pixelColor(xx, yy)
                        if (
                            c != bg
                            and abs(c.red() - c.green()) <= 3
                            and abs(c.green() - c.blue()) <= 3
                        ):
                            return True
                return False

            # Band-2 jump lies between Rect(0,0) [0..2, 0..2] and Rect(3,0)
            # [6..8, 0..2] -> x in [25..55], y in [0..20].
            band2_roi = (25, 0, 55, 22)
            # Cross-block color jump lies between Rect(3,0) [6..8, 0..2] and
            # Rect(3,3) [6..8, 6..8] -> x in [58..82], y in [25..55].
            cross_roi = (58, 25, 82, 55)

            b0_count = plan.blocks[0].needle_stitch_count
            run0_count = sum(
                1 for s in plan.blocks[0].runs[0].stitches if s.command == StitchCommand.STITCH
            )
            for mode in (ViewMode.REALISTIC_STITCH, ViewMode.TECHNICAL_STITCH):
                with self.subTest(mode=mode):
                    # Full Tier-2 render with jumps ON
                    im_full = render_canvas(mode, show_jumps=True, stitch_limit=None)
                    self.assertTrue(has_amber_pixel(im_full, band2_roi))
                    self.assertTrue(has_gray_pixel(im_full, cross_roi))

                    # Simulator partial render just after Band-2 starts, before color 2 starts
                    im_mid = render_canvas(mode, show_jumps=True, stitch_limit=run0_count + 1)
                    self.assertTrue(has_amber_pixel(im_mid, band2_roi))
                    self.assertEqual(_count_non_bg_pixels(im_mid, bg, cross_roi), 0)

                    # Simulator partial render once color 2 has started
                    im_sim_cross = render_canvas(mode, show_jumps=True, stitch_limit=b0_count + 1)
                    self.assertTrue(has_amber_pixel(im_sim_cross, band2_roi))
                    self.assertTrue(has_gray_pixel(im_sim_cross, cross_roi))

                    # Both hidden when show_jump_stitches=False
                    im_hidden = render_canvas(mode, show_jumps=False, stitch_limit=b0_count + 1)
                    self.assertEqual(_count_non_bg_pixels(im_hidden, bg, band2_roi), 0)
                    self.assertEqual(_count_non_bg_pixels(im_hidden, bg, cross_roi), 0)


if __name__ == "__main__":
    unittest.main()
