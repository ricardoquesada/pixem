# Pixem
# Copyright 2025 - Ricardo Quesada

import math
import os
import re
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import create_autospec, patch

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QKeySequence,
    QPainter,
    QPdfWriter,
    QPixmap,
)
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtWidgets import QApplication, QDialog, QMenu

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import canvas
import main_window
import partition_dialog
import preference_dialog
import preferences
import report_dialog
import report_renderer
import res.rc_resources  # noqa: F401
import state
from document import Document
from embroidery import (
    ColorBlock,
    EmbroideryExportError,
    ReportOptions,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchRun,
    ThreadSpec,
    build_report_data,
    compute_template_bounds_mm,
    compute_template_tiles,
    resolve_hoop_rect_mm,
)
from embroidery.threads import ThreadMatcher
from layer import ImageLayer, LayerProperties
from main_window import MainWindow
from partition import Partition
from report_dialog import EmbroideryReportDialog
from report_renderer import (
    FOOTER_RESERVE_MM,
    HEADER_RESERVE_MM,
    TEMPLATE_MARGIN_MM,
    EmbroideryReportRenderer,
    build_page_layout,
    export_report_pdf,
)
from shape import Rect

_APP = QApplication.instance() or QApplication([])


def _make_square_plan(
    *,
    x0: float = 20.0,
    y0: float = 20.0,
    size_mm: float = 50.0,
    hoop_size_mm: tuple[float, float] = (120.0, 120.0),
    color_hex: str = "#d02020",
) -> StitchPlan:
    matcher = ThreadMatcher()
    x1 = x0 + size_mm
    y1 = y0 + size_mm
    block = ColorBlock(
        color_hex=color_hex,
        thread=matcher.match(color_hex, preserve_color=True),
        runs=[
            StitchRun(
                stitches=[
                    Stitch(x0, y0, StitchCommand.STITCH),
                    Stitch(x1, y0, StitchCommand.STITCH),
                    Stitch(x1, y1, StitchCommand.STITCH),
                    Stitch(x0, y1, StitchCommand.STITCH),
                    Stitch(x0, y0, StitchCommand.STITCH),
                ]
            )
        ],
    )
    return StitchPlan(hoop_size_mm=hoop_size_mm, blocks=[block])


def _make_multi_block_plan(
    count: int = 20,
    *,
    hoop_size_mm: tuple[float, float] = (120.0, 120.0),
    span_x: float = 80.0,
    span_y: float = 80.0,
) -> StitchPlan:
    matcher = ThreadMatcher()
    palette = (
        "#d02020",
        "#2060d0",
        "#20a040",
        "#e09010",
        "#8030b0",
        "#109090",
        "#c04080",
        "#304050",
    )
    blocks: list[ColorBlock] = []
    for idx in range(count):
        color_hex = palette[idx % len(palette)]
        y = 10.0 + (idx / max(1, count - 1)) * (span_y - 20.0)
        blocks.append(
            ColorBlock(
                color_hex=color_hex,
                thread=matcher.match(color_hex, preserve_color=True),
                runs=[
                    StitchRun(
                        stitches=[
                            Stitch(10.0, y, StitchCommand.STITCH),
                            Stitch(10.0 + span_x - 20.0, y, StitchCommand.STITCH),
                        ]
                    )
                ],
            )
        )
    return StitchPlan(hoop_size_mm=hoop_size_mm, blocks=blocks)


def _render_page_to_qimage(
    renderer: EmbroideryReportRenderer,
    page_index: int,
    paint_size_mm: tuple[float, float],
    dpi: float = 300.0,
) -> QImage:
    px_per_mm = dpi / 25.4
    w_px = round(paint_size_mm[0] * px_per_mm)
    h_px = round(paint_size_mm[1] * px_per_mm)
    img = QImage(w_px, h_px, QImage.Format.Format_ARGB32)
    dpm = round(dpi / 0.0254)
    img.setDotsPerMeterX(dpm)
    img.setDotsPerMeterY(dpm)
    img.fill(Qt.GlobalColor.white)

    painter = QPainter(img)
    renderer.paint_page(painter, page_index, paint_size_mm, dpi, dpi)
    painter.end()
    return img


class TestEmbroideryReportRenderer(unittest.TestCase):
    """Offscreen Qt renderer and atomic PDF export tests (RR-01..RR-06)."""

    def test_rr01_one_to_one_physical_scale_at_300_dpi(self) -> None:
        """RR-01: 50x50 mm stitches & 50 mm / 2 in rulers match 1:1 physical spans at 300 DPI."""
        plan = _make_square_plan(x0=20.0, y0=20.0, size_mm=50.0, hoop_size_mm=(120.0, 120.0))
        layout = build_page_layout("letter", "portrait")
        paint_rect = layout.paintRect(layout.Unit.Millimeter)
        paint_size_mm = (paint_rect.width(), paint_rect.height())
        dpi = 300.0
        px_per_mm = dpi / 25.4
        expected_50mm_px = 50.0 * px_per_mm
        expected_2in_px = 50.8 * px_per_mm

        for style in ("technical", "realistic"):
            with self.subTest(render_style=style):
                opts = ReportOptions(
                    project_title="Scale Test",
                    include_overview=False,
                    include_color_sequence=False,
                    include_scale_template=True,
                    include_hoop_in_template=False,
                    render_style=style,
                )
                data = build_report_data(plan, opts, generated_date_iso="2026-12-06")
                renderer = EmbroideryReportRenderer(data, opts)
                img = _render_page_to_qimage(renderer, 0, paint_size_mm, dpi=dpi)

                usable_y0 = round(HEADER_RESERVE_MM * px_per_mm)
                usable_y1 = round((paint_size_mm[1] - FOOTER_RESERVE_MM) * px_per_mm)

                # Measure red thread stitch centerline span & outer bounds inside usable viewport.
                min_x, min_y = img.width(), img.height()
                max_x, max_y = -1, -1
                for y in range(usable_y0, usable_y1):
                    for x in range(img.width()):
                        c = img.pixelColor(x, y)
                        if c.red() - c.blue() > 35:
                            min_x = min(min_x, x)
                            max_x = max(max_x, x)
                            min_y = min(min_y, y)
                            max_y = max(max_y, y)

                self.assertGreater(max_x, min_x)
                self.assertGreater(max_y, min_y)

                # Measure centerline span across opposite edges (eliminating half-stroke overhang).
                mid_y = round(0.5 * (min_y + max_y))
                left_edge_xs = [
                    x
                    for x in range(min_x, min_x + 15)
                    if img.pixelColor(x, mid_y).red() - img.pixelColor(x, mid_y).blue() > 35
                ]
                right_edge_xs = [
                    x
                    for x in range(max_x - 14, max_x + 1)
                    if img.pixelColor(x, mid_y).red() - img.pixelColor(x, mid_y).blue() > 35
                ]
                mid_x = round(0.5 * (min_x + max_x))
                top_edge_ys = [
                    y
                    for y in range(min_y, min_y + 15)
                    if img.pixelColor(mid_x, y).red() - img.pixelColor(mid_x, y).blue() > 35
                ]
                bottom_edge_ys = [
                    y
                    for y in range(max_y - 14, max_y + 1)
                    if img.pixelColor(mid_x, y).red() - img.pixelColor(mid_x, y).blue() > 35
                ]
                self.assertTrue(left_edge_xs and right_edge_xs and top_edge_ys and bottom_edge_ys)
                center_span_x = (sum(right_edge_xs) / len(right_edge_xs)) - (
                    sum(left_edge_xs) / len(left_edge_xs)
                )
                center_span_y = (sum(bottom_edge_ys) / len(bottom_edge_ys)) - (
                    sum(top_edge_ys) / len(top_edge_ys)
                )
                self.assertAlmostEqual(center_span_x, expected_50mm_px, delta=1.5)
                self.assertAlmostEqual(center_span_y, expected_50mm_px, delta=1.5)

                # Measure stacked 0..50 mm and 0..2 in calibration rulers in footer.
                footer_top_mm = paint_size_mm[1] - FOOTER_RESERVE_MM
                ruler_max_x = round(53.8 * px_per_mm)
                mm_y0 = round((footer_top_mm + 2.5) * px_per_mm)
                mm_y1 = round((footer_top_mm + 7.2) * px_per_mm)
                in_y0 = round((footer_top_mm + 9.0) * px_per_mm)
                in_y1 = round((footer_top_mm + 13.6) * px_per_mm)

                def _measure_dark_span_x(
                    image: QImage, max_x: int, y_start: int, y_end: int
                ) -> int:
                    rx0, rx1 = max_x, -1
                    for ry in range(y_start, y_end):
                        for rx in range(max_x):
                            c = image.pixelColor(rx, ry)
                            if c.red() < 120 and c.green() < 120 and c.blue() < 120:
                                rx0 = min(rx0, rx)
                                rx1 = max(rx1, rx)
                    self.assertGreater(rx1, rx0)
                    return (rx1 - rx0) + 1

                self.assertAlmostEqual(
                    _measure_dark_span_x(img, ruler_max_x, mm_y0, mm_y1),
                    expected_50mm_px,
                    delta=3.0,
                )
                self.assertAlmostEqual(
                    _measure_dark_span_x(img, ruler_max_x, in_y0, in_y1),
                    expected_2in_px,
                    delta=3.0,
                )

    def test_rr02_1200_dpi_qprinter_scaling_and_identity_typography(self) -> None:
        """RR-02: 1200 DPI PdfFormat QPrinter renders PDF cleanly with identity-transform text."""
        plan = _make_multi_block_plan(count=4)
        opts = ReportOptions(
            project_title="1200 DPI Test",
            render_style="technical",
            show_jump_stitches=True,
        )
        data = build_report_data(plan, opts, generated_date_iso="2026-12-06")
        renderer = EmbroideryReportRenderer(data, opts)

        observed_transforms: list[bool] = []
        observed_pt_sizes: list[float] = []
        orig_draw_text_box = report_renderer._draw_text_box

        def _spy_draw_text_box(painter, rect_px, text, **kwargs):
            observed_transforms.append(painter.transform().isIdentity())
            observed_pt_sizes.append(float(kwargs["point_size"]))
            return orig_draw_text_box(painter, rect_px, text, **kwargs)

        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_path = Path(tmp_dir) / "printer_1200dpi.pdf"
            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
            printer.setOutputFileName(str(pdf_path))
            printer.setPageLayout(build_page_layout("letter", "portrait"))
            self.assertEqual(printer.logicalDpiX(), 1200)
            self.assertEqual(printer.logicalDpiY(), 1200)

            with patch.object(
                report_renderer, "_draw_text_box", autospec=True, side_effect=_spy_draw_text_box
            ):
                renderer.render(printer)

            raw = pdf_path.read_bytes()
            self.assertTrue(raw.startswith(b"%PDF-"))
            self.assertGreater(len(raw), 1024)

        self.assertGreater(len(observed_transforms), 10)
        self.assertTrue(
            all(observed_transforms), "All typography must render under identity transform."
        )
        self.assertTrue(all(pt > 0.0 for pt in observed_pt_sizes))

        # Verify min_stroke_mm prevents hairline collapse at 1200 DPI on a cropped stitch strip.
        scale_1200 = 1200.0 / 25.4
        strip = QImage(2000, 900, QImage.Format.Format_ARGB32)
        strip.fill(Qt.GlobalColor.white)
        p = QPainter(strip)
        p.scale(scale_1200, scale_1200)
        report_renderer.draw_color_blocks(
            p,
            [plan.blocks[0]],
            report_renderer.ViewMode.TECHNICAL_STITCH,
            QColor("#ffffff"),
            scale_1200,
            min_stroke_mm=0.18,
            draw_penetration_dots=False,
        )
        p.end()
        mid_x = round(30.0 * scale_1200)
        mid_y = round(10.0 * scale_1200)
        thickness = sum(
            1
            for y in range(mid_y - 20, mid_y + 21)
            if strip.pixelColor(mid_x, y) != QColor("#ffffff")
        )
        self.assertGreaterEqual(thickness, 6)

        # Verify high-DPI text elision measures font metrics against the active paint device
        # at both 1200 DPI (QPrinter PdfFormat) and 300 DPI (QPdfWriter via export_report_pdf).
        long_title = (
            "Very Long Embroidery Project Title That Exceeds Header Width At High DPI " * 3
        ).strip()
        long_thread_name = (
            "Ultra Long Custom Thread Color Name That Must Elide Cleanly Inside Sequence Card " * 2
        ).strip()
        long_block = ColorBlock(
            color_hex="#d02020",
            thread=ThreadSpec(
                hex_color="#d02020",
                rgb=(208, 32, 32),
                name=long_thread_name,
                catalog_number="999",
                brand="TestBrand",
                chart="CUSTOM",
            ),
            runs=plan.blocks[0].runs,
        )
        long_plan = StitchPlan(hoop_size_mm=plan.hoop_size_mm, blocks=[long_block])
        long_opts = ReportOptions(
            project_title=long_title,
            include_overview=True,
            include_color_sequence=True,
            include_scale_template=False,
        )
        long_data = build_report_data(long_plan, long_opts, generated_date_iso="2026-12-06")
        long_renderer = EmbroideryReportRenderer(long_data, long_opts)

        orig_elide = report_renderer._elide_text
        observed_elisions: list[tuple[str, str, QFont, float, object, int]] = []

        def _spy_elide(text: str, font: QFont, max_width_px: float, device=None) -> str:
            rendered_text = orig_elide(text, font, max_width_px, device=device)
            dpi_x = device.logicalDpiX() if device is not None else 0
            observed_elisions.append((text, rendered_text, font, max_width_px, device, dpi_x))
            return rendered_text

        with (
            tempfile.TemporaryDirectory() as tmp_elide_dir,
            patch.object(report_renderer, "_elide_text", autospec=True, side_effect=_spy_elide),
        ):
            printer_1200 = QPrinter(QPrinter.PrinterMode.HighResolution)
            printer_1200.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
            printer_1200.setOutputFileName(str(Path(tmp_elide_dir) / "elide_1200.pdf"))
            printer_1200.setPageLayout(build_page_layout("letter", "portrait"))
            long_renderer.render(printer_1200)

            pdf_300_path = Path(tmp_elide_dir) / "elide_300.pdf"
            export_report_pdf(str(pdf_300_path), long_data, long_opts)
            self.assertTrue(pdf_300_path.read_bytes().startswith(b"%PDF-"))

        for expected_dpi in (1200, 300):
            with self.subTest(dpi=expected_dpi):
                dpi_records = [rec for rec in observed_elisions if rec[5] == expected_dpi]
                self.assertGreater(len(dpi_records), 0)

                title_records = [rec for rec in dpi_records if long_title in rec[0]]
                thread_records = [rec for rec in dpi_records if rec[0] == long_thread_name]
                self.assertGreater(len(title_records), 0)
                self.assertGreater(len(thread_records), 0)

                for raw_text, rendered_text, font, max_width_px, device, _ in (
                    title_records + thread_records
                ):
                    self.assertIsNotNone(device)
                    self.assertTrue(rendered_text.endswith("…"))
                    self.assertLess(len(rendered_text), len(raw_text))
                    self.assertLessEqual(
                        QFontMetricsF(font, device).horizontalAdvance(rendered_text),
                        max_width_px + 1.0,
                    )

    def test_rr03_printable_area_origin_no_double_margins(self) -> None:
        """RR-03: Printable-area (0, 0) anchoring avoids double-applying 10 mm page margins."""
        plan = _make_square_plan(x0=20.0, y0=20.0, size_mm=50.0, hoop_size_mm=(120.0, 120.0))
        opts = ReportOptions(
            project_title="Origin Invariant",
            include_overview=False,
            include_color_sequence=False,
            include_scale_template=True,
            include_hoop_in_template=False,
            render_style="technical",
        )
        data = build_report_data(plan, opts, generated_date_iso="2026-12-06")
        renderer = EmbroideryReportRenderer(data, opts)

        layout = build_page_layout("letter", "portrait")
        paint_rect = layout.paintRect(layout.Unit.Millimeter)
        self.assertEqual(paint_rect.topLeft(), QPointF(10.0, 10.0))
        paint_size_mm = (paint_rect.width(), paint_rect.height())
        self.assertAlmostEqual(paint_size_mm[0], 195.9, places=1)
        self.assertAlmostEqual(paint_size_mm[1], 259.4, places=1)

        dpi = 300.0
        px_per_mm = dpi / 25.4
        img = _render_page_to_qimage(renderer, 0, paint_size_mm, dpi=dpi)

        # Header content must start well inside y in [0, 15 mm] (not shifted down by +10 mm).
        header_end_y = round(HEADER_RESERVE_MM * px_per_mm)
        first_header_y = None
        for y in range(header_end_y):
            for x in range(0, img.width(), 4):
                if img.pixelColor(x, y) != QColor("#ffffff"):
                    first_header_y = y
                    break
            if first_header_y is not None:
                break
        self.assertIsNotNone(first_header_y)
        self.assertLess(first_header_y, round(10.0 * px_per_mm))

        # Footer calibration ruler must land inside [paint_h - 16 mm, paint_h].
        footer_start_y = round((paint_size_mm[1] - FOOTER_RESERVE_MM) * px_per_mm)
        footer_pixels = 0
        for y in range(footer_start_y, img.height()):
            for x in range(0, round(60.0 * px_per_mm), 4):
                if img.pixelColor(x, y) != QColor("#ffffff"):
                    footer_pixels += 1
        self.assertGreater(footer_pixels, 0)

        # Design center must align horizontally with paint_w_mm / 2 (not shifted by +10 mm).
        usable_y0 = round(HEADER_RESERVE_MM * px_per_mm)
        usable_y1 = footer_start_y
        min_x, max_x = img.width(), -1
        for y in range(usable_y0, usable_y1):
            for x in range(img.width()):
                c = img.pixelColor(x, y)
                if c.red() - c.blue() > 35:
                    min_x = min(min_x, x)
                    max_x = max(max_x, x)
        measured_center_x = 0.5 * (min_x + max_x)
        expected_center_x = 0.5 * paint_size_mm[0] * px_per_mm
        self.assertAlmostEqual(measured_center_x, expected_center_x, delta=3.0)

    def test_rr04_sections_pagination_rotation_ghost_and_null_logo(self) -> None:
        """RR-04: Section toggles, portrait/landscape pagination, rotation, ghost, and null logo."""
        # (a) 20-block pagination in Portrait vs Landscape
        plan20 = _make_multi_block_plan(count=20)
        portrait_opts = ReportOptions(project_title="20 Blocks Portrait")
        portrait_data = build_report_data(plan20, portrait_opts, generated_date_iso="2026-12-06")
        portrait_renderer = EmbroideryReportRenderer(portrait_data, portrait_opts)
        p_rect = build_page_layout("letter", "portrait").paintRect(
            build_page_layout("letter", "portrait").Unit.Millimeter
        )
        p_size = (p_rect.width(), p_rect.height())
        portrait_pages = portrait_renderer.build_pages(p_size)
        # 1 overview + 3 color sequence (8 + 9 + 3) + 1 template = 5 pages
        self.assertEqual(len(portrait_pages), 5)

        landscape_opts = ReportOptions(project_title="20 Blocks Landscape", orientation="landscape")
        landscape_data = build_report_data(plan20, landscape_opts, generated_date_iso="2026-12-06")
        landscape_renderer = EmbroideryReportRenderer(landscape_data, landscape_opts)
        l_rect = build_page_layout("letter", "landscape").paintRect(
            build_page_layout("letter", "landscape").Unit.Millimeter
        )
        l_size = (l_rect.width(), l_rect.height())
        landscape_pages = landscape_renderer.build_pages(l_size)
        # 1 overview + 4 color sequence (6 + 6 + 6 + 2) + 1 template = 6 pages
        self.assertEqual(len(landscape_pages), 6)

        # Render a continuation color page offscreen and ensure footer area stays free of row cards.
        cont_img = _render_page_to_qimage(landscape_renderer, 2, l_size, dpi=150.0)
        self.assertFalse(cont_img.isNull())

        # (b) Section toggle matrix (including 0 enabled sections)
        for ov, cs, st, expected in (
            (True, False, False, 1),
            (False, True, False, 3),
            (False, False, True, 1),
            (False, False, False, 0),
        ):
            sub_opts = ReportOptions(
                include_overview=ov,
                include_color_sequence=cs,
                include_scale_template=st,
            )
            sub_renderer = EmbroideryReportRenderer(portrait_data, sub_opts)
            self.assertEqual(len(sub_renderer.build_pages(p_size)), expected)

        with tempfile.TemporaryDirectory() as tmp_dir:
            zero_pdf = Path(tmp_dir) / "zero_sections.pdf"
            zero_opts = ReportOptions(
                include_overview=False,
                include_color_sequence=False,
                include_scale_template=False,
            )
            export_report_pdf(zero_pdf, portrait_data, zero_opts)
            self.assertTrue(zero_pdf.read_bytes().startswith(b"%PDF-"))

        # (c) Rotated & unrotated multi-tile template indicators, header overlap,
        # and 5 mm margin callouts.
        # Design 400 x 360 so rotated (2x2=4) strictly beats unrotated (3x2=6).
        matcher = ThreadMatcher()
        rot_plan = StitchPlan(
            hoop_size_mm=(400.0, 360.0),
            blocks=[
                ColorBlock(
                    color_hex="#1060c0",
                    thread=matcher.match("#1060c0", preserve_color=True),
                    runs=[
                        StitchRun(
                            stitches=[
                                Stitch(0.0, 0.0, StitchCommand.STITCH),
                                Stitch(400.0, 0.0, StitchCommand.STITCH),
                                Stitch(400.0, 360.0, StitchCommand.STITCH),
                                Stitch(0.0, 360.0, StitchCommand.STITCH),
                            ]
                        )
                    ],
                )
            ],
        )
        rot_opts = ReportOptions(
            include_overview=False,
            include_color_sequence=False,
            include_scale_template=True,
            include_hoop_in_template=True,
            auto_rotate_template=True,
            origin_mode="hoop_center",
        )
        rot_data = build_report_data(rot_plan, rot_opts, generated_date_iso="2026-12-06")
        rot_renderer = EmbroideryReportRenderer(rot_data, rot_opts)
        rot_pages = rot_renderer.build_pages(p_size)
        self.assertEqual(len(rot_pages), 4)

        dpi_c = 150.0
        px_per_mm_c = dpi_c / 25.4
        target_rect_c = QRectF(
            0.0,
            HEADER_RESERVE_MM * px_per_mm_c,
            p_size[0] * px_per_mm_c,
            (p_size[1] - HEADER_RESERVE_MM - FOOTER_RESERVE_MM) * px_per_mm_c,
        )

        def _pill_page_bbox(rect_px: QRectF, rotation_deg: float) -> QRectF:
            if abs(rotation_deg) == 90.0:
                c = rect_px.center()
                return QRectF(
                    c.x() - 0.5 * rect_px.height(),
                    c.y() - 0.5 * rect_px.width(),
                    rect_px.height(),
                    rect_px.width(),
                )
            return rect_px

        def _render_and_capture(renderer_obj: EmbroideryReportRenderer, page_count: int):
            box_calls: list[tuple[QRectF, str, float, float]] = []
            qt_draw_texts: list[str] = []
            orig_text_box = report_renderer._draw_text_box
            orig_qpainter_draw_text = QPainter.drawText

            def _capture_text(painter, rect_px, text, **kwargs):
                box_calls.append(
                    (
                        QRectF(rect_px),
                        text,
                        float(kwargs["point_size"]),
                        float(kwargs.get("rotation_deg", 0.0)),
                    )
                )
                return orig_text_box(painter, rect_px, text, **kwargs)

            def _capture_qpainter_text(self_painter, *args, **kwargs):
                if args and isinstance(args[-1], str):
                    qt_draw_texts.append(args[-1])
                return orig_qpainter_draw_text(self_painter, *args, **kwargs)

            sample_img = None
            with (
                patch.object(
                    report_renderer, "_draw_text_box", autospec=True, side_effect=_capture_text
                ),
                patch.object(QPainter, "drawText", new=_capture_qpainter_text),
            ):
                for idx in range(page_count):
                    sample_img = _render_page_to_qimage(renderer_obj, idx, p_size, dpi=dpi_c)
            return box_calls, qt_draw_texts, sample_img

        rot_boxes, rot_qt_texts, rot_img = _render_and_capture(rot_renderer, len(rot_pages))
        joined_texts = "\n".join(text for _, text, _, _ in rot_boxes)
        joined_qt_texts = "\n".join(rot_qt_texts)

        self.assertIn("Tile R1C1", joined_texts)
        self.assertIn("Tile R2C2", joined_texts)
        self.assertIn("Rotated 90° CW", joined_texts)
        self.assertIn("Overlap 10 mm", joined_texts)
        self.assertIn("Overlap 10 mm", joined_qt_texts)
        self.assertNotIn("Overlap:", joined_texts)
        self.assertNotIn("to fit", joined_texts)

        # Header tile/overlap chrome stays strictly inside HEADER_RESERVE_MM (never over viewport)
        tile_header_boxes = [box for box in rot_boxes if box[1].startswith("Tile R")]
        self.assertEqual(len(tile_header_boxes), 4)
        for rect_px, _, _, _ in tile_header_boxes:
            self.assertLessEqual(rect_px.bottom(), HEADER_RESERVE_MM * px_per_mm_c)

        # Dimension callouts ("400.0 mm" & "360.0 mm") are actually rendered & unclipped
        self.assertIn("400.0 mm", joined_qt_texts)
        self.assertIn("360.0 mm", joined_qt_texts)
        width_calls = [box for box in rot_boxes if box[1] == "400.0 mm"]
        height_calls = [box for box in rot_boxes if box[1] == "360.0 mm"]
        self.assertEqual(len(width_calls), 1)
        self.assertEqual(len(height_calls), 1)
        self.assertEqual(width_calls[0][3], -90.0)
        self.assertEqual(height_calls[0][3], 0.0)

        for rect_px, dim_text, pt_size, rot_deg in (width_calls[0], height_calls[0]):
            self.assertTrue(target_rect_c.contains(_pill_page_bbox(rect_px, rot_deg)))
            pill_font = QFont()
            pill_font.setPointSizeF(pt_size)
            pill_font.setBold(True)
            adv_px = QFontMetricsF(pill_font, rot_img).horizontalAdvance(dim_text)
            self.assertGreater(rect_px.width(), adv_px)

        # Verify unrotated multi-tile edge-aligned template (300 x 300 mm, include_hoop=False)
        unrot_plan = StitchPlan(
            hoop_size_mm=(300.0, 300.0),
            blocks=[
                ColorBlock(
                    color_hex="#1060c0",
                    thread=matcher.match("#1060c0", preserve_color=True),
                    runs=[
                        StitchRun(
                            stitches=[
                                Stitch(0.0, 0.0, StitchCommand.STITCH),
                                Stitch(300.0, 0.0, StitchCommand.STITCH),
                                Stitch(300.0, 300.0, StitchCommand.STITCH),
                                Stitch(0.0, 300.0, StitchCommand.STITCH),
                            ]
                        )
                    ],
                )
            ],
        )
        unrot_opts = ReportOptions(
            include_overview=False,
            include_color_sequence=False,
            include_scale_template=True,
            include_hoop_in_template=False,
            auto_rotate_template=False,
            origin_mode="design_center",
        )
        unrot_data = build_report_data(unrot_plan, unrot_opts, generated_date_iso="2026-12-06")
        unrot_renderer = EmbroideryReportRenderer(unrot_data, unrot_opts)
        unrot_pages = unrot_renderer.build_pages(p_size)
        self.assertEqual(len(unrot_pages), 4)

        unrot_boxes, unrot_qt_texts, _ = _render_and_capture(unrot_renderer, len(unrot_pages))
        unrot_joined = "\n".join(text for _, text, _, _ in unrot_boxes)
        self.assertIn("Overlap 10 mm", unrot_joined)
        self.assertNotIn("Rotated 90° CW", unrot_joined)
        self.assertEqual(unrot_qt_texts.count("300.0 mm"), 2)
        dim_300_calls = [box for box in unrot_boxes if box[1] == "300.0 mm"]
        self.assertEqual({call[3] for call in dim_300_calls}, {0.0, -90.0})
        for rect_px, _, _, rot_deg in dim_300_calls:
            self.assertTrue(target_rect_c.contains(_pill_page_bbox(rect_px, rot_deg)))

        # (d) Ghost silhouette toggle comparison on Color Sequence page
        ghost_plan = _make_multi_block_plan(count=2)
        opts_ghost_on = ReportOptions(
            include_overview=False,
            include_color_sequence=True,
            include_scale_template=False,
            show_ghost_silhouette=True,
        )
        opts_ghost_off = ReportOptions(
            include_overview=False,
            include_color_sequence=True,
            include_scale_template=False,
            show_ghost_silhouette=False,
        )
        g_data = build_report_data(ghost_plan, opts_ghost_on, generated_date_iso="2026-12-06")
        img_ghost_on = _render_page_to_qimage(
            EmbroideryReportRenderer(g_data, opts_ghost_on), 0, p_size, dpi=150.0
        )
        img_ghost_off = _render_page_to_qimage(
            EmbroideryReportRenderer(g_data, opts_ghost_off), 0, p_size, dpi=150.0
        )
        self.assertNotEqual(bytes(img_ghost_on.bits()), bytes(img_ghost_off.bits()))

        # Stop #1 thumbnail box is x in [18, 36] mm, y in [34.5, 52.5] mm
        # (row 0 after 16 mm subheader).
        # Stop #2 lies near bottom of design, so bottom half of Stop #1
        # thumbnail shows faint ghost only.
        px_150 = 150.0 / 25.4
        tx0 = round(19.5 * px_150)
        tx1 = round(34.5 * px_150)
        ty_bottom_half_0 = round(45.0 * px_150)
        ty_bottom_half_1 = round(52.5 * px_150)
        ghost_diff_colors: list[QColor] = []
        for y in range(ty_bottom_half_0, ty_bottom_half_1):
            for x in range(tx0, tx1):
                pixel_color = img_ghost_on.pixelColor(x, y)
                if pixel_color != img_ghost_off.pixelColor(x, y):
                    ghost_diff_colors.append(pixel_color)
        self.assertGreater(len(ghost_diff_colors), 5)
        # Faint ~14% opacity gray over #f9fafb stays very light (RGB >= 200),
        # not full-strength dark stroke.
        self.assertTrue(
            all(c.red() >= 200 and c.green() >= 200 and c.blue() >= 200 for c in ghost_diff_colors)
        )

        # (e) Null QPixmap guard + real embedded resource check
        self.assertFalse(QPixmap(":/logo512.png").isNull())
        ov_opts = ReportOptions(
            include_overview=True,
            include_color_sequence=False,
            include_scale_template=False,
        )
        ov_data = build_report_data(ghost_plan, ov_opts, generated_date_iso="2026-12-06")
        ov_renderer = EmbroideryReportRenderer(ov_data, ov_opts)
        with patch.object(report_renderer, "QPixmap", autospec=True, return_value=QPixmap()):
            null_logo_img = _render_page_to_qimage(ov_renderer, 0, p_size, dpi=150.0)
        self.assertFalse(null_logo_img.isNull())

    def test_fit_point_size_prevents_elision_for_header_labels(self) -> None:
        """Header auto-fit shrinks wide text so _elide_text keeps Overlap & Rotated labels."""
        sample = "Tile R1C1 of 2x2 · Overlap 10 mm · Rotated 90° CW"
        probe_img = QImage(800, 100, QImage.Format.Format_ARGB32)
        base_font = report_renderer._make_font(7.8, bold=True)
        base_w = QFontMetricsF(base_font, probe_img).horizontalAdvance(sample)
        # Force a tighter width (82% of base width) mimicking wider OS system fonts (e.g. Windows).
        tight_w = base_w * 0.82
        fitted_pt = report_renderer._fit_point_size(
            sample,
            7.8,
            tight_w,
            bold=True,
            min_point_size=5.0,
            device=probe_img,
        )
        self.assertLess(fitted_pt, 7.8)
        self.assertGreaterEqual(fitted_pt, 5.0)
        fitted_font = report_renderer._make_font(fitted_pt, bold=True)
        elided = report_renderer._elide_text(sample, fitted_font, tight_w, device=probe_img)
        self.assertEqual(elided, sample)
        self.assertIn("Overlap 10 mm", elided)
        self.assertIn("Rotated 90° CW", elided)

    def test_rr04_offcenter_crest_hoop_center_crosshair_unclipped(self) -> None:
        """RR-04b: Off-center crest keeps hoop_center origin and ↑ TOP unclipped."""
        p_rect = build_page_layout("letter", "portrait").paintRect(
            build_page_layout("letter", "portrait").Unit.Millimeter
        )
        p_size = (p_rect.width(), p_rect.height())
        dpi_c = 150.0
        px_per_mm_c = dpi_c / 25.4
        target_rect_c = QRectF(
            0.0,
            HEADER_RESERVE_MM * px_per_mm_c,
            p_size[0] * px_per_mm_c,
            (p_size[1] - HEADER_RESERVE_MM - FOOTER_RESERVE_MM) * px_per_mm_c,
        )

        crest_plan = _make_square_plan(
            x0=10.0,
            y0=10.0,
            size_mm=20.0,
            hoop_size_mm=(260.0, 160.0),
        )
        crest_opts = ReportOptions(
            include_overview=False,
            include_color_sequence=False,
            include_scale_template=True,
            include_hoop_in_template=False,
            origin_mode="hoop_center",
        )
        crest_data = build_report_data(crest_plan, crest_opts, generated_date_iso="2026-12-06")
        self.assertEqual(crest_data.origin_mm, (130.0, 80.0))

        crest_usable_mm = (
            p_size[0],
            max(1.0, p_size[1] - HEADER_RESERVE_MM - FOOTER_RESERVE_MM),
        )
        crest_bounds = compute_template_bounds_mm(
            crest_data,
            include_hoop=False,
            margin_mm=TEMPLATE_MARGIN_MM,
            include_origin=True,
        )
        crest_tiles = compute_template_tiles(
            crest_bounds,
            crest_usable_mm,
            overlap_mm=crest_opts.tile_overlap_mm,
            auto_rotate=crest_opts.auto_rotate_template,
        )
        self.assertEqual(len(crest_tiles), 1)
        wx0, wy0, wx1, wy1 = crest_tiles[0].world_rect_mm
        ox, oy = crest_data.origin_mm
        self.assertTrue(wx0 <= ox <= wx1 and wy0 <= oy <= wy1)

        crest_renderer = EmbroideryReportRenderer(crest_data, crest_opts)
        crest_pages = crest_renderer.build_pages(p_size)
        self.assertEqual(len(crest_pages), 1)

        box_calls: list[tuple[QRectF, str, float]] = []
        qt_draw_texts: list[str] = []
        orig_text_box = report_renderer._draw_text_box
        orig_qpainter_draw_text = QPainter.drawText

        def _capture_text(painter, rect_px, text, **kwargs):
            box_calls.append((QRectF(rect_px), text, float(kwargs.get("rotation_deg", 0.0))))
            return orig_text_box(painter, rect_px, text, **kwargs)

        def _capture_qpainter_text(self_painter, *args, **kwargs):
            if args and isinstance(args[-1], str):
                qt_draw_texts.append(args[-1])
            return orig_qpainter_draw_text(self_painter, *args, **kwargs)

        with (
            patch.object(
                report_renderer, "_draw_text_box", autospec=True, side_effect=_capture_text
            ),
            patch.object(QPainter, "drawText", new=_capture_qpainter_text),
        ):
            crest_img = _render_page_to_qimage(crest_renderer, 0, p_size, dpi=dpi_c)

        self.assertIn("↑ TOP", qt_draw_texts)
        top_calls = [box for box in box_calls if box[1] == "↑ TOP"]
        self.assertEqual(len(top_calls), 1)
        self.assertEqual(top_calls[0][2], 0.0)
        self.assertTrue(target_rect_c.contains(top_calls[0][0]))

        crest_transform = report_renderer._build_mm_viewport_transform(
            target_rect_c,
            crest_tiles[0].world_rect_mm,
            px_per_mm_c,
            px_per_mm_c,
            1.0,
            rotate_90_cw=crest_tiles[0].rotated_90,
        )
        origin_px = crest_transform.map(QPointF(ox, oy))
        origin_color = crest_img.pixelColor(round(origin_px.x()), round(origin_px.y()))
        self.assertLess(origin_color.red(), 200)

    def test_rr05_qprinter_page_range_filtering(self) -> None:
        """RR-05: QPrinter PageRange filters pages, newPage() calls, and clamps bounds."""
        plan = _make_multi_block_plan(count=15)  # 1 overview + 2 color + 1 template = 4 pages
        opts = ReportOptions(project_title="Page Range Test")
        data = build_report_data(plan, opts, generated_date_iso="2026-12-06")
        layout = build_page_layout("letter", "portrait")
        paint_rect = layout.paintRect(layout.Unit.Millimeter)
        total_expected = len(
            EmbroideryReportRenderer(data, opts).build_pages(
                (paint_rect.width(), paint_rect.height())
            )
        )
        self.assertEqual(total_expected, 4)

        def _run_range_case(
            from_p: int, to_p: int, *, force_mock_bounds: bool = False
        ) -> tuple[list[int], int, list[str]]:
            renderer = EmbroideryReportRenderer(data, opts)
            emitted_indices: list[int] = []
            footer_texts: list[str] = []
            new_page_calls = 0

            with tempfile.TemporaryDirectory() as tmp_dir:
                printer = QPrinter(QPrinter.PrinterMode.HighResolution)
                printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
                printer.setOutputFileName(str(Path(tmp_dir) / "range.pdf"))
                printer.setPageLayout(layout)
                printer.setPrintRange(QPrinter.PrintRange.PageRange)
                printer.setFromTo(from_p, to_p)

                orig_new_page = printer.newPage
                orig_paint_page = renderer.paint_page
                orig_text_box = report_renderer._draw_text_box

                def _spy_new_page() -> bool:
                    nonlocal new_page_calls
                    new_page_calls += 1
                    return orig_new_page()

                def _spy_paint_page(painter, page_index, paint_size_mm, dpi_x, dpi_y, **kwargs):
                    emitted_indices.append(page_index)
                    return orig_paint_page(
                        painter, page_index, paint_size_mm, dpi_x, dpi_y, **kwargs
                    )

                def _spy_text(painter, rect_px, text, **kwargs):
                    if text.startswith("Page "):
                        footer_texts.append(text)
                    return orig_text_box(painter, rect_px, text, **kwargs)

                with (
                    patch.object(printer, "newPage", autospec=True, side_effect=_spy_new_page),
                    patch.object(
                        renderer, "paint_page", autospec=True, side_effect=_spy_paint_page
                    ),
                    patch.object(
                        report_renderer, "_draw_text_box", autospec=True, side_effect=_spy_text
                    ),
                ):
                    if force_mock_bounds:
                        with (
                            patch.object(printer, "fromPage", autospec=True, return_value=from_p),
                            patch.object(printer, "toPage", autospec=True, return_value=to_p),
                        ):
                            renderer.render(printer)
                    else:
                        renderer.render(printer)
            return emitted_indices, new_page_calls, footer_texts

        # (a) Single page 2..2 -> index [1], 0 newPage calls, footer "Page 2 of 4"
        emitted_a, new_a, footers_a = _run_range_case(2, 2)
        self.assertEqual(emitted_a, [1])
        self.assertEqual(new_a, 0)
        self.assertEqual(footers_a, ["Page 2 of 4"])

        # (b) Multi-page 2..3 -> indices [1, 2], 1 newPage call
        emitted_b, new_b, footers_b = _run_range_case(2, 3)
        self.assertEqual(emitted_b, [1, 2])
        self.assertEqual(new_b, 1)
        self.assertEqual(footers_b, ["Page 2 of 4", "Page 3 of 4"])

        # (c) Out-of-bounds 0..99 clamps to [1, 4] -> all 4 pages, 3 newPage calls
        emitted_c, new_c, _ = _run_range_case(0, 99, force_mock_bounds=True)
        self.assertEqual(emitted_c, [0, 1, 2, 3])
        self.assertEqual(new_c, 3)

        # (d) Inverted range 3..1 -> 0 pages, 0 newPage calls, no crash
        emitted_d, new_d, footers_d = _run_range_case(3, 1, force_mock_bounds=True)
        self.assertEqual(emitted_d, [])
        self.assertEqual(new_d, 0)
        self.assertEqual(footers_d, [])

    def test_rr06_atomic_pdf_export_paper_sizes_and_failure_cleanup(self) -> None:
        """RR-06: Atomic PDF export supports Letter/A4/orientations and cleans up on errors."""
        plan = _make_square_plan()
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)

            # (a) Export Letter & A4 in Portrait & Landscape with matching /MediaBox
            expected_boxes = {
                ("letter", "portrait"): (612.0, 792.0),
                ("letter", "landscape"): (792.0, 612.0),
                ("a4", "portrait"): (595.0, 842.0),
                ("a4", "landscape"): (842.0, 595.0),
            }
            for (paper, orient), (exp_w_pt, exp_h_pt) in expected_boxes.items():
                opts = ReportOptions(
                    project_title=f"{paper}-{orient}",
                    paper_size=paper,
                    orientation=orient,
                )
                data = build_report_data(plan, opts, generated_date_iso="2026-12-06")
                out_pdf = tmp_path / f"report_{paper}_{orient}.pdf"
                written = export_report_pdf(out_pdf, data, opts)
                self.assertEqual(written, out_pdf)
                raw = out_pdf.read_bytes()
                self.assertTrue(raw.startswith(b"%PDF-"))
                self.assertGreater(len(raw), 1024)
                boxes = re.findall(rb"/MediaBox\s*\[\s*0\s+0\s+([0-9.]+)\s+([0-9.]+)\s*\]", raw)
                self.assertTrue(boxes)
                w_pt, h_pt = float(boxes[0][0]), float(boxes[0][1])
                self.assertAlmostEqual(w_pt, exp_w_pt, delta=1.0)
                self.assertAlmostEqual(h_pt, exp_h_pt, delta=1.0)

            # (b) Verify QPdfWriter.setResolution(300) & setPageLayout precede QPainter.begin
            opts_std = ReportOptions(project_title="Order Check")
            data_std = build_report_data(plan, opts_std, generated_date_iso="2026-12-06")
            call_order: list[str] = []
            orig_set_res = QPdfWriter.setResolution
            orig_set_layout = QPdfWriter.setPageLayout
            orig_begin = QPainter.begin

            def _spy_res(self_w, dpi):
                call_order.append(f"setResolution:{dpi}")
                return orig_set_res(self_w, dpi)

            def _spy_layout(self_w, layout):
                call_order.append("setPageLayout")
                return orig_set_layout(self_w, layout)

            def _spy_begin(self_p, dev):
                call_order.append("QPainter.begin")
                return orig_begin(self_p, dev)

            order_pdf = tmp_path / "order_check.pdf"
            with (
                patch.object(QPdfWriter, "setResolution", new=_spy_res),
                patch.object(QPdfWriter, "setPageLayout", new=_spy_layout),
                patch.object(QPainter, "begin", new=_spy_begin),
            ):
                export_report_pdf(order_pdf, data_std, opts_std)

            self.assertEqual(
                call_order[:3],
                ["setResolution:300", "setPageLayout", "QPainter.begin"],
            )

            # (c) Error paths & atomic preservation on QPainter.begin() -> False
            for bad_name in ("wrong.pes", "wrong.txt"):
                with self.assertRaisesRegex(EmbroideryExportError, r"Unsupported file format"):
                    export_report_pdf(tmp_path / bad_name, data_std, opts_std)

            sub_dir = tmp_path / "folder_target.pdf"
            sub_dir.mkdir()
            with self.assertRaisesRegex(
                EmbroideryExportError, r"Export path points to a directory"
            ):
                export_report_pdf(sub_dir, data_std, opts_std)

            real_pdf = tmp_path / "real.pdf"
            real_pdf.write_bytes(b"keep-me")
            symlink_pdf = tmp_path / "link.pdf"
            os.symlink(real_pdf, symlink_pdf)
            with self.assertRaisesRegex(EmbroideryExportError, r"symbolic link"):
                export_report_pdf(symlink_pdf, data_std, opts_std)

            with self.assertRaisesRegex(EmbroideryExportError, r"Parent directory does not exist"):
                export_report_pdf(tmp_path / "missing_dir" / "out.pdf", data_std, opts_std)

            protected_pdf = tmp_path / "protected.pdf"
            protected_pdf.write_bytes(b"keep-me")
            with (
                patch.object(QPainter, "begin", autospec=True, return_value=False),
                self.assertRaisesRegex(EmbroideryExportError, r"Failed to initialize painter"),
            ):
                export_report_pdf(protected_pdf, data_std, opts_std)

            self.assertEqual(protected_pdf.read_bytes(), b"keep-me")
            leftover_temps = [p.name for p in tmp_path.iterdir() if p.name.startswith(".")]
            self.assertEqual(leftover_temps, [])

    def test_rr07_hoop_alignment_matches_origin_mode(self) -> None:
        """RR-07: Overview and 1:1 Template center hoop on design in design_center mode only."""
        plan = _make_square_plan(x0=10.0, y0=10.0, size_mm=40.0, hoop_size_mm=(120.0, 160.0))
        layout = build_page_layout("letter", "portrait")
        paint_rect = layout.paintRect(layout.Unit.Millimeter)
        paint_size = (paint_rect.width(), paint_rect.height())
        dpi = 150.0
        px_per_mm = dpi / 25.4

        def _measure_hoop_and_stitch_spans(
            origin_mode: str,
        ) -> tuple[QRectF, tuple[int, int, int, int], tuple[int, int, int, int]]:
            opts = ReportOptions(
                include_overview=True,
                include_color_sequence=False,
                include_scale_template=True,
                include_hoop_in_template=True,
                origin_mode=origin_mode,
                render_style="technical",
            )
            data = build_report_data(plan, opts, generated_date_iso="2026-12-06")
            renderer = EmbroideryReportRenderer(data, opts)

            drawn_rects: list[QRectF] = []
            orig_draw_rect = QPainter.drawRect

            def _spy_draw_rect(self_p: QPainter, *args, **kwargs):
                if len(args) == 1 and isinstance(args[0], QRectF):
                    drawn_rects.append(QRectF(args[0]))
                return orig_draw_rect(self_p, *args, **kwargs)

            with patch.object(QPainter, "drawRect", new=_spy_draw_rect):
                _render_page_to_qimage(renderer, 0, paint_size, dpi=dpi)
                tpl_img = _render_page_to_qimage(renderer, 1, paint_size, dpi=dpi)

            # Overview & Template both emit the world-mm hoop rect (120 x 160 mm).
            hoop_rects = [
                r
                for r in drawn_rects
                if abs(r.width() - 120.0) < 1e-4 and abs(r.height() - 160.0) < 1e-4
            ]
            self.assertEqual(len(hoop_rects), 2)
            self.assertEqual(hoop_rects[0], hoop_rects[1])

            usable_y0 = round(HEADER_RESERVE_MM * px_per_mm)
            usable_y1 = round((paint_size[1] - FOOTER_RESERVE_MM) * px_per_mm)
            red_x0, red_y0, red_x1, red_y1 = tpl_img.width(), tpl_img.height(), -1, -1
            for y in range(usable_y0, usable_y1):
                for x in range(tpl_img.width()):
                    c = tpl_img.pixelColor(x, y)
                    if c.red() - c.blue() > 35:
                        red_x0 = min(red_x0, x)
                        red_x1 = max(red_x1, x)
                        red_y0 = min(red_y0, y)
                        red_y1 = max(red_y1, y)

            # Measure the horizontal and vertical hoop outline edges away from the center crosshairs
            # and TOP arrowhead (sample at 25% of hoop span in X and Y).
            hx0, hy0, hx1, hy1 = resolve_hoop_rect_mm(data)
            tile = compute_template_tiles(
                compute_template_bounds_mm(
                    data, include_hoop=True, margin_mm=TEMPLATE_MARGIN_MM, include_origin=True
                ),
                (paint_size[0], max(1.0, paint_size[1] - HEADER_RESERVE_MM - FOOTER_RESERVE_MM)),
                overlap_mm=opts.tile_overlap_mm,
                auto_rotate=opts.auto_rotate_template,
            )[0]
            target_rect_px = QRectF(
                0.0,
                HEADER_RESERVE_MM * px_per_mm,
                paint_size[0] * px_per_mm,
                (paint_size[1] - HEADER_RESERVE_MM - FOOTER_RESERVE_MM) * px_per_mm,
            )
            xform = report_renderer._build_mm_viewport_transform(
                target_rect_px, tile.world_rect_mm, px_per_mm, px_per_mm, 1.0
            )
            # Probe a short horizontal/vertical band around the expected
            # top/bottom/left/right hoop edges.
            sample_x_mm = hx0 + 0.20 * (hx1 - hx0)
            sample_y_mm = hy0 + 0.20 * (hy1 - hy0)
            probe_x = round(xform.map(QPointF(sample_x_mm, hy0)).x())
            probe_y = round(xform.map(QPointF(hx0, sample_y_mm)).y())

            def _is_gray(col: QColor) -> bool:
                return (
                    col.red() < 210
                    and abs(col.red() - col.green()) <= 10
                    and abs(col.green() - col.blue()) <= 10
                )

            hoop_px_xs = [
                x
                for x in range(tpl_img.width())
                if any(_is_gray(tpl_img.pixelColor(x, probe_y + dy)) for dy in range(-6, 7))
            ]
            hoop_px_ys = [
                y
                for y in range(usable_y0, usable_y1)
                if any(_is_gray(tpl_img.pixelColor(probe_x + dx, y)) for dx in range(-6, 7))
            ]

            self.assertGreater(red_x1, red_x0)
            self.assertTrue(hoop_px_xs and hoop_px_ys)
            return (
                hoop_rects[0],
                (red_x0, red_y0, red_x1, red_y1),
                (min(hoop_px_xs), min(hoop_px_ys), max(hoop_px_xs), max(hoop_px_ys)),
            )

        # (a) design_center: hoop centered around design center (30, 30) -> [-30, -50, 90, 110]
        dc_hoop, dc_red, dc_gray = _measure_hoop_and_stitch_spans("design_center")
        dc_data = build_report_data(plan, ReportOptions(origin_mode="design_center"))
        self.assertEqual(
            (dc_hoop.left(), dc_hoop.top(), dc_hoop.right(), dc_hoop.bottom()),
            resolve_hoop_rect_mm(dc_data),
        )
        dc_red_cx = 0.5 * (dc_red[0] + dc_red[2])
        dc_red_cy = 0.5 * (dc_red[1] + dc_red[3])
        dc_gray_cx = 0.5 * (dc_gray[0] + dc_gray[2])
        dc_gray_cy = 0.5 * (dc_gray[1] + dc_gray[3])
        self.assertAlmostEqual(dc_red_cx, dc_gray_cx, delta=4.0)
        self.assertAlmostEqual(dc_red_cy, dc_gray_cy, delta=4.0)

        # (b) hoop_center: hoop stays at canvas [0, 0, 120, 160]; design sits top-left inside hoop
        hc_hoop, hc_red, hc_gray = _measure_hoop_and_stitch_spans("hoop_center")
        hc_data = build_report_data(plan, ReportOptions(origin_mode="hoop_center"))
        self.assertEqual(
            (hc_hoop.left(), hc_hoop.top(), hc_hoop.right(), hc_hoop.bottom()),
            resolve_hoop_rect_mm(hc_data),
        )
        self.assertLess(hc_red[0] - hc_gray[0], hc_gray[2] - hc_red[2] - 20)
        self.assertLess(hc_red[1] - hc_gray[1], hc_gray[3] - hc_red[3] - 20)

    def test_rr08_multitile_2x1_centering_and_unique_callout_pills(self) -> None:
        """RR-08: 2x1 template centers horizontally on page and emits each callout pill once."""
        plan = StitchPlan(
            hoop_size_mm=(160.0, 260.0),
            blocks=[
                ColorBlock(
                    color_hex="#d02020",
                    thread=ThreadMatcher().match("#d02020", preserve_color=True),
                    runs=[
                        StitchRun(
                            stitches=[
                                Stitch(10.0, 10.0, StitchCommand.STITCH),
                                Stitch(160.0, 10.0, StitchCommand.STITCH),
                                Stitch(160.0, 180.0, StitchCommand.STITCH),
                                Stitch(10.0, 180.0, StitchCommand.STITCH),
                                Stitch(10.0, 10.0, StitchCommand.STITCH),
                            ]
                        )
                    ],
                )
            ],
        )
        opts = ReportOptions(
            include_overview=False,
            include_color_sequence=False,
            include_scale_template=True,
            include_hoop_in_template=True,
            auto_rotate_template=True,
            origin_mode="design_center",
            render_style="technical",
        )
        data = build_report_data(plan, opts, generated_date_iso="2026-12-06")
        renderer = EmbroideryReportRenderer(data, opts)

        layout = build_page_layout("letter", "portrait")
        paint_rect = layout.paintRect(layout.Unit.Millimeter)
        paint_size = (paint_rect.width(), paint_rect.height())
        pages = renderer.build_pages(paint_size)
        self.assertEqual(len(pages), 2)

        dpi = 150.0
        px_per_mm = dpi / 25.4
        target_rect_px = QRectF(
            0.0,
            HEADER_RESERVE_MM * px_per_mm,
            paint_size[0] * px_per_mm,
            (paint_size[1] - HEADER_RESERVE_MM - FOOTER_RESERVE_MM) * px_per_mm,
        )

        def _pill_bbox(rect_px: QRectF, rot_deg: float) -> QRectF:
            if abs(rot_deg) == 90.0:
                c = rect_px.center()
                return QRectF(
                    c.x() - 0.5 * rect_px.height(),
                    c.y() - 0.5 * rect_px.width(),
                    rect_px.height(),
                    rect_px.width(),
                )
            return rect_px

        box_calls: list[tuple[QRectF, str, float]] = []
        orig_text_box = report_renderer._draw_text_box

        def _spy_text_box(painter, rect_px, text, **kwargs):
            box_calls.append((QRectF(rect_px), text, float(kwargs.get("rotation_deg", 0.0))))
            return orig_text_box(painter, rect_px, text, **kwargs)

        with patch.object(
            report_renderer, "_draw_text_box", autospec=True, side_effect=_spy_text_box
        ):
            page0_img = _render_page_to_qimage(renderer, 0, paint_size, dpi=dpi)
            _render_page_to_qimage(renderer, 1, paint_size, dpi=dpi)

        usable_y0 = round(HEADER_RESERVE_MM * px_per_mm)
        usable_y1 = round((paint_size[1] - FOOTER_RESERVE_MM) * px_per_mm)
        red_min_x, red_max_x = page0_img.width(), -1
        for y in range(usable_y0, usable_y1):
            for x in range(page0_img.width()):
                c = page0_img.pixelColor(x, y)
                if c.red() - c.blue() > 35:
                    red_min_x = min(red_min_x, x)
                    red_max_x = max(red_max_x, x)
        self.assertGreater(red_max_x, red_min_x)
        measured_center_x = 0.5 * (red_min_x + red_max_x)
        expected_center_x = 0.5 * paint_size[0] * px_per_mm
        self.assertAlmostEqual(measured_center_x, expected_center_x, delta=3.0)

        for label in ("↑ TOP", "150.0 mm", "170.0 mm"):
            matches = [box for box in box_calls if box[1] == label]
            self.assertEqual(len(matches), 1, f"Expected 1 callout pill for {label!r}")
            self.assertTrue(target_rect_px.contains(_pill_bbox(matches[0][0], matches[0][2])))


@contextmanager
def _isolated_preferences():
    """Provide ephemeral Preferences backed by a temporary INI file."""
    with tempfile.TemporaryDirectory() as tmpdir:
        ini_path = os.path.join(tmpdir, "pixem_report_test_prefs.ini")
        with patch.object(
            preferences,
            "QSettings",
            autospec=True,
            side_effect=lambda *args, **kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
        ):
            prefs = preferences.Preferences()
        with (
            patch.object(preferences, "get_global_preferences", return_value=prefs, autospec=True),
            patch.object(main_window, "get_global_preferences", return_value=prefs, autospec=True),
            patch.object(state, "get_global_preferences", return_value=prefs, autospec=True),
            patch.object(canvas, "get_global_preferences", return_value=prefs, autospec=True),
            patch.object(
                partition_dialog, "get_global_preferences", return_value=prefs, autospec=True
            ),
            patch.object(
                preference_dialog, "get_global_preferences", return_value=prefs, autospec=True
            ),
            patch.object(
                report_dialog, "get_global_preferences", return_value=prefs, autospec=True
            ),
        ):
            yield prefs, ini_path


def _close_clean_window(window: MainWindow) -> None:
    """Mark all open document tabs clean and close ``window`` headlessly."""
    for i in range(window._tab_widget.count()):
        doc = window._tab_widget.widget(i)
        if isinstance(doc, Document):
            doc.state.undo_stack.setClean()
    window.close()
    QApplication.processEvents()


def _wait_for_debounce(dialog: EmbroideryReportDialog, timeout_sec: float = 1.0) -> None:
    """Process Qt events until the dialog's 120 ms debounce timer finishes."""
    deadline = time.monotonic() + timeout_sec
    while dialog._debounce_timer.isActive() and time.monotonic() < deadline:
        time.sleep(0.02)
        QApplication.processEvents()
    QApplication.processEvents()


class TestReportPreferences(unittest.TestCase):
    """PR-01: Report preference coercion, NaN/Inf guards, clamping, and round-tripping."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _APP

    def test_pr01_round_trip_coercion_nan_guard_and_clamping(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ini_path = os.path.join(tmpdir, "report_prefs.ini")
            with patch.object(
                preferences,
                "QSettings",
                autospec=True,
                side_effect=lambda *args, **kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
            ):
                prefs = preferences.Preferences()

            # (a) Round-trip custom valid values across all 17 keys
            custom = {
                "paper_size": "a4",
                "orientation": "landscape",
                "include_overview": False,
                "include_color_sequence": False,
                "include_scale_template": True,
                "render_style": "technical",
                "show_jump_stitches": True,
                "show_ghost_silhouette": False,
                "include_hoop_in_template": False,
                "auto_rotate_template": False,
                "tile_overlap_mm": 15.5,
                "machine_spm": 950,
                "trim_seconds": 7.5,
                "color_change_seconds": 18.0,
                "setup_seconds": 45.0,
                "upper_thread_factor": 2.4,
                "bobbin_thread_factor": 1.3,
            }
            prefs.set_report_settings(custom)
            prefs._settings.sync()

            with patch.object(
                preferences,
                "QSettings",
                autospec=True,
                side_effect=lambda *args, **kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
            ):
                reloaded = preferences.Preferences()
            self.assertEqual(reloaded.get_report_settings(), custom)

            # (b) Manually write corrupted values into QSettings IniFormat
            raw_ini = QSettings(ini_path, QSettings.Format.IniFormat)
            raw_ini.setValue("report/include_overview", "false")
            raw_ini.setValue("report/include_color_sequence", "0")
            raw_ini.setValue("report/include_scale_template", "off")
            raw_ini.setValue("report/include_hoop_in_template", "no")
            raw_ini.setValue("report/show_jump_stitches", "on")
            raw_ini.setValue("report/show_ghost_silhouette", "invalid_bool")
            raw_ini.setValue("report/machine_spm", "not_a_number")
            raw_ini.setValue("report/trim_seconds", "not_a_number")
            raw_ini.setValue("report/color_change_seconds", "nan")
            raw_ini.setValue("report/setup_seconds", "inf")
            raw_ini.setValue("report/tile_overlap_mm", "-inf")
            raw_ini.setValue("report/upper_thread_factor", 0.1)
            raw_ini.setValue("report/bobbin_thread_factor", 50.0)
            raw_ini.setValue("report/paper_size", "tabloid")
            raw_ini.setValue("report/orientation", "sideways")
            raw_ini.setValue("report/render_style", "sketch")
            raw_ini.sync()

            sanitized = reloaded.get_report_settings()
            self.assertIs(sanitized["include_overview"], False)
            self.assertIs(sanitized["include_color_sequence"], False)
            self.assertIs(sanitized["include_scale_template"], False)
            self.assertIs(sanitized["include_hoop_in_template"], False)
            self.assertIs(sanitized["show_jump_stitches"], True)
            self.assertIs(sanitized["show_ghost_silhouette"], True)
            self.assertEqual(sanitized["machine_spm"], 700)
            self.assertEqual(sanitized["trim_seconds"], 10.0)
            self.assertEqual(sanitized["color_change_seconds"], 10.0)
            self.assertEqual(sanitized["setup_seconds"], 0.0)
            self.assertEqual(sanitized["tile_overlap_mm"], 10.0)
            self.assertTrue(math.isfinite(sanitized["color_change_seconds"]))
            self.assertTrue(math.isfinite(sanitized["setup_seconds"]))
            self.assertTrue(math.isfinite(sanitized["tile_overlap_mm"]))
            self.assertEqual(sanitized["upper_thread_factor"], 1.0)
            self.assertEqual(sanitized["bobbin_thread_factor"], 10.0)
            self.assertEqual(sanitized["paper_size"], "letter")
            self.assertEqual(sanitized["orientation"], "portrait")
            self.assertEqual(sanitized["render_style"], "realistic")

            # Out-of-range numeric clamping on QSettings values and set_report_settings
            raw_ini.setValue("report/machine_spm", 50)
            raw_ini.setValue("report/tile_overlap_mm", -4.0)
            raw_ini.sync()
            low_clamped = reloaded.get_report_settings()
            self.assertEqual(low_clamped["machine_spm"], 100)
            self.assertEqual(low_clamped["tile_overlap_mm"], 0.0)

            raw_ini.setValue("report/machine_spm", 9999)
            raw_ini.setValue("report/tile_overlap_mm", 99.0)
            raw_ini.sync()
            high_clamped = reloaded.get_report_settings()
            self.assertEqual(high_clamped["machine_spm"], 2000)
            self.assertEqual(high_clamped["tile_overlap_mm"], 30.0)

            reloaded.set_report_settings(
                {
                    "machine_spm": float("nan"),
                    "trim_seconds": float("inf"),
                    "setup_seconds": 9999.0,
                    "paper_size": "invalid",
                }
            )
            post_set = reloaded.get_report_settings()
            self.assertEqual(post_set["machine_spm"], 700)
            self.assertEqual(post_set["trim_seconds"], 10.0)
            self.assertEqual(post_set["setup_seconds"], 3600.0)
            self.assertEqual(post_set["paper_size"], "letter")


class TestEmbroideryReportDialog(unittest.TestCase):
    """DL-01: Interactive dialog preview, debounce caching, print-range reset & teardown."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _APP

    def test_dl01_dialog_controls_debounce_print_range_pdf_and_teardown(self) -> None:
        plan = _make_multi_block_plan(count=14)
        with _isolated_preferences() as (prefs, ini_path):
            # (a) Printerless CI fallback when QPrinter.isValid() is False
            with patch.object(QPrinter, "isValid", autospec=True, return_value=False):
                fallback_dialog = EmbroideryReportDialog(
                    plan=plan,
                    project_title="CI Fallback",
                    preferences=prefs,
                )
                try:
                    self.assertEqual(
                        fallback_dialog._printer.outputFormat(),
                        QPrinter.OutputFormat.PdfFormat,
                    )
                    self.assertGreaterEqual(fallback_dialog._preview.pageCount(), 2)
                finally:
                    fallback_dialog.close()

            dialog = EmbroideryReportDialog(
                plan=plan,
                project_title="Sunflower",
                default_origin_mode="design_center",
                default_snap_to_pec=False,
                default_pdf_path=str(Path(ini_path).with_name("sunflower.pixem")),
                preferences=prefs,
            )
            try:
                initial_pages = dialog._preview.pageCount()
                self.assertGreaterEqual(initial_pages, 3)

                # (d) Navigation label & Prev/Next buttons stay synchronized
                self.assertEqual(dialog._page_label.text(), f"Page 1 / {initial_pages}")
                self.assertFalse(dialog._prev_page_btn.isEnabled())
                self.assertTrue(dialog._next_page_btn.isEnabled())

                dialog._next_page_btn.click()
                QApplication.processEvents()
                self.assertEqual(dialog._preview.currentPage(), 2)
                self.assertEqual(dialog._page_label.text(), f"Page 2 / {initial_pages}")
                self.assertTrue(dialog._prev_page_btn.isEnabled())

                dialog._prev_page_btn.click()
                QApplication.processEvents()
                self.assertEqual(dialog._preview.currentPage(), 1)
                self.assertEqual(dialog._page_label.text(), f"Page 1 / {initial_pages}")
                self.assertFalse(dialog._prev_page_btn.isEnabled())

                # (b) Toggling sections/paper/orientation updates pageCount()
                dialog._overview_cb.setChecked(False)
                dialog._color_sequence_cb.setChecked(False)
                _wait_for_debounce(dialog)
                self.assertEqual(dialog._preview.pageCount(), 1)
                self.assertFalse(dialog._show_ghost_cb.isEnabled())

                dialog._overview_cb.setChecked(True)
                dialog._color_sequence_cb.setChecked(True)
                dialog._paper_combo.setCurrentIndex(dialog._paper_combo.findData("a4"))
                dialog._orientation_combo.setCurrentIndex(
                    dialog._orientation_combo.findData("landscape")
                )
                _wait_for_debounce(dialog)
                self.assertGreaterEqual(dialog._preview.pageCount(), 3)

                # (c) Layout-only changes reuse cached EmbroideryReportData;
                # data-affecting changes invoke build_report_data
                with patch.object(
                    report_dialog,
                    "build_report_data",
                    autospec=True,
                    wraps=build_report_data,
                ) as spy_build:
                    dialog._render_style_combo.setCurrentIndex(
                        dialog._render_style_combo.findData("technical")
                    )
                    dialog._include_hoop_cb.setChecked(False)
                    _wait_for_debounce(dialog)
                    self.assertEqual(spy_build.call_count, 0)

                    dialog._snap_pec_cb.setChecked(True)
                    _wait_for_debounce(dialog)
                    self.assertEqual(spy_build.call_count, 1)

                    dialog._origin_combo.setCurrentIndex(
                        dialog._origin_combo.findData("hoop_center")
                    )
                    _wait_for_debounce(dialog)
                    self.assertEqual(spy_build.call_count, 2)

                    dialog._machine_spm_spin.setValue(850)
                    _wait_for_debounce(dialog)
                    self.assertEqual(spy_build.call_count, 3)

                # (e) Save as Defaults persists to Preferences and shows feedback
                self.assertEqual(dialog._feedback_label.text(), "")
                dialog._save_defaults_btn.click()
                saved = prefs.get_report_settings()
                self.assertEqual(saved["paper_size"], "a4")
                self.assertEqual(saved["orientation"], "landscape")
                self.assertEqual(saved["render_style"], "technical")
                self.assertFalse(saved["include_hoop_in_template"])
                self.assertEqual(saved["machine_spm"], 850)
                self.assertEqual(dialog._feedback_label.text(), "Defaults saved.")
                self.assertTrue(dialog._feedback_timer.isActive())

                # (f) QPrintDialog PageRange (2..2) prints range then resets to AllPages
                total_before_print = dialog._preview.pageCount()
                self.assertGreaterEqual(total_before_print, 2)

                class _FakePrintDialog:
                    def __init__(self, printer, parent=None) -> None:
                        self._printer = printer

                    def setMinMax(self, _lo: int, _hi: int) -> None:
                        return None

                    def exec(self) -> int:
                        self._printer.setPrintRange(QPrinter.PrintRange.PageRange)
                        self._printer.setFromTo(2, 2)
                        return QDialog.DialogCode.Accepted

                observed_print_ranges: list[tuple[QPrinter.PrintRange, int, int]] = []
                orig_render = EmbroideryReportRenderer.render

                def _spy_render(self_renderer, device) -> None:
                    if isinstance(device, QPrinter):
                        observed_print_ranges.append(
                            (device.printRange(), device.fromPage(), device.toPage())
                        )
                    orig_render(self_renderer, device)

                with tempfile.TemporaryDirectory() as tmp_out:
                    out_print_pdf = os.path.join(tmp_out, "printed.pdf")
                    dialog._printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
                    dialog._printer.setOutputFileName(out_print_pdf)
                    with (
                        patch.object(report_dialog, "QPrintDialog", new=_FakePrintDialog),
                        patch.object(EmbroideryReportRenderer, "render", new=_spy_render),
                    ):
                        dialog._print_btn.click()

                    self.assertIn(
                        (QPrinter.PrintRange.PageRange, 2, 2),
                        observed_print_ranges,
                    )
                    self.assertEqual(
                        dialog._printer.printRange(),
                        QPrinter.PrintRange.AllPages,
                    )
                    self.assertEqual(dialog._preview.pageCount(), total_before_print)

                # (f2) Clicking Print... inside 120 ms debounce flushes preview before setMinMax
                observed_minmax: list[tuple[int, int]] = []

                class _SpyRangePrintDialog:
                    def __init__(self, printer, parent=None) -> None:
                        self._printer = printer

                    def setMinMax(self, lo: int, hi: int) -> None:
                        observed_minmax.append((lo, hi))

                    def exec(self) -> int:
                        return QDialog.DialogCode.Rejected

                dialog._overview_cb.setChecked(False)
                dialog._color_sequence_cb.setChecked(False)
                dialog._paper_combo.setCurrentIndex(dialog._paper_combo.findData("letter"))
                self.assertTrue(dialog._debounce_timer.isActive())
                self.assertEqual(dialog._preview.pageCount(), total_before_print)

                with patch.object(report_dialog, "QPrintDialog", new=_SpyRangePrintDialog):
                    dialog._print_btn.click()

                self.assertFalse(dialog._debounce_timer.isActive())
                self.assertEqual(dialog._preview.pageCount(), 1)
                self.assertEqual(observed_minmax, [(1, 1)])

                dialog._overview_cb.setChecked(True)
                dialog._color_sequence_cb.setChecked(True)
                dialog._paper_combo.setCurrentIndex(dialog._paper_combo.findData("a4"))
                self.assertTrue(dialog._debounce_timer.isActive())
                self.assertEqual(dialog._preview.pageCount(), 1)

                with patch.object(report_dialog, "QPrintDialog", new=_SpyRangePrintDialog):
                    dialog._print_btn.click()

                self.assertFalse(dialog._debounce_timer.isActive())
                expected_refreshed_pages = dialog._preview.pageCount()
                self.assertGreaterEqual(expected_refreshed_pages, 3)
                self.assertEqual(observed_minmax[-1], (1, expected_refreshed_pages))

                # (g) Export PDF via QFileDialog + error handling via QMessageBox
                with tempfile.TemporaryDirectory() as tmp_pdf_dir:
                    pdf_target = os.path.join(tmp_pdf_dir, "sunflower_out.pdf")
                    with patch.object(
                        report_dialog.QFileDialog,
                        "getSaveFileName",
                        autospec=True,
                        return_value=(pdf_target, "PDF Files (*.pdf)"),
                    ) as mock_save_dialog:
                        dialog._export_pdf_btn.click()

                    suggested_arg = mock_save_dialog.call_args.args[2]
                    self.assertTrue(suggested_arg.endswith("sunflower_report.pdf"))
                    self.assertTrue(Path(pdf_target).read_bytes().startswith(b"%PDF-"))
                    self.assertEqual(
                        dialog._feedback_label.text(),
                        "Exported PDF to sunflower_out.pdf.",
                    )
                    self.assertTrue(dialog._feedback_timer.isActive())

                    with (
                        patch.object(
                            report_dialog.QFileDialog,
                            "getSaveFileName",
                            autospec=True,
                            return_value=(pdf_target, "PDF Files (*.pdf)"),
                        ),
                        patch.object(
                            report_dialog,
                            "export_report_pdf",
                            autospec=True,
                            side_effect=EmbroideryExportError("disk full"),
                        ),
                        patch.object(
                            report_dialog.QMessageBox, "warning", autospec=True
                        ) as mock_warn,
                    ):
                        dialog._export_pdf_btn.click()
                        mock_warn.assert_called_once()

                # (g2) Clicking Export PDF... inside 120 ms debounce stops timer & refreshes preview
                # even if the user cancels the save file dialog.
                dialog._overview_cb.setChecked(False)
                dialog._color_sequence_cb.setChecked(False)
                dialog._paper_combo.setCurrentIndex(dialog._paper_combo.findData("letter"))
                self.assertTrue(dialog._debounce_timer.isActive())
                self.assertEqual(dialog._preview.pageCount(), expected_refreshed_pages)

                with patch.object(
                    report_dialog.QFileDialog,
                    "getSaveFileName",
                    autospec=True,
                    return_value=("", ""),
                ) as mock_cancel_dialog:
                    dialog._export_pdf_btn.click()
                    mock_cancel_dialog.assert_called_once()

                self.assertFalse(dialog._debounce_timer.isActive())
                self.assertEqual(dialog._preview.pageCount(), 1)

                dialog._overview_cb.setChecked(True)
                dialog._color_sequence_cb.setChecked(True)
                dialog._paper_combo.setCurrentIndex(dialog._paper_combo.findData("a4"))
                self.assertTrue(dialog._debounce_timer.isActive())
                self.assertEqual(dialog._preview.pageCount(), 1)

                with patch.object(
                    report_dialog.QFileDialog,
                    "getSaveFileName",
                    autospec=True,
                    return_value=("", ""),
                ) as mock_cancel_dialog:
                    dialog._export_pdf_btn.click()
                    mock_cancel_dialog.assert_called_once()

                self.assertFalse(dialog._debounce_timer.isActive())
                self.assertGreaterEqual(dialog._preview.pageCount(), 3)

                # (h) Pending debounce and feedback timers stop cleanly on close() and done()
                dialog._tile_overlap_spin.setValue(12.0)
                dialog._show_feedback("Temporary notice")
                self.assertTrue(dialog._debounce_timer.isActive())
                self.assertTrue(dialog._feedback_timer.isActive())
                dialog.close()
                self.assertFalse(dialog._debounce_timer.isActive())
                self.assertFalse(dialog._feedback_timer.isActive())

                dialog._show_feedback("Another notice")
                self.assertTrue(dialog._feedback_timer.isActive())
                dialog.done(0)
                self.assertFalse(dialog._feedback_timer.isActive())
            finally:
                dialog.close()


class TestMainWindowPrintReport(unittest.TestCase):
    """MW-01: MainWindow Print / Report menu, toolbar, shortcuts, and launch guards."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _APP

    def test_mw01_menu_toolbar_shortcuts_enablement_and_launch_guards(self) -> None:
        with _isolated_preferences():
            window = MainWindow()
            try:
                # (a) Shortcut hygiene: Print on _print_report_action, Ctrl+Alt+P on Edit Partition
                self.assertEqual(
                    window._print_report_action.shortcut(),
                    QKeySequence(QKeySequence.StandardKey.Print),
                )
                self.assertEqual(
                    window._edit_partition_action.shortcut(),
                    QKeySequence("Ctrl+Alt+P"),
                )

                # (b) File menu placement immediately after Export to PNG As...
                file_menu = None
                for action in window.menuBar().actions():
                    menu = action.menu()
                    if (
                        isinstance(menu, QMenu)
                        and window._export_to_png_as_action in menu.actions()
                    ):
                        file_menu = menu
                        break
                self.assertIsNotNone(file_menu)
                file_actions = file_menu.actions()
                png_idx = file_actions.index(window._export_to_png_as_action)
                self.assertIs(file_actions[png_idx + 1], window._print_report_action)

                # Toolbar placement immediately after Save: Export then Print / Report
                toolbar_actions = window._toolbar.actions()
                save_idx = toolbar_actions.index(window._save_action)
                self.assertIs(toolbar_actions[save_idx + 1], window._export_action)
                self.assertIs(toolbar_actions[save_idx + 2], window._print_report_action)

                # (c) Enablement tracks open project state
                self.assertFalse(window._print_report_action.isEnabled())

                window._on_new_project()
                QApplication.processEvents()
                self.assertTrue(window._print_report_action.isEnabled())
                self.assertIsNotNone(window.state)

                # (d) Zero-stitch guard shows QMessageBox.information and skips dialog
                with (
                    patch.object(
                        main_window.QMessageBox, "information", autospec=True
                    ) as mock_info,
                    patch.object(
                        main_window, "EmbroideryReportDialog", autospec=True
                    ) as mock_dialog_cls,
                ):
                    window._on_print_report()
                    mock_info.assert_called_once()
                    mock_dialog_cls.assert_not_called()

                # (e) Stitched project flushes stitch plan & launches EmbroideryReportDialog
                img = QImage(4, 4, QImage.Format.Format_ARGB32)
                img.fill(QColor("#d02020"))
                part = Partition(
                    name="patch_part",
                    color="#d02020",
                    route=[Rect(0, 0), Rect(1, 0), Rect(1, 1), Rect(0, 1)],
                )
                layer = ImageLayer(img)
                layer.properties = LayerProperties(name="patch", pixel_size=(2.0, 2.0))
                layer.partitions = {"patch_part": part}
                window.state.add_layer(layer)
                window.state.properties.embroidery_origin_mode = "hoop_center"
                window.state.properties.embroidery_snap_to_pec = True

                mock_dialog_instance = create_autospec(
                    main_window.EmbroideryReportDialog, instance=True
                )
                with (
                    patch.object(
                        window,
                        "_flush_active_stitch_plan",
                        autospec=True,
                        wraps=window._flush_active_stitch_plan,
                    ) as spy_flush,
                    patch.object(
                        main_window,
                        "EmbroideryReportDialog",
                        autospec=True,
                        return_value=mock_dialog_instance,
                    ) as mock_dialog_cls,
                ):
                    window._on_print_report()
                    spy_flush.assert_called_once()
                    mock_dialog_cls.assert_called_once()
                    kwargs = mock_dialog_cls.call_args.kwargs
                    self.assertGreater(kwargs["plan"].compute_stats().total_stitches, 0)
                    self.assertEqual(kwargs["default_origin_mode"], "hoop_center")
                    self.assertIs(kwargs["default_snap_to_pec"], True)
                    self.assertIs(kwargs["parent"], window)
                    mock_dialog_instance.exec.assert_called_once()
            finally:
                _close_clean_window(window)


if __name__ == "__main__":
    unittest.main()
