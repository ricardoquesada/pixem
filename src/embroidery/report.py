# Pixem
# Copyright 2025 - Ricardo Quesada

"""Pure-Python, Qt-free embroidery operator report data, estimation, and tiling model.

Assembles coalesced color-stop telemetry, thread consumption and runtime
estimates, pagination slices, and exact 1:1 physical placement tile geometry
without importing any GUI or Qt dependencies.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType

from .exporter import VALID_ORIGIN_MODES, EmbroideryExporter, resolve_origin_mm
from .model import (
    ColorBlock,
    ColorBlockStats,
    EmptyStitchPlanError,
    StitchPlan,
    StitchStats,
    collect_stitch_plan_warnings,
    compute_block_stats,
)
from .threads import has_thread_palette, normalize_hex_color

PAPER_SIZES_MM: Mapping[str, tuple[float, float]] = MappingProxyType(
    {
        "letter": (215.9, 279.4),
        "a4": (210.0, 297.0),
    }
)

VALID_PAPER_SIZES: frozenset[str] = frozenset(PAPER_SIZES_MM)
VALID_ORIENTATIONS: frozenset[str] = frozenset(("portrait", "landscape"))
VALID_RENDER_STYLES: frozenset[str] = frozenset(("realistic", "technical"))

_TILE_EPS_MM: float = 1e-6


@dataclass(frozen=True, slots=True)
class ReportEstimationConfig:
    """Machine-speed and thread-consumption multipliers for report telemetry.

    Uses an Ink/Stitch-aligned 700 SPM baseline for shop-floor reports instead
    of ``StitchPlan.default_spm`` (400 SPM).

    Attributes:
        machine_spm: Nominal machine speed in stitches per minute.
        trim_seconds: Estimated seconds added per thread trim operation.
        color_change_seconds: Estimated seconds added per thread color stop change.
        setup_seconds: Fixed job setup/hooping overhead in seconds.
        upper_thread_factor: Ratio of consumed upper needle thread to sewn stitch length.
        bobbin_thread_factor: Ratio of consumed bobbin thread to sewn stitch length.
    """

    machine_spm: int = 700
    trim_seconds: float = 10.0
    color_change_seconds: float = 10.0
    setup_seconds: float = 0.0
    upper_thread_factor: float = 2.0
    bobbin_thread_factor: float = 1.0


@dataclass(frozen=True, slots=True)
class ReportOptions:
    """Configuration options controlling report generation, layout, and rendering.

    Attributes:
        project_title: Display title printed in page headers and job overview.
        paper_size: Target paper standard (``"letter"`` or ``"a4"``).
        orientation: Page orientation (``"portrait"`` or ``"landscape"``).
        include_overview: Whether to render the Job Overview page.
        include_color_sequence: Whether to render Ordered Color Sequence pages.
        include_scale_template: Whether to render 1:1 Placement Template pages.
        render_style: Stitch shading style (``"realistic"`` or ``"technical"``).
        show_jump_stitches: Whether dashed jump lines appear in stitch previews.
        show_ghost_silhouette: Whether Color Sequence thumbnails include a faint
            full-design ghost silhouette behind the isolated block.
        include_hoop_in_template: Whether 1:1 template tiles include the hoop box.
        auto_rotate_template: Whether 1:1 tiling may rotate 90 deg CW to reduce pages.
        tile_overlap_mm: Seam overlap in millimeters between adjacent template tiles.
        origin_mode: Machine origin reference (``"design_center"`` or ``"hoop_center"``).
        snap_to_pec: Whether to snap project colors to the active thread palette.
        thread_palette: Optional thread palette identifier overriding the
            default matcher, or None to use existing block threads / exporter default.
        estimation: Machine speed, duration, and thread multipliers.
    """

    project_title: str = "Pixem Design"
    paper_size: str = "letter"
    orientation: str = "portrait"
    include_overview: bool = True
    include_color_sequence: bool = True
    include_scale_template: bool = True
    render_style: str = "realistic"
    show_jump_stitches: bool = False
    show_ghost_silhouette: bool = True
    include_hoop_in_template: bool = True
    auto_rotate_template: bool = True
    tile_overlap_mm: float = 10.0
    origin_mode: str = "design_center"
    snap_to_pec: bool = False
    thread_palette: str | None = None
    estimation: ReportEstimationConfig = field(default_factory=ReportEstimationConfig)


@dataclass(frozen=True, slots=True)
class ReportBlockEntry:
    """Resolved telemetry and estimation metrics for one color stop in the report.

    Attributes:
        stop_number: 1-based color stop index in the coalesced stitch sequence.
        block: Coalesced ``ColorBlock`` rendered for this stop.
        stats: Per-block stitch, trim, jump, thread-length, and bounds metrics.
        estimated_upper_thread_m: Estimated upper thread consumed in meters.
        estimated_bobbin_thread_m: Estimated bobbin thread consumed in meters.
        estimated_duration_sec: Estimated run duration for this block in seconds.
    """

    stop_number: int
    block: ColorBlock
    stats: ColorBlockStats
    estimated_upper_thread_m: float
    estimated_bobbin_thread_m: float
    estimated_duration_sec: float


@dataclass(frozen=True, slots=True)
class TemplateTile:
    """Single 1:1 physical placement page tile covering a world-millimeter region.

    Attributes:
        row: 0-based grid row index.
        col: 0-based grid column index.
        total_rows: Total grid rows across the tiled template.
        total_cols: Total grid columns across the tiled template.
        world_rect_mm: Unrotated world-coordinate bounds ``(x0, y0, x1, y1)`` in mm.
        rotated_90: True when the tile content is rotated 90 deg CW on the page.
    """

    row: int
    col: int
    total_rows: int
    total_cols: int
    world_rect_mm: tuple[float, float, float, float]
    rotated_90: bool


@dataclass(frozen=True, slots=True)
class EmbroideryReportData:
    """Complete immutable report payload shared across preview, printing, and PDF export.

    Attributes:
        resolved_plan: Effective ``StitchPlan`` after optional PEC palette snapping.
        stats: Aggregate ``StitchStats`` for ``resolved_plan``.
        warnings: Deduplicated non-blocking planning and capacity warnings.
        blocks: Ordered per-stop ``ReportBlockEntry`` list across coalesced blocks.
        unique_color_count: Count of distinct normalized ``#rrggbb`` colors used.
        color_stop_count: Total coalesced color stops (``len(blocks)``).
        design_width_mm: Overall design bounding width in millimeters.
        design_height_mm: Overall design bounding height in millimeters.
        origin_mm: World-coordinate origin ``(ox, oy)`` matching machine export.
        total_upper_thread_m: Sum of upper thread consumption across all stops in meters.
        total_bobbin_thread_m: Sum of bobbin thread consumption across all stops in meters.
        total_duration_sec: Total estimated job duration in seconds.
        generated_date_iso: Report generation date in ``YYYY-MM-DD`` format.
    """

    resolved_plan: StitchPlan
    stats: StitchStats
    warnings: list[str]
    blocks: list[ReportBlockEntry]
    unique_color_count: int
    color_stop_count: int
    design_width_mm: float
    design_height_mm: float
    origin_mm: tuple[float, float]
    total_upper_thread_m: float
    total_bobbin_thread_m: float
    total_duration_sec: float
    generated_date_iso: str


def _validate_report_options(options: ReportOptions) -> None:
    """Validate report option enums explicitly before assembling report data."""
    if options.paper_size not in VALID_PAPER_SIZES:
        raise ValueError(
            f"Invalid paper_size {options.paper_size!r}; "
            f"expected one of {sorted(VALID_PAPER_SIZES)}."
        )
    if options.orientation not in VALID_ORIENTATIONS:
        raise ValueError(
            f"Invalid orientation {options.orientation!r}; "
            f"expected one of {sorted(VALID_ORIENTATIONS)}."
        )
    if options.origin_mode not in VALID_ORIGIN_MODES:
        raise ValueError(
            f"Invalid origin_mode {options.origin_mode!r}; "
            f"expected one of {sorted(VALID_ORIGIN_MODES)}."
        )
    if options.render_style not in VALID_RENDER_STYLES:
        raise ValueError(
            f"Invalid render_style {options.render_style!r}; "
            f"expected one of {sorted(VALID_RENDER_STYLES)}."
        )
    if options.thread_palette is not None and not has_thread_palette(options.thread_palette):
        raise ValueError(f"Invalid thread_palette {options.thread_palette!r}.")


def _safe_normalized_hex(color_hex: str) -> str:
    """Normalize a hex color string, falling back to stripped lowercase if non-standard."""
    try:
        return normalize_hex_color(color_hex)
    except ValueError:
        return color_hex.strip().lower()


def build_report_data(
    plan: StitchPlan,
    options: ReportOptions,
    exporter: EmbroideryExporter | None = None,
    generated_date_iso: str | None = None,
) -> EmbroideryReportData:
    """Assemble an immutable ``EmbroideryReportData`` payload from ``plan`` and ``options``.

    Resolves optional Brother PEC palette snapping via ``EmbroideryExporter``.
    Coalesces consecutive same-color blocks and computes per-stop and aggregate
    thread and duration estimates.

    Args:
        plan: Source digitized ``StitchPlan`` in world millimeters.
        options: Report layout, palette, origin, and estimation options.
        exporter: Optional ``EmbroideryExporter`` instance for custom
            ``ThreadMatcher`` injection in tests.
        generated_date_iso: Optional ``YYYY-MM-DD`` date string override.

    Returns:
        Populated ``EmbroideryReportData`` ready for rendering or tiling.

    Raises:
        ValueError: If any option enum (``paper_size``, ``orientation``,
            ``origin_mode``, ``render_style``) is invalid.
        EmptyStitchPlanError: If the resolved stitch plan has zero needle stitches.
    """
    _validate_report_options(options)

    active_exporter = exporter if exporter is not None else EmbroideryExporter()
    resolved_plan = active_exporter.resolve_export_plan(
        plan,
        snap_to_pec=options.snap_to_pec,
        thread_palette=options.thread_palette,
    )

    stats = resolved_plan.compute_stats()
    if stats.total_stitches <= 0 or stats.bounds_mm is None:
        raise EmptyStitchPlanError("Cannot generate a report for a stitch plan with zero stitches.")

    # resolve_export_plan(..., snap_to_pec=False) returns plan uncoalesced, so always coalesce here.
    coalesced_blocks = resolved_plan.coalesced_export_blocks()
    if not coalesced_blocks:
        raise EmptyStitchPlanError("Cannot generate a report for a stitch plan with zero stitches.")

    est = options.estimation
    spm = max(1, int(est.machine_spm))
    trim_sec = max(0.0, float(est.trim_seconds))
    color_change_sec = max(0.0, float(est.color_change_seconds))
    setup_sec = max(0.0, float(est.setup_seconds))
    upper_factor = max(0.0, float(est.upper_thread_factor))
    bobbin_factor = max(0.0, float(est.bobbin_thread_factor))

    entries: list[ReportBlockEntry] = []
    unique_colors: set[str] = set()
    total_upper_m = 0.0
    total_bobbin_m = 0.0
    blocks_duration_sec = 0.0

    for stop_number, block in enumerate(coalesced_blocks, start=1):
        b_stats = compute_block_stats(block)
        length_m = b_stats.thread_length_mm / 1000.0
        upper_m = length_m * upper_factor
        bobbin_m = length_m * bobbin_factor
        duration_sec = (b_stats.needle_stitches / spm) * 60.0 + b_stats.trims * trim_sec

        entries.append(
            ReportBlockEntry(
                stop_number=stop_number,
                block=block,
                stats=b_stats,
                estimated_upper_thread_m=upper_m,
                estimated_bobbin_thread_m=bobbin_m,
                estimated_duration_sec=duration_sec,
            )
        )
        unique_colors.add(_safe_normalized_hex(block.color_hex))
        total_upper_m += upper_m
        total_bobbin_m += bobbin_m
        blocks_duration_sec += duration_sec

    color_changes = max(0, len(entries) - 1)
    total_duration_sec = blocks_duration_sec + color_changes * color_change_sec + setup_sec

    min_x, min_y, max_x, max_y = stats.bounds_mm
    design_width_mm = max(0.0, max_x - min_x)
    design_height_mm = max(0.0, max_y - min_y)
    origin_mm = resolve_origin_mm(resolved_plan, options.origin_mode, stats.bounds_mm)
    warnings = collect_stitch_plan_warnings(resolved_plan, stats=stats)
    date_iso = generated_date_iso if generated_date_iso is not None else date.today().isoformat()

    return EmbroideryReportData(
        resolved_plan=resolved_plan,
        stats=stats,
        warnings=warnings,
        blocks=entries,
        unique_color_count=len(unique_colors),
        color_stop_count=len(entries),
        design_width_mm=design_width_mm,
        design_height_mm=design_height_mm,
        origin_mm=origin_mm,
        total_upper_thread_m=total_upper_m,
        total_bobbin_thread_m=total_bobbin_m,
        total_duration_sec=total_duration_sec,
        generated_date_iso=date_iso,
    )


def resolve_hoop_rect_mm(data: EmbroideryReportData) -> tuple[float, float, float, float]:
    """Return the physical hoop bounds ``(x0, y0, x1, y1)`` centered on ``data.origin_mm``.

    In ``"hoop_center"`` mode, ``origin_mm`` is ``(hoop_w / 2, hoop_h / 2)``, so the
    returned rectangle matches the canvas hoop ``(0.0, 0.0, hoop_w, hoop_h)``.
    In ``"design_center"`` mode, ``origin_mm`` is the design bounding-box center,
    so the hoop centers symmetrically around the design, matching machine alignment.
    """
    hoop_w, hoop_h = data.resolved_plan.hoop_size_mm
    ox, oy = data.origin_mm
    half_w = 0.5 * hoop_w
    half_h = 0.5 * hoop_h
    return (ox - half_w, oy - half_h, ox + half_w, oy + half_h)


def compute_template_bounds_mm(
    data: EmbroideryReportData,
    include_hoop: bool,
    margin_mm: float = 5.0,
    *,
    include_origin: bool = False,
) -> tuple[float, float, float, float]:
    """Compute padded world-millimeter bounds for the 1:1 placement template.

    Args:
        data: Built ``EmbroideryReportData`` payload.
        include_hoop: When True, union the design bounds with
            ``resolve_hoop_rect_mm(data)``.
        margin_mm: Padding added symmetrically around all four edges in millimeters.
        include_origin: When True, union ``data.origin_mm`` into the bounds so
            registration crosshairs and ``↑ TOP`` markers remain unclipped when
            ``include_hoop`` is False.

    Returns:
        Tuple ``(min_x, min_y, max_x, max_y)`` in world millimeters.
    """
    hoop_x0, hoop_y0, hoop_x1, hoop_y1 = resolve_hoop_rect_mm(data)
    if data.stats.bounds_mm is not None:
        min_x, min_y, max_x, max_y = data.stats.bounds_mm
    else:
        min_x, min_y, max_x, max_y = hoop_x0, hoop_y0, hoop_x1, hoop_y1

    if include_hoop:
        min_x = min(min_x, hoop_x0)
        min_y = min(min_y, hoop_y0)
        max_x = max(max_x, hoop_x1)
        max_y = max(max_y, hoop_y1)

    if include_origin:
        ox, oy = data.origin_mm
        min_x = min(min_x, ox)
        min_y = min(min_y, oy)
        max_x = max(max_x, ox)
        max_y = max(max_y, oy)

    pad = max(0.0, float(margin_mm))
    return (min_x - pad, min_y - pad, max_x + pad, max_y + pad)


def _grid_count(span_mm: float, tile_span_mm: float, overlap_mm: float) -> int:
    """Return number of tiles along one axis with floating-point boundary epsilon."""
    # Add _TILE_EPS_MM so exact-fit designs never spill onto an extra blank tile.
    if span_mm <= tile_span_mm + _TILE_EPS_MM:
        return 1
    step = tile_span_mm - overlap_mm
    return 1 + math.ceil(max(0.0, span_mm - tile_span_mm - _TILE_EPS_MM) / step)


def compute_template_tiles(
    content_bounds_mm: tuple[float, float, float, float],
    usable_size_mm: tuple[float, float],
    overlap_mm: float = 10.0,
    auto_rotate: bool = True,
) -> Sequence[TemplateTile]:
    """Partition ``content_bounds_mm`` into 1:1 scale ``TemplateTile`` pages.

    Compares unrotated and 90-degree-CW layouts and selects rotation only when
    it strictly reduces page count. Centers the full assembled tile grid
    (single-tile and multi-tile alike) symmetrically around ``content_bounds_mm``,
    stepping multi-tile grids by ``tile_span - effective_overlap``.

    Args:
        content_bounds_mm: Target content bounds ``(min_x, min_y, max_x, max_y)`` in mm.
        usable_size_mm: Printable usable area ``(usable_w_mm, usable_h_mm)`` on the page.
        overlap_mm: Requested seam overlap between adjacent tiles in mm.
        auto_rotate: Whether 90 deg CW rotation can run to reduce tile count.

    Returns:
        Row-major list of ``TemplateTile`` descriptors covering ``content_bounds_mm``.
    """
    min_x, min_y, max_x, max_y = content_bounds_mm
    content_w = max(0.0, max_x - min_x)
    content_h = max(0.0, max_y - min_y)

    usable_w = max(1.0, float(usable_size_mm[0]))
    usable_h = max(1.0, float(usable_size_mm[1]))
    # Clamp overlap to 40% of the narrower axis so tile strides remain strictly positive.
    effective_overlap = min(max(0.0, float(overlap_mm)), 0.4 * min(usable_w, usable_h))

    unrot_cols = _grid_count(content_w, usable_w, effective_overlap)
    unrot_rows = _grid_count(content_h, usable_h, effective_overlap)

    # Rotating 90 deg CW maps world +X onto page +Y (usable_h) and world +Y onto page -X (usable_w).
    rot_cols = _grid_count(content_w, usable_h, effective_overlap)
    rot_rows = _grid_count(content_h, usable_w, effective_overlap)

    # Use strict < so page-count ties keep the unrotated orientation.
    rotated_90 = bool(auto_rotate and (rot_cols * rot_rows) < (unrot_cols * unrot_rows))
    if rotated_90:
        total_cols, total_rows = rot_cols, rot_rows
        tile_w_mm, tile_h_mm = usable_h, usable_w
    else:
        total_cols, total_rows = unrot_cols, unrot_rows
        tile_w_mm, tile_h_mm = usable_w, usable_h

    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)
    step_world_x = tile_w_mm - effective_overlap
    step_world_y = tile_h_mm - effective_overlap
    grid_w_mm = tile_w_mm + (total_cols - 1) * step_world_x
    grid_h_mm = tile_h_mm + (total_rows - 1) * step_world_y
    start_x = cx - 0.5 * grid_w_mm
    start_y = cy - 0.5 * grid_h_mm

    tiles: list[TemplateTile] = []
    for r in range(total_rows):
        y0 = start_y + r * step_world_y
        y1 = y0 + tile_h_mm
        for c in range(total_cols):
            x0 = start_x + c * step_world_x
            x1 = x0 + tile_w_mm
            tiles.append(
                TemplateTile(
                    row=r,
                    col=c,
                    total_rows=total_rows,
                    total_cols=total_cols,
                    world_rect_mm=(x0, y0, x1, y1),
                    rotated_90=rotated_90,
                )
            )
    return tiles


def compute_color_sequence_page_ranges(
    total_blocks: int,
    first_page_capacity: int,
    continuation_capacity: int,
) -> Sequence[tuple[int, int]]:
    """Compute ``(start_idx, end_idx)`` block slice ranges across Color Sequence pages.

    Args:
        total_blocks: Total number of color stop entries to paginate.
        first_page_capacity: Maximum rows rendered on the first Color Sequence page.
        continuation_capacity: Maximum rows rendered on subsequent pages.

    Returns:
        List of ``(start_idx, end_idx)`` half-open index ranges (empty when
        ``total_blocks <= 0``).
    """
    if total_blocks <= 0:
        return []

    first_cap = max(1, int(first_page_capacity))
    cont_cap = max(1, int(continuation_capacity))

    ranges: list[tuple[int, int]] = []
    end = min(total_blocks, first_cap)
    ranges.append((0, end))

    cursor = end
    while cursor < total_blocks:
        next_end = min(total_blocks, cursor + cont_cap)
        ranges.append((cursor, next_end))
        cursor = next_end
    return ranges


def format_duration_hms(seconds: float) -> str:
    """Format a duration in seconds as ``HH:MM:SS``.

    Args:
        seconds: Duration in seconds (clamped to zero if negative or non-finite).

    Returns:
        Formatted string such as ``"00:04:18"`` or ``"100:00:00"``.
    """
    if not math.isfinite(seconds) or seconds <= 0.0:
        return "00:00:00"
    total_sec = round(seconds)
    hours, rem = divmod(total_sec, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"
