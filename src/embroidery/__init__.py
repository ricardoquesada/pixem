# Pixem
# Copyright 2025 - Ricardo Quesada

"""Standalone pixel-art machine-embroidery domain package.

Provides pure-Python, Qt-free stitch models, rigid transforms, running and fill
generators, Brother PEC thread matching, two-tier planning, and lazy ``pystitch``
machine-format export.
"""

from .exporter import SUPPORTED_MACHINE_FORMATS, EmbroideryExporter, resolve_origin_mm
from .fills import SUPPORTED_FILL_METHODS, generate_rect_stitches
from .model import (
    DEFAULT_FILL_PARAMS,
    PES_MAX_COLOR_CHANGES,
    PES_MAX_COLOR_STOPS,
    PES_MAX_ENCODER_COLOR_STOPS,
    ColorBlock,
    ColorBlockStats,
    EmbroideryExportError,
    EmptyStitchPlanError,
    FillParams,
    LocalStitchRun,
    PixelRect,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchRun,
    StitchStats,
    ThreadSpec,
    TooManyColorChangesError,
    collect_stitch_plan_warnings,
    compute_block_stats,
    format_hoop_exceeded_warning,
    format_pes_color_warning,
)
from .planner import DEFAULT_MIN_JUMP_MM, LocalLayerPlan, StitchPlanner
from .report import (
    PAPER_SIZES_MM,
    EmbroideryReportData,
    ReportBlockEntry,
    ReportEstimationConfig,
    ReportOptions,
    TemplateTile,
    build_report_data,
    compute_color_sequence_page_ranges,
    compute_template_bounds_mm,
    compute_template_tiles,
    format_duration_hms,
    resolve_hoop_rect_mm,
)
from .running import (
    clip_line_to_rect,
    generate_lock_stitches,
    subdivide_running_path,
    subdivide_segment,
    walk_rect_perimeter,
)
from .threads import BROTHER_PEC_THREADS, ThreadMatcher, hex_to_rgb, normalize_hex_color
from .transform import LayerTransform

__all__ = [
    "BROTHER_PEC_THREADS",
    "DEFAULT_FILL_PARAMS",
    "DEFAULT_MIN_JUMP_MM",
    "PAPER_SIZES_MM",
    "PES_MAX_COLOR_CHANGES",
    "PES_MAX_COLOR_STOPS",
    "PES_MAX_ENCODER_COLOR_STOPS",
    "SUPPORTED_FILL_METHODS",
    "SUPPORTED_MACHINE_FORMATS",
    "ColorBlock",
    "ColorBlockStats",
    "EmbroideryExportError",
    "EmbroideryExporter",
    "EmbroideryReportData",
    "EmptyStitchPlanError",
    "FillParams",
    "LayerTransform",
    "LocalLayerPlan",
    "LocalStitchRun",
    "PixelRect",
    "ReportBlockEntry",
    "ReportEstimationConfig",
    "ReportOptions",
    "Stitch",
    "StitchCommand",
    "StitchPlan",
    "StitchPlanner",
    "StitchRun",
    "StitchStats",
    "TemplateTile",
    "ThreadMatcher",
    "ThreadSpec",
    "TooManyColorChangesError",
    "build_report_data",
    "clip_line_to_rect",
    "collect_stitch_plan_warnings",
    "compute_block_stats",
    "compute_color_sequence_page_ranges",
    "compute_template_bounds_mm",
    "compute_template_tiles",
    "format_duration_hms",
    "format_hoop_exceeded_warning",
    "format_pes_color_warning",
    "generate_lock_stitches",
    "generate_rect_stitches",
    "hex_to_rgb",
    "normalize_hex_color",
    "resolve_hoop_rect_mm",
    "resolve_origin_mm",
    "subdivide_running_path",
    "subdivide_segment",
    "walk_rect_perimeter",
]
