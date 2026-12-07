# Pixem
# Copyright 2026 - Ricardo Quesada
"""Hit-testing and telemetry inspection for rendered embroidery stitches."""

from __future__ import annotations

import math
from dataclasses import dataclass

from embroidery.model import StitchCommand, StitchPlan


@dataclass(frozen=True, slots=True)
class StitchInspectionResult:
    """Telemetry metadata for a hovered stitch segment.

    Attributes:
        stitch_index: 1-based global needle penetration index.
        total_stitches: Total needle penetrations in the inspected plan.
        color_index: 1-based active color block index.
        thread_name: Thread color display label.
        color_hex: Thread hex color string.
        layer_uuid: Owning layer UUID, or None if unassigned.
        partition_uuid: Owning partition UUID, or None if unassigned.
        length_mm: Physical stitch segment length in millimeters.
        is_underlay: True when the hovered stitch belongs to structural underlay.
        distance_mm: Distance from the pointer to the hovered stitch in mm.
    """

    stitch_index: int
    total_stitches: int
    color_index: int
    thread_name: str
    color_hex: str
    layer_uuid: str | None
    partition_uuid: str | None
    length_mm: float
    is_underlay: bool
    distance_mm: float


def _point_to_segment_distance(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> float:
    """Return Euclidean distance from point ``(px, py)`` to segment ``AB``."""
    dx = bx - ax
    dy = by - ay
    len_sq = dx * dx + dy * dy
    if len_sq <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len_sq))
    proj_x = ax + t * dx
    proj_y = ay + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def inspect_stitch_at(
    plan: StitchPlan | None,
    x_mm: float,
    y_mm: float,
    max_distance_mm: float,
    max_stitches: int | None = None,
) -> StitchInspectionResult | None:
    """Find the closest visible stitch segment to ``(x_mm, y_mm)`` within ``max_distance_mm``.

    Breaks distance ties in favor of later-drawn stitches since they render on top.

    Args:
        plan: Assembled ``StitchPlan`` to inspect, or None when no plan exists.
        x_mm: World X coordinate in millimeters.
        y_mm: World Y coordinate in millimeters.
        max_distance_mm: Maximum hit radius in millimeters.
        max_stitches: Optional stitch cutoff during simulator playback, or
            None to inspect all stitches.

    Returns:
        Matching ``StitchInspectionResult``, or ``None`` when no stitch is within range.
    """
    if (
        plan is None
        or not math.isfinite(x_mm)
        or not math.isfinite(y_mm)
        or not math.isfinite(max_distance_mm)
        or max_distance_mm <= 0.0
    ):
        return None

    if max_stitches is not None and max_stitches <= 0:
        return None

    total_stitches = sum(block.needle_stitch_count for block in plan.blocks)
    if total_stitches <= 0:
        return None

    best: StitchInspectionResult | None = None
    global_idx = 0
    color_idx = 0

    for block in plan.blocks:
        if block.needle_stitch_count <= 0:
            continue
        color_idx += 1
        thread_name = block.thread.name or block.color_hex.upper()

        for run in block.runs:
            stitch_pts = [s for s in run.stitches if s.command == StitchCommand.STITCH]
            if not stitch_pts:
                continue

            if max_stitches is not None:
                remaining = max_stitches - global_idx
                if remaining <= 0:
                    return best
                if len(stitch_pts) > remaining:
                    stitch_pts = stitch_pts[:remaining]

            if len(stitch_pts) == 1:
                s0 = stitch_pts[0]
                dist = math.hypot(x_mm - s0.x_mm, y_mm - s0.y_mm)
                if dist <= max_distance_mm and (best is None or dist <= best.distance_mm + 1e-6):
                    best = StitchInspectionResult(
                        stitch_index=global_idx + 1,
                        total_stitches=total_stitches,
                        color_index=color_idx,
                        thread_name=thread_name,
                        color_hex=block.color_hex,
                        layer_uuid=block.layer_uuid,
                        partition_uuid=run.partition_uuid,
                        length_mm=0.0,
                        is_underlay=run.is_underlay,
                        distance_mm=dist,
                    )
                global_idx += 1
                continue

            for idx in range(1, len(stitch_pts)):
                s0 = stitch_pts[idx - 1]
                s1 = stitch_pts[idx]
                min_x = min(s0.x_mm, s1.x_mm) - max_distance_mm
                max_x = max(s0.x_mm, s1.x_mm) + max_distance_mm
                if x_mm < min_x or x_mm > max_x:
                    continue
                min_y = min(s0.y_mm, s1.y_mm) - max_distance_mm
                max_y = max(s0.y_mm, s1.y_mm) + max_distance_mm
                if y_mm < min_y or y_mm > max_y:
                    continue

                dist = _point_to_segment_distance(x_mm, y_mm, s0.x_mm, s0.y_mm, s1.x_mm, s1.y_mm)
                if dist <= max_distance_mm and (best is None or dist <= best.distance_mm + 1e-6):
                    best = StitchInspectionResult(
                        stitch_index=global_idx + idx + 1,
                        total_stitches=total_stitches,
                        color_index=color_idx,
                        thread_name=thread_name,
                        color_hex=block.color_hex,
                        layer_uuid=block.layer_uuid,
                        partition_uuid=run.partition_uuid,
                        length_mm=math.hypot(s1.x_mm - s0.x_mm, s1.y_mm - s0.y_mm),
                        is_underlay=run.is_underlay,
                        distance_mm=dist,
                    )

            global_idx += len(stitch_pts)

    return best
