# Pixem
# Copyright 2026 - Ricardo Quesada
"""Hit-testing and telemetry inspection for rendered embroidery stitches."""

from __future__ import annotations

import math
from dataclasses import dataclass

from embroidery.model import Stitch, StitchCommand, StitchPlan, ThreadSpec
from embroidery.threads import format_thread_catalog

_GRID_CELL_SIZE_MM = 2.0
_MAX_QUERY_GRID_CELLS = 256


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
        thread_catalog: Formatted manufacturer catalog label, or empty if unset.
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
    thread_catalog: str = ""


def _resolve_thread_catalog_label(thread: ThreadSpec) -> str:
    """Return a non-empty formatted catalog string when ``catalog_number`` is present."""
    if not (thread.catalog_number or "").strip():
        return ""
    return format_thread_catalog(thread)


@dataclass(frozen=True, slots=True)
class _IndexedSegment:
    ax: float
    ay: float
    bx: float
    by: float
    min_x: float
    min_y: float
    max_x: float
    max_y: float
    stitch_index: int
    color_index: int
    thread_name: str
    thread_catalog: str
    color_hex: str
    layer_uuid: str | None
    partition_uuid: str | None
    length_mm: float
    is_underlay: bool


@dataclass(frozen=True, slots=True)
class _IndexedRunStart:
    x_mm: float
    y_mm: float
    first_index: int
    last_index: int
    color_index: int
    thread_name: str
    thread_catalog: str
    color_hex: str
    layer_uuid: str | None
    partition_uuid: str | None
    is_underlay: bool


class _StitchSpatialIndex:
    """Uniform 2 mm spatial hash index for O(1) hover stitch inspection."""

    __slots__ = (
        "bounds_mm",
        "run_starts",
        "seg_cells",
        "segments",
        "start_cells",
        "total_stitches",
    )

    def __init__(self, plan: StitchPlan):
        self.segments: list[_IndexedSegment] = []
        self.run_starts: list[_IndexedRunStart] = []
        self.seg_cells: dict[tuple[int, int], list[int]] = {}
        self.start_cells: dict[tuple[int, int], list[int]] = {}

        total_stitches = sum(block.needle_stitch_count for block in plan.blocks)
        self.total_stitches = total_stitches

        min_x = math.inf
        min_y = math.inf
        max_x = -math.inf
        max_y = -math.inf

        global_idx = 0
        color_idx = 0
        inv_cell = 1.0 / _GRID_CELL_SIZE_MM

        for block in plan.blocks:
            if block.needle_stitch_count <= 0:
                continue
            color_idx += 1
            thread_name = block.thread.name or block.color_hex.upper()
            thread_catalog = _resolve_thread_catalog_label(block.thread)
            b_bounds = block.bounds_mm
            if b_bounds is not None:
                min_x = min(min_x, b_bounds[0])
                min_y = min(min_y, b_bounds[1])
                max_x = max(max_x, b_bounds[2])
                max_y = max(max_y, b_bounds[3])

            for run in block.runs:
                prev_stitch: Stitch | None = None
                first_stitch: Stitch | None = None
                first_idx = 0
                last_idx = 0

                for stitch in run.stitches:
                    if stitch.command != StitchCommand.STITCH:
                        prev_stitch = None
                        continue
                    global_idx += 1
                    if first_stitch is None:
                        first_stitch = stitch
                        first_idx = global_idx
                    last_idx = global_idx

                    if prev_stitch is not None:
                        ax, ay = prev_stitch.x_mm, prev_stitch.y_mm
                        bx, by = stitch.x_mm, stitch.y_mm
                        seg_min_x = min(ax, bx)
                        seg_max_x = max(bx, ax)
                        seg_min_y = min(ay, by)
                        seg_max_y = max(by, ay)
                        seg_id = len(self.segments)
                        self.segments.append(
                            _IndexedSegment(
                                ax=ax,
                                ay=ay,
                                bx=bx,
                                by=by,
                                min_x=seg_min_x,
                                min_y=seg_min_y,
                                max_x=seg_max_x,
                                max_y=seg_max_y,
                                stitch_index=global_idx,
                                color_index=color_idx,
                                thread_name=thread_name,
                                thread_catalog=thread_catalog,
                                color_hex=block.color_hex,
                                layer_uuid=block.layer_uuid,
                                partition_uuid=run.partition_uuid,
                                length_mm=math.hypot(bx - ax, by - ay),
                                is_underlay=run.is_underlay,
                            )
                        )
                        gx0 = math.floor(seg_min_x * inv_cell)
                        gx1 = math.floor(seg_max_x * inv_cell)
                        gy0 = math.floor(seg_min_y * inv_cell)
                        gy1 = math.floor(seg_max_y * inv_cell)
                        for gx in range(gx0, gx1 + 1):
                            for gy in range(gy0, gy1 + 1):
                                self.seg_cells.setdefault((gx, gy), []).append(seg_id)
                    prev_stitch = stitch

                if first_stitch is not None:
                    start_id = len(self.run_starts)
                    self.run_starts.append(
                        _IndexedRunStart(
                            x_mm=first_stitch.x_mm,
                            y_mm=first_stitch.y_mm,
                            first_index=first_idx,
                            last_index=last_idx,
                            color_index=color_idx,
                            thread_name=thread_name,
                            thread_catalog=thread_catalog,
                            color_hex=block.color_hex,
                            layer_uuid=block.layer_uuid,
                            partition_uuid=run.partition_uuid,
                            is_underlay=run.is_underlay,
                        )
                    )
                    cell = (
                        math.floor(first_stitch.x_mm * inv_cell),
                        math.floor(first_stitch.y_mm * inv_cell),
                    )
                    self.start_cells.setdefault(cell, []).append(start_id)

        self.bounds_mm: tuple[float, float, float, float] | None = (
            (min_x, min_y, max_x, max_y) if total_stitches > 0 else None
        )


def _get_or_build_spatial_index(plan: StitchPlan) -> _StitchSpatialIndex | None:
    total_stitches = sum(block.needle_stitch_count for block in plan.blocks)
    if total_stitches <= 0:
        return None
    sig = (len(plan.blocks), total_stitches)
    cached = plan._spatial_index
    if isinstance(cached, _StitchSpatialIndex) and plan._spatial_index_sig == sig:
        return cached
    index = _StitchSpatialIndex(plan)
    plan._spatial_index = index
    plan._spatial_index_sig = sig
    return index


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


def _inspect_indexed_grid(
    index: _StitchSpatialIndex,
    x_mm: float,
    y_mm: float,
    max_distance_mm: float,
    effective_limit: int,
    cell_bounds: tuple[int, int, int, int],
) -> StitchInspectionResult | None:
    gx0, gx1, gy0, gy1 = cell_bounds

    seen_segs: set[int] = set()
    seen_starts: set[int] = set()
    seg_cells = index.seg_cells
    start_cells = index.start_cells
    for gx in range(gx0, gx1 + 1):
        for gy in range(gy0, gy1 + 1):
            cell = (gx, gy)
            cell_segs = seg_cells.get(cell)
            if cell_segs is not None:
                seen_segs.update(cell_segs)
            cell_starts = start_cells.get(cell)
            if cell_starts is not None:
                seen_starts.update(cell_starts)

    # Evaluate candidates in ascending stitch_index order so tie-breaks match
    # sequential scan order.
    hits: list[tuple[int, float, StitchInspectionResult]] = []
    segments = index.segments
    total_stitches = index.total_stitches

    for seg_id in seen_segs:
        seg = segments[seg_id]
        if seg.stitch_index > effective_limit:
            continue
        if (
            x_mm < seg.min_x - max_distance_mm
            or x_mm > seg.max_x + max_distance_mm
            or y_mm < seg.min_y - max_distance_mm
            or y_mm > seg.max_y + max_distance_mm
        ):
            continue
        dist = _point_to_segment_distance(x_mm, y_mm, seg.ax, seg.ay, seg.bx, seg.by)
        if dist <= max_distance_mm:
            hits.append(
                (
                    seg.stitch_index,
                    dist,
                    StitchInspectionResult(
                        stitch_index=seg.stitch_index,
                        total_stitches=total_stitches,
                        color_index=seg.color_index,
                        thread_name=seg.thread_name,
                        color_hex=seg.color_hex,
                        layer_uuid=seg.layer_uuid,
                        partition_uuid=seg.partition_uuid,
                        length_mm=seg.length_mm,
                        is_underlay=seg.is_underlay,
                        distance_mm=dist,
                        thread_catalog=seg.thread_catalog,
                    ),
                )
            )

    run_starts = index.run_starts
    for start_id in seen_starts:
        rs = run_starts[start_id]
        if rs.first_index > effective_limit:
            continue
        if min(rs.last_index, effective_limit) != rs.first_index:
            continue
        dist = math.hypot(x_mm - rs.x_mm, y_mm - rs.y_mm)
        if dist <= max_distance_mm:
            hits.append(
                (
                    rs.first_index,
                    dist,
                    StitchInspectionResult(
                        stitch_index=rs.first_index,
                        total_stitches=total_stitches,
                        color_index=rs.color_index,
                        thread_name=rs.thread_name,
                        color_hex=rs.color_hex,
                        layer_uuid=rs.layer_uuid,
                        partition_uuid=rs.partition_uuid,
                        length_mm=0.0,
                        is_underlay=rs.is_underlay,
                        distance_mm=dist,
                        thread_catalog=rs.thread_catalog,
                    ),
                )
            )

    if not hits:
        return None

    hits.sort(key=lambda item: item[0])
    best: StitchInspectionResult | None = None
    for _idx, dist, res in hits:
        if best is None or dist <= best.distance_mm + 1e-6:
            best = res
    return best


def _inspect_block_aabb_fallback(
    plan: StitchPlan,
    x_mm: float,
    y_mm: float,
    max_distance_mm: float,
    max_stitches: int | None,
    total_stitches: int,
) -> StitchInspectionResult | None:
    best: StitchInspectionResult | None = None
    global_idx = 0
    color_idx = 0

    for block in plan.blocks:
        blk_count = block.needle_stitch_count
        if blk_count <= 0:
            continue
        color_idx += 1
        if max_stitches is not None and global_idx >= max_stitches:
            break
        b_bounds = block.bounds_mm
        if (
            b_bounds is not None
            and (max_stitches is None or global_idx + blk_count <= max_stitches)
            and (
                x_mm < b_bounds[0] - max_distance_mm
                or x_mm > b_bounds[2] + max_distance_mm
                or y_mm < b_bounds[1] - max_distance_mm
                or y_mm > b_bounds[3] + max_distance_mm
            )
        ):
            global_idx += blk_count
            continue

        thread_name = block.thread.name or block.color_hex.upper()
        thread_catalog = _resolve_thread_catalog_label(block.thread)
        for run in block.runs:
            prev_stitch: Stitch | None = None
            first_stitch: Stitch | None = None
            run_stitch_count = 0
            run_start_idx = global_idx
            hit_limit = False

            for stitch in run.stitches:
                if stitch.command != StitchCommand.STITCH:
                    prev_stitch = None
                    continue
                if max_stitches is not None and global_idx >= max_stitches:
                    hit_limit = True
                    break

                run_stitch_count += 1
                global_idx += 1
                if prev_stitch is None:
                    first_stitch = stitch
                    prev_stitch = stitch
                    continue

                min_x = min(prev_stitch.x_mm, stitch.x_mm) - max_distance_mm
                max_x = max(prev_stitch.x_mm, stitch.x_mm) + max_distance_mm
                if x_mm < min_x or x_mm > max_x:
                    prev_stitch = stitch
                    continue
                min_y = min(prev_stitch.y_mm, stitch.y_mm) - max_distance_mm
                max_y = max(prev_stitch.y_mm, stitch.y_mm) + max_distance_mm
                if y_mm < min_y or y_mm > max_y:
                    prev_stitch = stitch
                    continue

                dist = _point_to_segment_distance(
                    x_mm, y_mm, prev_stitch.x_mm, prev_stitch.y_mm, stitch.x_mm, stitch.y_mm
                )
                if dist <= max_distance_mm and (best is None or dist <= best.distance_mm + 1e-6):
                    best = StitchInspectionResult(
                        stitch_index=global_idx,
                        total_stitches=total_stitches,
                        color_index=color_idx,
                        thread_name=thread_name,
                        color_hex=block.color_hex,
                        layer_uuid=block.layer_uuid,
                        partition_uuid=run.partition_uuid,
                        length_mm=math.hypot(
                            stitch.x_mm - prev_stitch.x_mm, stitch.y_mm - prev_stitch.y_mm
                        ),
                        is_underlay=run.is_underlay,
                        distance_mm=dist,
                        thread_catalog=thread_catalog,
                    )
                prev_stitch = stitch

            if run_stitch_count == 1 and first_stitch is not None:
                dist = math.hypot(x_mm - first_stitch.x_mm, y_mm - first_stitch.y_mm)
                if dist <= max_distance_mm and (best is None or dist <= best.distance_mm + 1e-6):
                    best = StitchInspectionResult(
                        stitch_index=run_start_idx + 1,
                        total_stitches=total_stitches,
                        color_index=color_idx,
                        thread_name=thread_name,
                        color_hex=block.color_hex,
                        layer_uuid=block.layer_uuid,
                        partition_uuid=run.partition_uuid,
                        length_mm=0.0,
                        is_underlay=run.is_underlay,
                        distance_mm=dist,
                        thread_catalog=thread_catalog,
                    )

            if hit_limit:
                return best

    return best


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

    index = _get_or_build_spatial_index(plan)
    if index is None:
        return None

    if index.bounds_mm is not None and (
        x_mm < index.bounds_mm[0] - max_distance_mm
        or x_mm > index.bounds_mm[2] + max_distance_mm
        or y_mm < index.bounds_mm[1] - max_distance_mm
        or y_mm > index.bounds_mm[3] + max_distance_mm
    ):
        return None

    effective_limit = (
        index.total_stitches if max_stitches is None else min(max_stitches, index.total_stitches)
    )
    inv_cell = 1.0 / _GRID_CELL_SIZE_MM
    gx0 = math.floor((x_mm - max_distance_mm) * inv_cell)
    gx1 = math.floor((x_mm + max_distance_mm) * inv_cell)
    gy0 = math.floor((y_mm - max_distance_mm) * inv_cell)
    gy1 = math.floor((y_mm + max_distance_mm) * inv_cell)
    if (gx1 - gx0 + 1) * (gy1 - gy0 + 1) <= _MAX_QUERY_GRID_CELLS:
        return _inspect_indexed_grid(
            index, x_mm, y_mm, max_distance_mm, effective_limit, (gx0, gx1, gy0, gy1)
        )

    return _inspect_block_aabb_fallback(
        plan, x_mm, y_mm, max_distance_mm, max_stitches, index.total_stitches
    )
