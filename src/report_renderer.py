# Pixem
# Copyright 2025 - Ricardo Quesada

"""Native Qt embroidery operator report renderer and atomic PDF exporter.

Renders Job Overview, Ordered Color Sequence, and true 1:1 physical-scale
Placement Template pages onto any ``QPagedPaintDevice`` (``QPrinter`` or
``QPdfWriter``) or offscreen ``QImage`` via a single shared ``QPainter`` pipeline.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QFile, QIODevice, QMarginsF, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPagedPaintDevice,
    QPageLayout,
    QPageSize,
    QPaintDevice,
    QPainter,
    QPdfWriter,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
)
from PySide6.QtPrintSupport import QPrinter

from embroidery import (
    ColorBlock,
    EmbroideryExportError,
    EmbroideryReportData,
    ReportBlockEntry,
    ReportOptions,
    TemplateTile,
    compute_color_sequence_page_ranges,
    compute_template_bounds_mm,
    compute_template_tiles,
    format_duration_hms,
    resolve_hoop_rect_mm,
)
from embroidery.exporter import atomic_temp_output, validate_output_path
from embroidery.report import VALID_ORIENTATIONS, VALID_PAPER_SIZES
from stitch_rendering import (
    REL_LUM_THRESHOLD,
    ViewMode,
    draw_color_blocks,
    relative_luminance,
    render_design_ghost_silhouette,
)

# Reserve top and bottom page chrome bands so 1:1 stitches never collide with banners or rulers.
HEADER_RESERVE_MM: float = 15.0
FOOTER_RESERVE_MM: float = 16.0
DEFAULT_DPI: float = 300.0
MM_PER_INCH: float = 25.4
COLOR_ROW_HEIGHT_MM: float = 24.0
COLOR_SUBHEADER_HEIGHT_MM: float = 16.0
TEMPLATE_MARGIN_MM: float = 5.0
PAGE_MARGIN_MM: float = 10.0

_GHOST_SILHOUETTE_OPACITY: float = 0.14
_GHOST_IMAGE_SIZE_PX: int = 240
_TEMPLATE_MIN_STROKE_MM: float = 0.18
_THUMB_MIN_STROKE_MM: float = 0.14
_THUMB_PAD_MM: float = 0.5

PagePaintFn = Callable[[QPainter, "_PageGeometry", int, int], None]


@dataclass(frozen=True, slots=True)
class _PageGeometry:
    """Printable-area-relative geometry and DPI conversion helpers for one page."""

    paint_w_mm: float
    paint_h_mm: float
    px_per_mm_x: float
    px_per_mm_y: float

    @property
    def usable_h_mm(self) -> float:
        """Height in mm between ``HEADER_RESERVE_MM`` and ``FOOTER_RESERVE_MM``."""
        return max(1.0, self.paint_h_mm - HEADER_RESERVE_MM - FOOTER_RESERVE_MM)

    @property
    def avg_px_per_mm(self) -> float:
        """Mean horizontal/vertical pixel density per millimeter."""
        return 0.5 * (self.px_per_mm_x + self.px_per_mm_y)

    def x_px(self, x_mm: float) -> float:
        """Convert printable-area X in millimeters to device pixels."""
        return x_mm * self.px_per_mm_x

    def y_px(self, y_mm: float) -> float:
        """Convert printable-area Y in millimeters to device pixels."""
        return y_mm * self.px_per_mm_y

    def pt_px(self, x_mm: float, y_mm: float) -> QPointF:
        """Convert printable-area ``(x_mm, y_mm)`` to a ``QPointF`` in device pixels."""
        return QPointF(x_mm * self.px_per_mm_x, y_mm * self.px_per_mm_y)

    def rect_px(self, x_mm: float, y_mm: float, w_mm: float, h_mm: float) -> QRectF:
        """Convert a printable-area rectangle in millimeters to device pixels."""
        return QRectF(
            x_mm * self.px_per_mm_x,
            y_mm * self.px_per_mm_y,
            w_mm * self.px_per_mm_x,
            h_mm * self.px_per_mm_y,
        )

    def pen_width_px(self, width_mm: float) -> float:
        """Return a DPI-safe stroke width in pixels (never below 1.0 px)."""
        return max(1.0, width_mm * self.avg_px_per_mm)


def build_page_layout(paper_size: str, orientation: str) -> QPageLayout:
    """Return a 10 mm-margin ``QPageLayout`` for ``'letter'`` or ``'a4'``.

    Args:
        paper_size: Target paper size identifier (``"letter"`` or ``"a4"``).
        orientation: Page orientation (``"portrait"`` or ``"landscape"``).

    Returns:
        Configured ``QPageLayout`` with 10 mm margins on all sides.

    Raises:
        ValueError: If ``paper_size`` or ``orientation`` is unsupported.
    """
    if paper_size not in VALID_PAPER_SIZES:
        raise ValueError(
            f"Invalid paper_size {paper_size!r}; expected one of {sorted(VALID_PAPER_SIZES)}."
        )
    if orientation not in VALID_ORIENTATIONS:
        raise ValueError(
            f"Invalid orientation {orientation!r}; expected one of {sorted(VALID_ORIENTATIONS)}."
        )

    size_id = QPageSize.PageSizeId.A4 if paper_size == "a4" else QPageSize.PageSizeId.Letter
    orient = (
        QPageLayout.Orientation.Landscape
        if orientation == "landscape"
        else QPageLayout.Orientation.Portrait
    )
    return QPageLayout(
        QPageSize(size_id),
        orient,
        QMarginsF(PAGE_MARGIN_MM, PAGE_MARGIN_MM, PAGE_MARGIN_MM, PAGE_MARGIN_MM),
        QPageLayout.Unit.Millimeter,
    )


def _make_font(point_size: float, *, bold: bool = False) -> QFont:
    """Create a crisp report font sized strictly in device-independent points."""
    font = QFont()
    font.setPointSizeF(point_size)
    font.setBold(bold)
    return font


def _fit_point_size(
    text: str,
    base_point_size: float,
    max_width_px: float,
    *,
    bold: bool = False,
    min_point_size: float = 5.0,
    device: QPaintDevice | None = None,
) -> float:
    """Scale ``base_point_size`` down to ``min_point_size`` so ``text`` fits ``max_width_px``."""
    if max_width_px <= 1.0 or not text:
        return base_point_size
    font = _make_font(base_point_size, bold=bold)
    metrics = QFontMetricsF(font, device) if device is not None else QFontMetricsF(font)
    advance_px = metrics.horizontalAdvance(text)
    if advance_px <= max_width_px:
        return base_point_size

    scaled = max(min_point_size, base_point_size * (max_width_px / advance_px) * 0.96)
    while scaled > min_point_size:
        test_metrics = (
            QFontMetricsF(_make_font(scaled, bold=bold), device)
            if device is not None
            else QFontMetricsF(_make_font(scaled, bold=bold))
        )
        if test_metrics.horizontalAdvance(text) <= max_width_px:
            break
        scaled = max(min_point_size, scaled - 0.25)
    return scaled


def _elide_text(
    text: str,
    font: QFont,
    max_width_px: float,
    device: QPaintDevice | None = None,
) -> str:
    """Elide ``text`` with a trailing ellipsis to fit inside ``max_width_px``."""
    if max_width_px <= 1.0:
        return ""
    # Pass the target paint device so font metrics match 300-1200 DPI printers
    # rather than screen DPI.
    metrics = QFontMetricsF(font, device) if device is not None else QFontMetricsF(font)
    return metrics.elidedText(text, Qt.TextElideMode.ElideRight, max_width_px)


def _draw_text_box(
    painter: QPainter,
    rect_px: QRectF,
    text: str,
    *,
    point_size: float,
    color: QColor,
    bold: bool = False,
    alignment: Qt.AlignmentFlag | int = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
    elide: bool = True,
    rotation_deg: float = 0.0,
) -> None:
    """Draw single-line text under an identity-scale transform using point-sized fonts."""
    font = _make_font(point_size, bold=bold)
    painter.setFont(font)
    painter.setPen(QPen(color))
    display_text = (
        _elide_text(text, font, rect_px.width(), device=painter.device()) if elide else text
    )
    if rotation_deg == 0.0:
        painter.drawText(rect_px, alignment, display_text)
        return

    painter.save()
    painter.translate(rect_px.center())
    painter.rotate(rotation_deg)
    local_rect = QRectF(
        -0.5 * rect_px.width(),
        -0.5 * rect_px.height(),
        rect_px.width(),
        rect_px.height(),
    )
    painter.drawText(local_rect, alignment, display_text)
    painter.restore()


def _build_mm_viewport_transform(
    target_rect_px: QRectF,
    world_bounds_mm: tuple[float, float, float, float],
    px_per_mm_x: float,
    px_per_mm_y: float,
    scale_factor: float,
    *,
    rotate_90_cw: bool = False,
) -> QTransform:
    """Build the ``T_center * S * R * T_world`` matrix mapping world mm to device px."""
    min_x, min_y, max_x, max_y = world_bounds_mm
    cx_mm = 0.5 * (min_x + max_x)
    cy_mm = 0.5 * (min_y + max_y)
    center = target_rect_px.center()

    # Scale in device pixels before optional rotation so anisotropic DPI axes stay orthogonal.
    transform = QTransform()
    transform.translate(center.x(), center.y())
    transform.scale(px_per_mm_x * scale_factor, px_per_mm_y * scale_factor)
    if rotate_90_cw:
        transform.rotate(90.0)
    transform.translate(-cx_mm, -cy_mm)
    return transform


def _paint_mm_viewport(
    painter: QPainter,
    target_rect_px: QRectF,
    world_bounds_mm: tuple[float, float, float, float],
    px_per_mm_x: float,
    px_per_mm_y: float,
    scale_factor: float,
    draw_fn: Callable[[QPainter, float], None],
    *,
    rotate_90_cw: bool = False,
) -> None:
    """Clip to ``target_rect_px`` and execute ``draw_fn`` in millimeter coordinates."""
    transform = _build_mm_viewport_transform(
        target_rect_px,
        world_bounds_mm,
        px_per_mm_x,
        px_per_mm_y,
        scale_factor,
        rotate_90_cw=rotate_90_cw,
    )
    painter.save()
    painter.setClipRect(target_rect_px)
    painter.setTransform(transform, combine=True)
    effective_px_per_mm = 0.5 * (px_per_mm_x + px_per_mm_y) * scale_factor
    draw_fn(painter, effective_px_per_mm)
    painter.restore()


def _format_thread_catalog_line(block: ColorBlock) -> str:
    """Format thread brand, catalog number, and chart cleanly for Color Sequence rows."""
    thread = block.thread
    brand = (thread.brand or "").strip()
    catalog = (thread.catalog_number or "").strip()
    chart = (thread.chart or "").strip()

    if brand and catalog:
        base = f"{brand} #{catalog}"
        if chart and chart.lower() not in brand.lower():
            return f"{base} ({chart})"
        return base
    if catalog:
        prefix = chart or "Thread"
        return f"{prefix} #{catalog}"
    if brand:
        return brand
    if chart:
        return f"{chart} Thread"
    return "Custom Thread"


def _effective_overlap_mm(
    requested_overlap_mm: float, usable_size_mm: tuple[float, float]
) -> float:
    """Return the clamped seam overlap matching ``compute_template_tiles``."""
    usable_w = max(1.0, float(usable_size_mm[0]))
    usable_h = max(1.0, float(usable_size_mm[1]))
    return min(max(0.0, float(requested_overlap_mm)), 0.4 * min(usable_w, usable_h))


def _resolve_page_indices(device: QPagedPaintDevice, total_pages: int) -> list[int]:
    """Resolve 0-based page indices honoring ``QPrinter.PrintRange.PageRange``."""
    if not (isinstance(device, QPrinter) and device.printRange() == QPrinter.PrintRange.PageRange):
        return list(range(total_pages))

    from_page = device.fromPage()
    to_page = device.toPage()
    start_page = 1 if from_page <= 0 else from_page
    end_page = total_pages if to_page <= 0 else to_page
    start_page = max(1, start_page)
    end_page = min(total_pages, end_page)
    if start_page > end_page:
        return []
    return list(range(start_page - 1, end_page))


def _draw_tile_crop_and_overlap_marks(
    painter: QPainter,
    tile: TemplateTile,
    overlap_mm: float,
) -> None:
    """Draw dashed overlap seam borders and corner L-shaped crop marks in world mm."""
    x0, y0, x1, y1 = tile.world_rect_mm
    if overlap_mm > 0.0:
        overlap_pen = QPen(QColor("#9ca3af"), 0.20, Qt.PenStyle.DashLine)
        painter.setPen(overlap_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if tile.col > 0:
            painter.drawLine(QPointF(x0 + overlap_mm, y0), QPointF(x0 + overlap_mm, y1))
        if tile.col < tile.total_cols - 1:
            painter.drawLine(QPointF(x1 - overlap_mm, y0), QPointF(x1 - overlap_mm, y1))
        if tile.row > 0:
            painter.drawLine(QPointF(x0, y0 + overlap_mm), QPointF(x1, y0 + overlap_mm))
        if tile.row < tile.total_rows - 1:
            painter.drawLine(QPointF(x0, y1 - overlap_mm), QPointF(x1, y1 - overlap_mm))

    # Corner L-shaped crop marks at the tile's inner alignment corners.
    inset_left = overlap_mm if tile.col > 0 else 1.5
    inset_right = overlap_mm if tile.col < tile.total_cols - 1 else 1.5
    inset_top = overlap_mm if tile.row > 0 else 1.5
    inset_bottom = overlap_mm if tile.row < tile.total_rows - 1 else 1.5

    cx0 = x0 + inset_left
    cx1 = x1 - inset_right
    cy0 = y0 + inset_top
    cy1 = y1 - inset_bottom
    arm = 4.5

    crop_pen = QPen(
        QColor("#111827"),
        0.25,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.FlatCap,
    )
    painter.setPen(crop_pen)
    # Top-left L
    painter.drawLine(QPointF(cx0, cy0), QPointF(cx0 + arm, cy0))
    painter.drawLine(QPointF(cx0, cy0), QPointF(cx0, cy0 + arm))
    # Top-right L
    painter.drawLine(QPointF(cx1, cy0), QPointF(cx1 - arm, cy0))
    painter.drawLine(QPointF(cx1, cy0), QPointF(cx1, cy0 + arm))
    # Bottom-left L
    painter.drawLine(QPointF(cx0, cy1), QPointF(cx0 + arm, cy1))
    painter.drawLine(QPointF(cx0, cy1), QPointF(cx0, cy1 - arm))
    # Bottom-right L
    painter.drawLine(QPointF(cx1, cy1), QPointF(cx1 - arm, cy1))
    painter.drawLine(QPointF(cx1, cy1), QPointF(cx1, cy1 - arm))


def _tile_owns_world_point(
    tile: TemplateTile,
    wx: float,
    wy: float,
    overlap_mm: float,
) -> bool:
    """Return True if ``tile`` is the single canonical owner of world point ``(wx, wy)``.

    Splits overlap zones between adjacent tiles at rounded seam midpoints so
    world-anchored callout pills render cleanly once across multi-tile grids.
    """
    tx0, ty0, tx1, ty1 = tile.world_rect_mm
    if wx < tx0 or wx > tx1 or wy < ty0 or wy > ty1:
        return False

    half_ov = 0.5 * max(0.0, float(overlap_mm))
    if tile.col > 0 and wx <= round(tx0 + half_ov, 6):
        return False
    if tile.col < tile.total_cols - 1 and wx > round(tx1 - half_ov, 6):
        return False
    if tile.row > 0 and wy <= round(ty0 + half_ov, 6):
        return False
    return not (tile.row < tile.total_rows - 1 and wy > round(ty1 - half_ov, 6))


class EmbroideryReportRenderer:
    """Renders an ``EmbroideryReportData`` pack onto Qt paint devices or ``QImage``s.

    All coordinates are anchored at ``(0.0, 0.0)`` inside the device's printable
    area ``(paint_rect_mm.width(), paint_rect_mm.height())`` so margins are never
    double-applied. Typography uses point-sized ``QFont``s under an identity
    transform, while stitches, hoops, crosshairs, crop marks, and calibration
    rulers render inside isolated millimeter-scaled ``QPainter`` scopes.
    """

    def __init__(self, data: EmbroideryReportData, options: ReportOptions):
        """Initialize the renderer for an immutable report payload and options.

        Args:
            data: Built ``EmbroideryReportData`` payload.
            options: Report layout, section, and stitch styling options.
        """
        self.data = data
        self.options = options
        self._view_mode = (
            ViewMode.TECHNICAL_STITCH
            if options.render_style == "technical"
            else ViewMode.REALISTIC_STITCH
        )
        self._all_blocks: list[ColorBlock] = [entry.block for entry in data.blocks]
        self._thumb_world_bounds_mm = self._compute_thumb_world_bounds()
        self._ghost_qimage: QImage | None = None

    def _compute_thumb_world_bounds(self) -> tuple[float, float, float, float]:
        """Return padded world bounds shared by ghost silhouettes and swatch overlays."""
        if self.data.stats.bounds_mm is not None:
            min_x, min_y, max_x, max_y = self.data.stats.bounds_mm
        else:
            hoop_w, hoop_h = self.data.resolved_plan.hoop_size_mm
            min_x, min_y, max_x, max_y = 0.0, 0.0, hoop_w, hoop_h
        # Pad by _THUMB_PAD_MM so 0.38 mm outer strokes never clip and layers align sub-pixel-exact.
        return (
            min_x - _THUMB_PAD_MM,
            min_y - _THUMB_PAD_MM,
            max_x + _THUMB_PAD_MM,
            max_y + _THUMB_PAD_MM,
        )

    def _get_ghost_qimage(self) -> QImage | None:
        """Lazily build and cache the shared O(N) design ghost silhouette image.

        Returns:
            Cached ghost ``QImage``, or None when ``show_ghost_silhouette`` is
            disabled.
        """
        if not self.options.show_ghost_silhouette:
            return None
        if self._ghost_qimage is None:
            self._ghost_qimage = render_design_ghost_silhouette(
                self._all_blocks,
                self._thumb_world_bounds_mm,
                target_size_px=_GHOST_IMAGE_SIZE_PX,
            )
        return self._ghost_qimage

    def update_context(self, data: EmbroideryReportData, options: ReportOptions) -> None:
        """Updates rendered data and options while preserving cached ghost silhouettes."""
        if data is not self.data:
            self.data = data
            self._all_blocks = [entry.block for entry in data.blocks]
            self._thumb_world_bounds_mm = self._compute_thumb_world_bounds()
            self._ghost_qimage = None
        self.options = options
        self._view_mode = (
            ViewMode.TECHNICAL_STITCH
            if options.render_style == "technical"
            else ViewMode.REALISTIC_STITCH
        )

    def build_pages(self, paint_size_mm: tuple[float, float]) -> Sequence[PagePaintFn]:
        """Build ordered per-page paint callables for ``paint_size_mm``.

        Args:
            paint_size_mm: Printable area ``(paint_w_mm, paint_h_mm)`` in mm.

        Returns:
            Ordered list of page-paint functions matching enabled sections.
        """
        paint_w_mm = max(1.0, float(paint_size_mm[0]))
        paint_h_mm = max(1.0, float(paint_size_mm[1]))
        usable_h_mm = max(1.0, paint_h_mm - HEADER_RESERVE_MM - FOOTER_RESERVE_MM)

        pages: list[PagePaintFn] = []
        if self.options.include_overview:
            pages.append(self._paint_overview_page)

        if self.options.include_color_sequence:
            first_cap = max(
                1,
                math.floor((usable_h_mm - COLOR_SUBHEADER_HEIGHT_MM) / COLOR_ROW_HEIGHT_MM),
            )
            cont_cap = max(1, math.floor(usable_h_mm / COLOR_ROW_HEIGHT_MM))
            ranges = compute_color_sequence_page_ranges(len(self.data.blocks), first_cap, cont_cap)
            for slice_idx, (start_idx, end_idx) in enumerate(ranges):
                is_first = slice_idx == 0
                entries_slice = self.data.blocks[start_idx:end_idx]

                def _make_color_page(
                    chunk: Sequence[ReportBlockEntry] = entries_slice,
                    first_flag: bool = is_first,
                ) -> PagePaintFn:
                    return lambda painter, geom, p_num, tot: self._paint_color_sequence_page(
                        painter, geom, p_num, tot, chunk, show_subheader=first_flag
                    )

                pages.append(_make_color_page())

        if self.options.include_scale_template:
            # Include origin_mm so Hoop Center crosshairs stay unclipped when
            # hoop outline is hidden.
            template_bounds = compute_template_bounds_mm(
                self.data,
                include_hoop=self.options.include_hoop_in_template,
                margin_mm=TEMPLATE_MARGIN_MM,
                include_origin=True,
            )
            usable_size_mm = (paint_w_mm, usable_h_mm)
            tiles = compute_template_tiles(
                template_bounds,
                usable_size_mm,
                overlap_mm=self.options.tile_overlap_mm,
                auto_rotate=self.options.auto_rotate_template,
            )
            overlap_mm = _effective_overlap_mm(self.options.tile_overlap_mm, usable_size_mm)
            for tile in tiles:

                def _make_template_page(
                    tile_item: TemplateTile = tile,
                    eff_overlap: float = overlap_mm,
                ) -> PagePaintFn:
                    return lambda painter, geom, p_num, tot: self._paint_template_page(
                        painter, geom, p_num, tot, tile_item, eff_overlap
                    )

                pages.append(_make_template_page())

        return pages

    def paint_page(
        self,
        painter: QPainter,
        page_index: int,
        paint_size_mm: tuple[float, float],
        dpi_x: float,
        dpi_y: float,
        *,
        _pages: Sequence[PagePaintFn] | None = None,
    ) -> None:
        """Paint a single 0-based ``page_index`` onto an already-begun ``painter``.

        Uses the same code path for ``render(device)`` and offscreen ``QImage``
        unit tests.

        Args:
            painter: Active ``QPainter`` anchored at printable ``(0, 0)``.
            page_index: 0-based page index in ``build_pages(paint_size_mm)``.
            paint_size_mm: Printable area ``(paint_w_mm, paint_h_mm)`` in mm.
            dpi_x: Horizontal logical DPI. Falls back to 300.0 if ``<= 0``.
            dpi_y: Vertical logical DPI. Falls back to 300.0 if ``<= 0``.
            _pages: Optional precomputed page callables; when ``None``, pages
                are built from ``paint_size_mm``.

        Raises:
            IndexError: If ``page_index`` is outside ``[0, len(pages))``.
        """
        pages = _pages if _pages is not None else self.build_pages(paint_size_mm)
        total_pages = len(pages)
        if page_index < 0 or page_index >= total_pages:
            raise IndexError(f"page_index {page_index} out of range for {total_pages} pages.")

        # Fall back to 300 DPI when headless or virtual print drivers report <= 0 DPI.
        safe_dpi_x = float(dpi_x) if dpi_x > 0 else DEFAULT_DPI
        safe_dpi_y = float(dpi_y) if dpi_y > 0 else DEFAULT_DPI
        geom = _PageGeometry(
            paint_w_mm=max(1.0, float(paint_size_mm[0])),
            paint_h_mm=max(1.0, float(paint_size_mm[1])),
            px_per_mm_x=safe_dpi_x / MM_PER_INCH,
            px_per_mm_y=safe_dpi_y / MM_PER_INCH,
        )

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pages[page_index](painter, geom, page_index + 1, total_pages)
        painter.restore()

    def render(self, device: QPagedPaintDevice) -> None:
        """Render all selected pages of the report onto ``device``.

        Honors a clamped 1-based ``QPrinter.PrintRange.PageRange`` when writing
        to a ``QPrinter``. Calls ``device.newPage()`` only between emitted pages.

        Args:
            device: Target ``QPrinter`` or ``QPdfWriter``.

        Raises:
            EmbroideryExportError: If ``QPainter.begin(device)`` or
                ``device.newPage()`` fails.
        """
        # With fullPage=False, QPainter starts at printable (0, 0), so use width/height only.
        paint_rect_mm = device.pageLayout().paintRect(QPageLayout.Unit.Millimeter)
        paint_size_mm = (
            max(1.0, float(paint_rect_mm.width())),
            max(1.0, float(paint_rect_mm.height())),
        )
        raw_dpi_x = device.logicalDpiX()
        raw_dpi_y = device.logicalDpiY()
        dpi_x = float(raw_dpi_x) if raw_dpi_x > 0 else DEFAULT_DPI
        dpi_y = float(raw_dpi_y) if raw_dpi_y > 0 else DEFAULT_DPI

        pages = self.build_pages(paint_size_mm)
        total_pages = len(pages)
        if total_pages == 0:
            painter = QPainter()
            if not painter.begin(device):
                raise EmbroideryExportError("Failed to initialize painter for report device.")
            if not painter.end():
                raise EmbroideryExportError("Failed to finalize report output device.")
            return

        page_indices = _resolve_page_indices(device, total_pages)
        if not page_indices:
            return

        painter = QPainter()
        if not painter.begin(device):
            raise EmbroideryExportError("Failed to initialize painter for report device.")
        ended = False
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            for emitted_idx, page_idx in enumerate(page_indices):
                if emitted_idx > 0 and not device.newPage():
                    raise EmbroideryExportError(
                        f"Failed to advance to page {page_idx + 1} on output device."
                    )
                self.paint_page(
                    painter,
                    page_idx,
                    paint_size_mm,
                    dpi_x,
                    dpi_y,
                    _pages=pages,
                )
            ended = painter.end()
        finally:
            if not ended and painter.isActive():
                painter.end()
        if not ended:
            raise EmbroideryExportError("Failed to finalize report output device.")

    def _paint_chrome(
        self,
        painter: QPainter,
        geom: _PageGeometry,
        *,
        subtitle: str,
        page_num: int,
        total_pages: int,
        is_template: bool = False,
        tile: TemplateTile | None = None,
        overlap_mm: float = 0.0,
    ) -> None:
        """Paint consistent header and footer chrome inside ``HEADER/FOOTER_RESERVE_MM``."""
        w = geom.paint_w_mm
        h = geom.paint_h_mm

        # Header top row (y: 0.5 .. 6.0 mm)
        header_title = f"Pixem Embroidery Report  ·  {self.options.project_title}"
        _draw_text_box(
            painter,
            geom.rect_px(0.0, 0.5, max(10.0, w - 34.0), 5.5),
            header_title,
            point_size=9.5,
            color=QColor("#111827"),
            bold=True,
        )
        _draw_text_box(
            painter,
            geom.rect_px(max(0.0, w - 32.0), 0.5, 32.0, 5.5),
            self.data.generated_date_iso,
            point_size=8.5,
            color=QColor("#6b7280"),
            alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )

        # Header second row (y: 6.6 .. 12.8 mm)
        if is_template:
            scale_text = "SCALE 1:1 (100%) — PRINT AT ACTUAL SIZE / DO NOT FIT TO PAGE"
            scale_font = _make_font(7.4, bold=True)
            device = painter.device()
            scale_metrics = (
                QFontMetricsF(scale_font, device)
                if device is not None
                else QFontMetricsF(scale_font)
            )
            scale_text_mm = scale_metrics.horizontalAdvance(scale_text) / max(
                1e-3, geom.px_per_mm_x
            )
            pill_w = min(w, max(92.0, min(w * 0.56, 110.0, scale_text_mm + 6.0)))
            pill_rect = geom.rect_px(0.0, 6.6, pill_w, 6.0)
            painter.setPen(QPen(QColor("#d97706"), geom.pen_width_px(0.25)))
            painter.setBrush(QColor("#fef3c7"))
            painter.drawRoundedRect(pill_rect, geom.x_px(1.2), geom.y_px(1.2))
            pill_inner_rect = geom.rect_px(2.0, 6.6, max(4.0, pill_w - 4.0), 6.0)
            scale_pt = _fit_point_size(
                scale_text,
                7.4,
                pill_inner_rect.width(),
                bold=True,
                min_point_size=5.0,
                device=device,
            )
            _draw_text_box(
                painter,
                pill_inner_rect,
                scale_text,
                point_size=scale_pt,
                color=QColor("#92400e"),
                bold=True,
                alignment=Qt.AlignmentFlag.AlignCenter,
            )
            if w - pill_w >= 26.0:
                header_parts = [subtitle]
                if tile is not None and (tile.total_rows * tile.total_cols) > 1:
                    header_parts.append(f"Overlap {overlap_mm:.0f} mm")
                if tile is not None and tile.rotated_90:
                    header_parts.append("Rotated 90° CW")
                right_label = " · ".join(header_parts)
                right_rect = geom.rect_px(pill_w + 2.0, 6.6, w - pill_w - 2.0, 6.0)
                right_pt = _fit_point_size(
                    right_label,
                    7.8,
                    right_rect.width(),
                    bold=True,
                    min_point_size=5.0,
                    device=device,
                )
                _draw_text_box(
                    painter,
                    right_rect,
                    right_label,
                    point_size=right_pt,
                    color=QColor("#374151"),
                    bold=True,
                    alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                )
        else:
            _draw_text_box(
                painter,
                geom.rect_px(0.0, 6.8, max(10.0, w - 45.0), 5.5),
                subtitle,
                point_size=8.8,
                color=QColor("#4b5563"),
                bold=True,
            )
            palette_text = "Brother PEC Palette" if self.options.snap_to_pec else "Project Colors"
            _draw_text_box(
                painter,
                geom.rect_px(max(0.0, w - 44.0), 6.8, 44.0, 5.5),
                palette_text,
                point_size=8.0,
                color=QColor("#6b7280"),
                alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            )

        # Header bottom divider
        painter.setPen(QPen(QColor("#d1d5db"), geom.pen_width_px(0.22)))
        painter.drawLine(geom.pt_px(0.0, 14.1), geom.pt_px(w, 14.1))

        # Footer top divider
        footer_top = h - FOOTER_RESERVE_MM
        painter.setPen(QPen(QColor("#d1d5db"), geom.pen_width_px(0.22)))
        painter.drawLine(geom.pt_px(0.0, footer_top + 0.8), geom.pt_px(w, footer_top + 0.8))

        if is_template:
            self._paint_calibration_rulers(painter, geom, footer_top)
            _draw_text_box(
                painter,
                geom.rect_px(max(0.0, w - 60.0), footer_top + 2.2, 60.0, 5.2),
                "Pixem",
                point_size=7.8,
                color=QColor("#6b7280"),
                alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            )
            _draw_text_box(
                painter,
                geom.rect_px(max(0.0, w - 60.0), footer_top + 7.8, 60.0, 6.0),
                f"Page {page_num} of {total_pages}",
                point_size=8.2,
                color=QColor("#374151"),
                bold=True,
                alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            )
            return

        _draw_text_box(
            painter,
            geom.rect_px(0.0, footer_top + 3.0, 60.0, 10.0),
            "Pixem",
            point_size=8.2,
            color=QColor("#6b7280"),
        )
        _draw_text_box(
            painter,
            geom.rect_px(max(0.0, w - 60.0), footer_top + 3.0, 60.0, 10.0),
            f"Page {page_num} of {total_pages}",
            point_size=8.2,
            color=QColor("#374151"),
            bold=True,
            alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )

    def _paint_calibration_rulers(
        self,
        painter: QPainter,
        geom: _PageGeometry,
        footer_top_mm: float,
    ) -> None:
        """Draw stacked 0..50 mm and 0..2 in calibration rulers inside ``FOOTER_RESERVE_MM``."""
        x_start_mm = 2.0
        y_mm_base = footer_top_mm + 6.2
        y_in_base = footer_top_mm + 12.6

        painter.save()
        painter.scale(geom.px_per_mm_x, geom.px_per_mm_y)
        ruler_pen = QPen(
            QColor("#111827"),
            0.18,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.FlatCap,
            Qt.PenJoinStyle.MiterJoin,
        )
        painter.setPen(ruler_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # 0..50 mm bar (exact 50.000 mm baseline + upward 1/5/10 mm ticks)
        painter.drawLine(QPointF(x_start_mm, y_mm_base), QPointF(x_start_mm + 50.0, y_mm_base))
        for mm in range(51):
            if mm % 10 == 0:
                tick_h = 3.0
            elif mm % 5 == 0:
                tick_h = 2.0
            else:
                tick_h = 1.2
            tx = x_start_mm + float(mm)
            painter.drawLine(QPointF(tx, y_mm_base), QPointF(tx, y_mm_base - tick_h))

        # 0..2 in bar (exact 50.800 mm baseline + upward 1/8, 1/4, 1/2, 1 in ticks)
        painter.drawLine(QPointF(x_start_mm, y_in_base), QPointF(x_start_mm + 50.8, y_in_base))
        for eighth in range(17):
            if eighth % 8 == 0:
                tick_h = 3.0
            elif eighth % 4 == 0:
                tick_h = 2.1
            elif eighth % 2 == 0:
                tick_h = 1.6
            else:
                tick_h = 1.1
            tx = x_start_mm + (eighth * 0.125) * MM_PER_INCH
            painter.drawLine(QPointF(tx, y_in_base), QPointF(tx, y_in_base - tick_h))
        painter.restore()

        # Ruler labels drawn under identity transform with clean gap from x_start + 50.8 mm.
        device = painter.device()
        label_w_mm = max(34.0, min(55.0, geom.paint_w_mm - 60.0 - (x_start_mm + 53.5) - 2.0))
        mm_rect = geom.rect_px(x_start_mm + 53.5, footer_top_mm + 2.4, label_w_mm, 4.4)
        mm_text = "0–50 mm"
        _draw_text_box(
            painter,
            mm_rect,
            mm_text,
            point_size=_fit_point_size(
                mm_text, 7.0, mm_rect.width(), bold=True, min_point_size=5.0, device=device
            ),
            color=QColor("#374151"),
            bold=True,
        )
        in_rect = geom.rect_px(x_start_mm + 53.5, footer_top_mm + 8.8, label_w_mm, 4.4)
        in_text = "0–2 in (50.8 mm)"
        _draw_text_box(
            painter,
            in_rect,
            in_text,
            point_size=_fit_point_size(
                in_text, 7.0, in_rect.width(), bold=True, min_point_size=5.0, device=device
            ),
            color=QColor("#374151"),
            bold=True,
        )

    def _paint_overview_page(
        self,
        painter: QPainter,
        geom: _PageGeometry,
        page_num: int,
        total_pages: int,
    ) -> None:
        """Paint Page 1: Job Overview metrics, warnings banner, and scaled design preview."""
        self._paint_chrome(
            painter,
            geom,
            subtitle="Job Overview",
            page_num=page_num,
            total_pages=total_pages,
        )

        w = geom.paint_w_mm
        cursor_y = HEADER_RESERVE_MM + 2.0

        # Logo & Title Strip (skip gracefully in tests without compiled rc_resources)
        logo = QPixmap(":/logo512.png")
        text_x = 0.0
        if not logo.isNull():
            logo_rect = geom.rect_px(0.0, cursor_y, 13.0, 13.0)
            painter.drawPixmap(logo_rect.toRect(), logo)
            text_x = 16.0

        _draw_text_box(
            painter,
            geom.rect_px(text_x, cursor_y, max(20.0, w - text_x), 7.5),
            self.options.project_title,
            point_size=13.0,
            color=QColor("#111827"),
            bold=True,
        )
        origin_label = (
            "Hoop Center" if self.options.origin_mode == "hoop_center" else "Design Center"
        )
        palette_label = "Brother PEC Snapped" if self.options.snap_to_pec else "Original RGB"
        subtitle = (
            f"Generated {self.data.generated_date_iso}  ·  {palette_label}"
            f"  ·  Origin: {origin_label}"
        )
        _draw_text_box(
            painter,
            geom.rect_px(text_x, cursor_y + 7.5, max(20.0, w - text_x), 5.5),
            subtitle,
            point_size=8.5,
            color=QColor("#4b5563"),
        )
        cursor_y += 15.5

        # 2-Column Summary Metrics Card
        card_h = 41.0
        card_rect = geom.rect_px(0.0, cursor_y, w, card_h)
        painter.setPen(QPen(QColor("#e5e7eb"), geom.pen_width_px(0.25)))
        painter.setBrush(QColor("#f9fafb"))
        painter.drawRoundedRect(card_rect, geom.x_px(2.0), geom.y_px(2.0))
        painter.drawLine(
            geom.pt_px(w * 0.5, cursor_y + 3.0),
            geom.pt_px(w * 0.5, cursor_y + card_h - 3.0),
        )

        hoop_w, hoop_h = self.data.resolved_plan.hoop_size_mm
        dw = self.data.design_width_mm
        dh = self.data.design_height_mm
        est = self.options.estimation

        left_rows = (
            (
                "Design Size",
                f"{dw:.1f} × {dh:.1f} mm ({dw / MM_PER_INCH:.2f} × {dh / MM_PER_INCH:.2f} in)",
            ),
            ("Hoop Size", f"{hoop_w:.0f} × {hoop_h:.0f} mm"),
            ("Unique Colors", f"{self.data.unique_color_count}"),
            ("Color Stops", f"{self.data.color_stop_count}"),
            ("Origin Reference", origin_label),
        )
        right_rows = (
            ("Total Stitches", f"{self.data.stats.total_stitches:,}"),
            (
                "Trims / Jumps",
                f"{self.data.stats.total_trims:,} trims · {self.data.stats.total_jumps:,} jumps",
            ),
            (
                "Est. Run Time",
                f"{format_duration_hms(self.data.total_duration_sec)} (@ {est.machine_spm} SPM)",
            ),
            (
                "Upper Thread",
                f"{self.data.total_upper_thread_m:.2f} m (×{est.upper_thread_factor:.1f})",
            ),
            (
                "Bobbin Thread",
                f"{self.data.total_bobbin_thread_m:.2f} m (×{est.bobbin_thread_factor:.1f})",
            ),
        )

        col_half = w * 0.5
        row_step = 7.2
        for idx, ((l_key, l_val), (r_key, r_val)) in enumerate(
            zip(left_rows, right_rows, strict=True)
        ):
            ry = cursor_y + 2.5 + idx * row_step
            _draw_text_box(
                painter,
                geom.rect_px(3.5, ry, 30.0, row_step),
                l_key,
                point_size=8.0,
                color=QColor("#6b7280"),
                bold=True,
            )
            _draw_text_box(
                painter,
                geom.rect_px(34.5, ry, max(10.0, col_half - 37.5), row_step),
                l_val,
                point_size=8.2,
                color=QColor("#111827"),
            )
            _draw_text_box(
                painter,
                geom.rect_px(col_half + 3.5, ry, 30.0, row_step),
                r_key,
                point_size=8.0,
                color=QColor("#6b7280"),
                bold=True,
            )
            _draw_text_box(
                painter,
                geom.rect_px(col_half + 34.5, ry, max(10.0, col_half - 37.5), row_step),
                r_val,
                point_size=8.2,
                color=QColor("#111827"),
            )
        cursor_y += card_h + 3.5

        # Optional Amber Warnings Box
        if self.data.warnings:
            shown_warnings = self.data.warnings[:4]
            warn_h = 7.0 + len(shown_warnings) * 5.0
            warn_rect = geom.rect_px(0.0, cursor_y, w, warn_h)
            painter.setPen(QPen(QColor("#f59e0b"), geom.pen_width_px(0.28)))
            painter.setBrush(QColor("#fffbeb"))
            painter.drawRoundedRect(warn_rect, geom.x_px(1.5), geom.y_px(1.5))
            _draw_text_box(
                painter,
                geom.rect_px(3.5, cursor_y + 1.2, max(10.0, w - 7.0), 4.8),
                "Warnings",
                point_size=8.0,
                color=QColor("#92400e"),
                bold=True,
            )
            for w_idx, msg in enumerate(shown_warnings):
                _draw_text_box(
                    painter,
                    geom.rect_px(3.5, cursor_y + 6.0 + w_idx * 5.0, max(10.0, w - 7.0), 4.8),
                    f"• {msg}",
                    point_size=7.6,
                    color=QColor("#78350f"),
                )
            cursor_y += warn_h + 3.5

        # Full Design Preview Frame
        footer_top = geom.paint_h_mm - FOOTER_RESERVE_MM
        avail_h = max(20.0, footer_top - 2.0 - cursor_y)
        preview_header_h = 6.5
        preview_box_y = cursor_y + preview_header_h
        preview_box_h = max(14.0, avail_h - preview_header_h)

        world_bounds = compute_template_bounds_mm(
            self.data,
            include_hoop=self.options.include_hoop_in_template,
            margin_mm=3.0,
        )
        span_x = max(1e-3, world_bounds[2] - world_bounds[0])
        span_y = max(1e-3, world_bounds[3] - world_bounds[1])
        inner_pad = 3.5
        inner_w = max(4.0, w - 2.0 * inner_pad)
        inner_h = max(4.0, preview_box_h - 2.0 * inner_pad)
        scale_factor = min(1.0, inner_w / span_x, inner_h / span_y)

        style_label = "Technical" if self._view_mode == ViewMode.TECHNICAL_STITCH else "Realistic"
        if abs(scale_factor - 1.0) < 1e-3:
            scale_badge = "Preview Scale: 100% (1:1)"
        else:
            scale_badge = f"Preview Scale: {max(1, round(scale_factor * 100.0))}% (Fit)"

        _draw_text_box(
            painter,
            geom.rect_px(0.0, cursor_y, max(20.0, w - 58.0), preview_header_h),
            f"Design Preview ({style_label})",
            point_size=9.0,
            color=QColor("#111827"),
            bold=True,
        )
        _draw_text_box(
            painter,
            geom.rect_px(max(0.0, w - 56.0), cursor_y, 56.0, preview_header_h),
            scale_badge,
            point_size=8.2,
            color=QColor("#374151"),
            bold=True,
            alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )

        frame_rect = geom.rect_px(0.0, preview_box_y, w, preview_box_h)
        painter.setPen(QPen(QColor("#d1d5db"), geom.pen_width_px(0.25)))
        painter.setBrush(QColor("#ffffff"))
        painter.drawRoundedRect(frame_rect, geom.x_px(1.5), geom.y_px(1.5))

        inner_rect_px = geom.rect_px(inner_pad, preview_box_y + inner_pad, inner_w, inner_h)
        hoop_x0, hoop_y0, hoop_x1, hoop_y1 = resolve_hoop_rect_mm(self.data)

        def _draw_preview(p: QPainter, eff_scale: float) -> None:
            if self.options.include_hoop_in_template:
                hoop_pen = QPen(
                    QColor("#9ca3af"),
                    max(0.18, 0.22 / max(scale_factor, 0.2)),
                    Qt.PenStyle.DashDotDotLine,
                )
                p.setPen(hoop_pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(QRectF(hoop_x0, hoop_y0, hoop_x1 - hoop_x0, hoop_y1 - hoop_y0))
            draw_color_blocks(
                p,
                self._all_blocks,
                self._view_mode,
                QColor("#ffffff"),
                eff_scale,
                show_jumps=self.options.show_jump_stitches,
                min_stroke_mm=_TEMPLATE_MIN_STROKE_MM,
                draw_penetration_dots=False,
            )

        _paint_mm_viewport(
            painter,
            inner_rect_px,
            world_bounds,
            geom.px_per_mm_x,
            geom.px_per_mm_y,
            scale_factor,
            _draw_preview,
        )

    def _paint_color_sequence_page(
        self,
        painter: QPainter,
        geom: _PageGeometry,
        page_num: int,
        total_pages: int,
        entries: Sequence[ReportBlockEntry],
        *,
        show_subheader: bool,
    ) -> None:
        """Paint one Ordered Color Sequence page with swatches, thumbnails, and notes."""
        self._paint_chrome(
            painter,
            geom,
            subtitle="Ordered Color Sequence",
            page_num=page_num,
            total_pages=total_pages,
        )

        w = geom.paint_w_mm
        cursor_y = HEADER_RESERVE_MM + 1.5

        if show_subheader:
            bar_rect = geom.rect_px(0.0, cursor_y, w, 12.5)
            painter.setPen(QPen(QColor("#e5e7eb"), geom.pen_width_px(0.22)))
            painter.setBrush(QColor("#f3f4f6"))
            painter.drawRoundedRect(bar_rect, geom.x_px(1.5), geom.y_px(1.5))

            left_summary = (
                f"{self.data.color_stop_count} Color Stops  ·  "
                f"{self.data.unique_color_count} Unique Colors  ·  "
                f"{self.data.stats.total_stitches:,} Stitches"
            )
            right_summary = (
                f"Est. {format_duration_hms(self.data.total_duration_sec)}  ·  "
                f"Upper {self.data.total_upper_thread_m:.2f} m"
            )
            _draw_text_box(
                painter,
                geom.rect_px(3.5, cursor_y, max(20.0, w - 74.0), 12.5),
                left_summary,
                point_size=8.8,
                color=QColor("#111827"),
                bold=True,
            )
            _draw_text_box(
                painter,
                geom.rect_px(max(0.0, w - 70.0), cursor_y, 66.5, 12.5),
                right_summary,
                point_size=8.2,
                color=QColor("#374151"),
                alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            )
            cursor_y += COLOR_SUBHEADER_HEIGHT_MM

        ghost_qimage = self._get_ghost_qimage()
        thumb_span_x = max(1e-3, self._thumb_world_bounds_mm[2] - self._thumb_world_bounds_mm[0])
        thumb_span_y = max(1e-3, self._thumb_world_bounds_mm[3] - self._thumb_world_bounds_mm[1])
        thumb_scale_factor = 18.0 / max(thumb_span_x, thumb_span_y)

        for idx, entry in enumerate(entries):
            row_y = cursor_y + idx * COLOR_ROW_HEIGHT_MM
            self._paint_color_row(
                painter,
                geom,
                row_y,
                entry,
                ghost_qimage,
                thumb_scale_factor,
            )

    def _paint_color_row(
        self,
        painter: QPainter,
        geom: _PageGeometry,
        row_y_mm: float,
        entry: ReportBlockEntry,
        ghost_qimage: QImage | None,
        thumb_scale_factor: float,
    ) -> None:
        """Paint a single Color Sequence stop card at ``row_y_mm``."""
        w = geom.paint_w_mm
        card_h = 22.0
        card_rect = geom.rect_px(0.0, row_y_mm, w, card_h)
        painter.setPen(QPen(QColor("#e5e7eb"), geom.pen_width_px(0.22)))
        painter.setBrush(QColor("#ffffff"))
        painter.drawRoundedRect(card_rect, geom.x_px(1.5), geom.y_px(1.5))

        # 1. Color Swatch (14 x 18 mm) with WCAG black/white #N label
        swatch_color = QColor(entry.block.color_hex)
        swatch_rect = geom.rect_px(2.0, row_y_mm + 2.0, 14.0, 18.0)
        painter.setPen(QPen(QColor("#9ca3af"), geom.pen_width_px(0.20)))
        painter.setBrush(swatch_color)
        painter.drawRoundedRect(swatch_rect, geom.x_px(1.0), geom.y_px(1.0))

        label_color = (
            QColor("#000000")
            if relative_luminance(swatch_color) > REL_LUM_THRESHOLD
            else QColor("#ffffff")
        )
        _draw_text_box(
            painter,
            swatch_rect,
            f"#{entry.stop_number}",
            point_size=9.5,
            color=label_color,
            bold=True,
            alignment=Qt.AlignmentFlag.AlignCenter,
            elide=False,
        )

        # 2. Isolated Block Thumbnail (18 x 18 mm) over cached ghost silhouette
        thumb_bg = QColor("#f9fafb")
        thumb_rect = geom.rect_px(18.0, row_y_mm + 2.0, 18.0, 18.0)
        painter.setPen(QPen(QColor("#d1d5db"), geom.pen_width_px(0.20)))
        painter.setBrush(thumb_bg)
        painter.drawRect(thumb_rect)

        if ghost_qimage is not None and not ghost_qimage.isNull():
            painter.save()
            painter.setOpacity(_GHOST_SILHOUETTE_OPACITY)
            painter.drawImage(thumb_rect, ghost_qimage)
            painter.restore()

        def _draw_isolated_block(p: QPainter, eff_scale: float) -> None:
            draw_color_blocks(
                p,
                [entry.block],
                self._view_mode,
                thumb_bg,
                eff_scale,
                show_jumps=self.options.show_jump_stitches,
                min_stroke_mm=_THUMB_MIN_STROKE_MM,
                draw_penetration_dots=False,
            )

        _paint_mm_viewport(
            painter,
            thumb_rect,
            self._thumb_world_bounds_mm,
            geom.px_per_mm_x,
            geom.px_per_mm_y,
            thumb_scale_factor,
            _draw_isolated_block,
        )

        # 3. Thread Info Column
        op_w = 34.0
        tel_w = 54.0
        info_x = 39.0
        right_reserved = op_w + tel_w + 4.0
        info_w = max(25.0, w - info_x - right_reserved)
        rgb = entry.block.thread.rgb

        _draw_text_box(
            painter,
            geom.rect_px(info_x, row_y_mm + 2.5, info_w, 6.0),
            entry.block.thread.name,
            point_size=8.8,
            color=QColor("#111827"),
            bold=True,
        )
        _draw_text_box(
            painter,
            geom.rect_px(info_x, row_y_mm + 8.5, info_w, 5.5),
            _format_thread_catalog_line(entry.block),
            point_size=7.8,
            color=QColor("#374151"),
        )
        _draw_text_box(
            painter,
            geom.rect_px(info_x, row_y_mm + 14.0, info_w, 5.5),
            f"{entry.block.color_hex.lower()}  ·  rgb({rgb[0]}, {rgb[1]}, {rgb[2]})",
            point_size=7.4,
            color=QColor("#6b7280"),
        )

        # 4. Telemetry Column
        tel_x = max(info_x + info_w + 2.0, w - op_w - tel_w - 2.0)
        _draw_text_box(
            painter,
            geom.rect_px(tel_x, row_y_mm + 2.2, tel_w, 5.2),
            f"{entry.stats.needle_stitches:,} stitches",
            point_size=8.2,
            color=QColor("#111827"),
            bold=True,
        )
        _draw_text_box(
            painter,
            geom.rect_px(tel_x, row_y_mm + 7.2, tel_w, 4.6),
            f"{entry.stats.trims} trims · {entry.stats.jumps} jumps",
            point_size=7.4,
            color=QColor("#374151"),
        )
        thread_len_text = (
            f"Upper {entry.estimated_upper_thread_m:.2f} m"
            f" · Bobbin {entry.estimated_bobbin_thread_m:.2f} m"
        )
        _draw_text_box(
            painter,
            geom.rect_px(tel_x, row_y_mm + 11.8, tel_w, 4.6),
            thread_len_text,
            point_size=7.3,
            color=QColor("#374151"),
        )
        _draw_text_box(
            painter,
            geom.rect_px(tel_x, row_y_mm + 16.4, tel_w, 4.6),
            f"Est. {format_duration_hms(entry.estimated_duration_sec)}",
            point_size=7.3,
            color=QColor("#4b5563"),
        )

        # 5. Operator Checkbox & Notes Column
        op_x = max(tel_x + tel_w + 2.0, w - op_w)
        box_rect = geom.rect_px(op_x, row_y_mm + 3.0, 4.0, 4.0)
        painter.setPen(QPen(QColor("#374151"), geom.pen_width_px(0.25)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(box_rect)
        _draw_text_box(
            painter,
            geom.rect_px(op_x + 5.5, row_y_mm + 2.5, max(8.0, op_w - 7.5), 5.0),
            "Done",
            point_size=8.0,
            color=QColor("#111827"),
            bold=True,
        )
        _draw_text_box(
            painter,
            geom.rect_px(op_x, row_y_mm + 8.5, max(8.0, op_w - 2.5), 4.0),
            "Notes:",
            point_size=6.8,
            color=QColor("#6b7280"),
        )
        line_pen = QPen(QColor("#9ca3af"), geom.pen_width_px(0.20))
        painter.setPen(line_pen)
        line_end_x = max(op_x + 4.0, w - 2.5)
        painter.drawLine(geom.pt_px(op_x, row_y_mm + 14.5), geom.pt_px(line_end_x, row_y_mm + 14.5))
        painter.drawLine(geom.pt_px(op_x, row_y_mm + 19.0), geom.pt_px(line_end_x, row_y_mm + 19.0))

    def _paint_template_page(
        self,
        painter: QPainter,
        geom: _PageGeometry,
        page_num: int,
        total_pages: int,
        tile: TemplateTile,
        overlap_mm: float,
    ) -> None:
        """Paint one true 1:1 physical-millimeter Placement Template tile page."""
        total_tiles = tile.total_rows * tile.total_cols
        if total_tiles > 1:
            subtitle = (
                f"Tile R{tile.row + 1}C{tile.col + 1} " f"of {tile.total_rows}x{tile.total_cols}"
            )
        else:
            subtitle = "1:1 Placement Template"

        self._paint_chrome(
            painter,
            geom,
            subtitle=subtitle,
            page_num=page_num,
            total_pages=total_pages,
            is_template=True,
            tile=tile,
            overlap_mm=overlap_mm,
        )

        usable_h_mm = geom.usable_h_mm
        target_rect_px = geom.rect_px(0.0, HEADER_RESERVE_MM, geom.paint_w_mm, usable_h_mm)
        hoop_x0, hoop_y0, hoop_x1, hoop_y1 = resolve_hoop_rect_mm(self.data)
        bounds_mm = self.data.stats.bounds_mm or (hoop_x0, hoop_y0, hoop_x1, hoop_y1)
        ox, oy = self.data.origin_mm

        # Compute crosshair span across design (and hoop if included) + origin point.
        ext_min_x = min(bounds_mm[0], ox)
        ext_min_y = min(bounds_mm[1], oy)
        ext_max_x = max(bounds_mm[2], ox)
        ext_max_y = max(bounds_mm[3], oy)
        if self.options.include_hoop_in_template:
            ext_min_x = min(ext_min_x, hoop_x0)
            ext_min_y = min(ext_min_y, hoop_y0)
            ext_max_x = max(ext_max_x, hoop_x1)
            ext_max_y = max(ext_max_y, hoop_y1)
        cross_pad = 3.0
        cross_x0 = ext_min_x - cross_pad
        cross_x1 = ext_max_x + cross_pad
        cross_y0 = ext_min_y - cross_pad
        cross_y1 = ext_max_y + cross_pad

        def _draw_template_world(p: QPainter, eff_scale: float) -> None:
            # 1. Optional Hoop Outline (underneath stitches)
            if self.options.include_hoop_in_template:
                p.setPen(QPen(QColor("#6b7280"), 0.25, Qt.PenStyle.DashDotDotLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(QRectF(hoop_x0, hoop_y0, hoop_x1 - hoop_x0, hoop_y1 - hoop_y0))

            # 2. Origin Registration Crosshairs + 10 mm Axis Ticks + TOP Arrow
            cross_pen = QPen(
                QColor("#4b5563"),
                0.20,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.FlatCap,
            )
            p.setPen(cross_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(cross_x0, oy), QPointF(cross_x1, oy))
            p.drawLine(QPointF(ox, cross_y0), QPointF(ox, cross_y1))
            p.drawEllipse(QPointF(ox, oy), 2.5, 2.5)

            # 10 mm tick marks along horizontal and vertical origin axes
            tick_step = 10.0
            tick_half = 1.0
            k = 1
            while ox + k * tick_step <= cross_x1:
                tx = ox + k * tick_step
                p.drawLine(QPointF(tx, oy - tick_half), QPointF(tx, oy + tick_half))
                k += 1
            k = 1
            while ox - k * tick_step >= cross_x0:
                tx = ox - k * tick_step
                p.drawLine(QPointF(tx, oy - tick_half), QPointF(tx, oy + tick_half))
                k += 1
            k = 1
            while oy + k * tick_step <= cross_y1:
                ty = oy + k * tick_step
                p.drawLine(QPointF(ox - tick_half, ty), QPointF(ox + tick_half, ty))
                k += 1
            k = 1
            while oy - k * tick_step >= cross_y0:
                ty = oy - k * tick_step
                p.drawLine(QPointF(ox - tick_half, ty), QPointF(ox + tick_half, ty))
                k += 1

            # Filled TOP arrowhead pointing along -Y in world coordinates
            arrow_tip = QPointF(ox, cross_y0)
            arrow_poly = QPolygonF(
                [
                    arrow_tip,
                    QPointF(ox - 1.5, cross_y0 + 3.0),
                    QPointF(ox + 1.5, cross_y0 + 3.0),
                ]
            )
            p.setBrush(QColor("#4b5563"))
            p.drawPolygon(arrow_poly)
            p.setBrush(Qt.BrushStyle.NoBrush)

            # 3. Design Dimension Callout Brackets (top & left of design bounding box)
            d_min_x, d_min_y, d_max_x, d_max_y = bounds_mm
            dim_pen = QPen(QColor("#6b7280"), 0.18, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap)
            p.setPen(dim_pen)
            top_bracket_y = d_min_y - 2.6
            p.drawLine(QPointF(d_min_x, top_bracket_y), QPointF(d_max_x, top_bracket_y))
            p.drawLine(QPointF(d_min_x, top_bracket_y - 0.9), QPointF(d_min_x, top_bracket_y + 0.9))
            p.drawLine(QPointF(d_max_x, top_bracket_y - 0.9), QPointF(d_max_x, top_bracket_y + 0.9))

            left_bracket_x = d_min_x - 2.6
            p.drawLine(QPointF(left_bracket_x, d_min_y), QPointF(left_bracket_x, d_max_y))
            p.drawLine(
                QPointF(left_bracket_x - 0.9, d_min_y), QPointF(left_bracket_x + 0.9, d_min_y)
            )
            p.drawLine(
                QPointF(left_bracket_x - 0.9, d_max_y), QPointF(left_bracket_x + 0.9, d_max_y)
            )

            # 4. Multi-Page Overlap Seam Lines & Corner L-Shaped Crop Marks
            if total_tiles > 1:
                _draw_tile_crop_and_overlap_marks(p, tile, overlap_mm)

            # 5. Design stitches at exact 1:1 physical mm (drawn on top of guides)
            draw_color_blocks(
                p,
                self._all_blocks,
                self._view_mode,
                QColor("#ffffff"),
                eff_scale,
                show_jumps=self.options.show_jump_stitches,
                min_stroke_mm=_TEMPLATE_MIN_STROKE_MM,
                draw_penetration_dots=False,
                clip_rect_mm=tile.world_rect_mm,
            )

        _paint_mm_viewport(
            painter,
            target_rect_px,
            tile.world_rect_mm,
            geom.px_per_mm_x,
            geom.px_per_mm_y,
            1.0,
            _draw_template_world,
            rotate_90_cw=tile.rotated_90,
        )

        # Draw world-anchored text labels ("TOP", W x H mm) under identity-scale transforms.
        self._paint_template_labels(
            painter,
            geom,
            target_rect_px,
            tile,
            bounds_mm,
            (ox, cross_y0),
            overlap_mm=overlap_mm,
        )

    def _paint_template_labels(
        self,
        painter: QPainter,
        geom: _PageGeometry,
        target_rect_px: QRectF,
        tile: TemplateTile,
        bounds_mm: tuple[float, float, float, float],
        top_arrow_mm: tuple[float, float],
        *,
        overlap_mm: float = 0.0,
    ) -> None:
        """Draw identity-scale labels for the TOP compass and design dimension callouts."""
        transform = _build_mm_viewport_transform(
            target_rect_px,
            tile.world_rect_mm,
            geom.px_per_mm_x,
            geom.px_per_mm_y,
            1.0,
            rotate_90_cw=tile.rotated_90,
        )

        painter.save()
        painter.setClipRect(target_rect_px)

        def _draw_pill_label(
            world_pt: tuple[float, float],
            label_text: str,
            *,
            min_width_mm: float = 0.0,
            color: str = "#374151",
            angle_deg: float = 0.0,
        ) -> None:
            wx, wy = world_pt
            if not _tile_owns_world_point(tile, wx, wy, overlap_mm):
                return
            center_px = transform.map(QPointF(wx, wy))
            if not target_rect_px.contains(center_px):
                return
            font = _make_font(7.2, bold=True)
            device = painter.device()
            metrics = QFontMetricsF(font, device) if device is not None else QFontMetricsF(font)
            is_vertical = abs(angle_deg) == 90.0
            length_scale = geom.px_per_mm_y if is_vertical else geom.px_per_mm_x
            thickness_scale = geom.px_per_mm_x if is_vertical else geom.px_per_mm_y

            box_w = max(
                min_width_mm * length_scale,
                metrics.horizontalAdvance(label_text) + 2.4 * length_scale,
            )
            box_h = 3.8 * thickness_scale
            corner_r_x = 0.8 * length_scale
            corner_r_y = 0.8 * thickness_scale

            # Clamp center_px inside target_rect_px so seam-adjacent pills never clip at tile edges.
            page_half_w = 0.5 * (box_h if is_vertical else box_w)
            page_half_h = 0.5 * (box_w if is_vertical else box_h)
            pad_x = 0.5 * geom.px_per_mm_x
            pad_y = 0.5 * geom.px_per_mm_y
            min_cx = target_rect_px.left() + page_half_w + pad_x
            max_cx = target_rect_px.right() - page_half_w - pad_x
            min_cy = target_rect_px.top() + page_half_h + pad_y
            max_cy = target_rect_px.bottom() - page_half_h - pad_y
            clamped_x = (
                min(max(center_px.x(), min_cx), max_cx)
                if min_cx <= max_cx
                else target_rect_px.center().x()
            )
            clamped_y = (
                min(max(center_px.y(), min_cy), max_cy)
                if min_cy <= max_cy
                else target_rect_px.center().y()
            )
            center_px = QPointF(clamped_x, clamped_y)

            painter.save()
            painter.translate(center_px)
            if angle_deg != 0.0:
                painter.rotate(angle_deg)
            local_rect = QRectF(-0.5 * box_w, -0.5 * box_h, box_w, box_h)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 220))
            painter.drawRoundedRect(local_rect, corner_r_x, corner_r_y)
            painter.restore()

            unrotated_rect = QRectF(
                center_px.x() - 0.5 * box_w,
                center_px.y() - 0.5 * box_h,
                box_w,
                box_h,
            )
            _draw_text_box(
                painter,
                unrotated_rect,
                label_text,
                point_size=7.2,
                color=QColor(color),
                bold=True,
                alignment=Qt.AlignmentFlag.AlignCenter,
                elide=False,
                rotation_deg=angle_deg,
            )

        # TOP compass label placed cleanly beside the arrowhead tip (flip to left side
        # when origin sits near the tile's right edge).
        top_world = (top_arrow_mm[0] + 16.0, top_arrow_mm[1] + 1.4)
        if not _tile_owns_world_point(tile, top_world[0], top_world[1], overlap_mm):
            alt_world = (top_arrow_mm[0] - 16.0, top_arrow_mm[1] + 1.4)
            if _tile_owns_world_point(tile, alt_world[0], alt_world[1], overlap_mm):
                top_world = alt_world
        top_label = "TOP →" if tile.rotated_90 else "↑ TOP"
        _draw_pill_label(top_world, top_label, min_width_mm=12.0, color="#1f2937")

        # Design dimension callout pills centered along top and left brackets
        # (inside 5.0 mm margin).
        d_min_x, d_min_y, d_max_x, d_max_y = bounds_mm
        width_world = (0.5 * (d_min_x + d_max_x), d_min_y - 2.6)
        height_world = (d_min_x - 2.6, 0.5 * (d_min_y + d_max_y))
        # Rotate label angles by -90 deg when the tile rotates 90 deg CW so text aligns with edges.
        width_angle = -90.0 if tile.rotated_90 else 0.0
        height_angle = 0.0 if tile.rotated_90 else -90.0
        _draw_pill_label(
            width_world,
            f"{self.data.design_width_mm:.1f} mm",
            angle_deg=width_angle,
        )
        _draw_pill_label(
            height_world,
            f"{self.data.design_height_mm:.1f} mm",
            angle_deg=height_angle,
        )

        painter.restore()


def export_report_pdf(
    filepath: str | os.PathLike[str],
    data: EmbroideryReportData,
    options: ReportOptions,
) -> Path:
    """Atomically write a 300 DPI vector PDF embroidery report to ``filepath``.

    Validates ``filepath`` for the ``.pdf`` extension and path safety. Writes
    via ``QPdfWriter`` into a sibling temporary file, preserves permissions, and
    atomically replaces ``filepath`` via ``os.replace``.

    Args:
        filepath: Destination ``.pdf`` output file path.
        data: Built ``EmbroideryReportData`` payload.
        options: Report layout and rendering options.

    Returns:
        Resolved ``Path`` written on success.

    Raises:
        EmbroideryExportError: If path validation fails, ``QPdfWriter`` painter
            initialization fails, or an OS I/O error occurs.
    """
    out_path, _ext = validate_output_path(filepath, allowed_extensions=frozenset({"pdf"}))
    layout = build_page_layout(options.paper_size, options.orientation)

    try:
        with atomic_temp_output(out_path, suffix=".pdf") as tmp_path:
            qfile = QFile(tmp_path)
            if not qfile.open(QIODevice.OpenModeFlag.WriteOnly):
                raise OSError(qfile.errorString() or "Failed to open temporary PDF file")
            writer: QPdfWriter | None = None
            try:
                writer = QPdfWriter(qfile)
                # Set resolution and page layout before QPainter.begin() locks the PDF stream.
                writer.setResolution(int(DEFAULT_DPI))
                writer.setPageLayout(layout)
                if options.project_title:
                    writer.setTitle(options.project_title)
                writer.setCreator("Pixem")

                renderer = EmbroideryReportRenderer(data, options)
                renderer.render(writer)
            finally:
                # Release writer and close qfile before atomic_temp_output replaces or unlinks it.
                writer = None
                qfile.close()
    except EmbroideryExportError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise EmbroideryExportError(f"Failed to export PDF report '{out_path}': {exc}") from exc

    return out_path
