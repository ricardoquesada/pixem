# Pixem
# Copyright 2025 - Ricardo Quesada

"""Standalone pixel-art machine-embroidery domain package.

Provides pure-Python, Qt-free stitch models, rigid transforms, running and fill
generators, Brother PEC thread matching, two-tier planning, and lazy ``pystitch``
machine-format export.
"""

from .exporter import SUPPORTED_MACHINE_FORMATS, EmbroideryExporter
from .fills import SUPPORTED_FILL_METHODS, generate_rect_stitches
from .model import (
    PES_MAX_COLOR_CHANGES,
    PES_MAX_COLOR_STOPS,
    PES_MAX_ENCODER_COLOR_STOPS,
    ColorBlock,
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
    format_hoop_exceeded_warning,
    format_pes_color_warning,
)
from .planner import LocalLayerPlan, StitchPlanner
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
    "PES_MAX_COLOR_CHANGES",
    "PES_MAX_COLOR_STOPS",
    "PES_MAX_ENCODER_COLOR_STOPS",
    "SUPPORTED_FILL_METHODS",
    "SUPPORTED_MACHINE_FORMATS",
    "ColorBlock",
    "EmbroideryExportError",
    "EmbroideryExporter",
    "EmptyStitchPlanError",
    "FillParams",
    "LayerTransform",
    "LocalLayerPlan",
    "LocalStitchRun",
    "PixelRect",
    "Stitch",
    "StitchCommand",
    "StitchPlan",
    "StitchPlanner",
    "StitchRun",
    "StitchStats",
    "ThreadMatcher",
    "ThreadSpec",
    "TooManyColorChangesError",
    "clip_line_to_rect",
    "collect_stitch_plan_warnings",
    "format_hoop_exceeded_warning",
    "format_pes_color_warning",
    "generate_lock_stitches",
    "generate_rect_stitches",
    "hex_to_rgb",
    "normalize_hex_color",
    "subdivide_running_path",
    "subdivide_segment",
    "walk_rect_perimeter",
]
