# Pixem
# Copyright 2026 - Ricardo Quesada

"""Hidden-overlap suppression across stacked pixel-art layers.

Suppresses lower-layer stitches that lie completely beneath higher-Z opaque
pixels while keeping a configurable tuck-under bleed margin (default ``0.5 mm``)
around each upper layer's outer silhouette so garment fabric never peeks through.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from .model import ColorBlock, Stitch, StitchCommand, StitchRun
from .running import generate_lock_stitches
from .transform import LayerTransform

__all__ = [
    "DEFAULT_OVERLAP_BLEED_MM",
    "OVERLAP_CELL_MM",
    "build_layer_shrunk_coverage",
    "suppress_hidden_overlaps",
]

DEFAULT_OVERLAP_BLEED_MM: float = 0.5
OVERLAP_CELL_MM: float = 0.25


def _rasterize_quad_cells(
    corners: tuple[tuple[float, float], ...],
    cell_mm: float,
    out_cells: set[tuple[int, int]],
) -> None:
    """Marks every ``cell_mm`` grid cell whose center lies inside convex ``corners``."""
    xs = [p[0] for p in corners]
    ys = [p[1] for p in corners]
    gx0 = math.floor(min(xs) / cell_mm)
    gx1 = math.floor(max(xs) / cell_mm)
    gy0 = math.floor(min(ys) / cell_mm)
    gy1 = math.floor(max(ys) / cell_mm)

    edges = [(corners[i], corners[(i + 1) % 4]) for i in range(4)]

    for gy in range(gy0, gy1 + 1):
        cy = (gy + 0.5) * cell_mm
        for gx in range(gx0, gx1 + 1):
            cx = (gx + 0.5) * cell_mm
            pos_sign = 0
            neg_sign = 0
            inside = True
            for (ax, ay), (bx, by) in edges:
                cross = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
                if cross > 1e-9:
                    pos_sign += 1
                elif cross < -1e-9:
                    neg_sign += 1
                if pos_sign and neg_sign:
                    inside = False
                    break
            if inside:
                out_cells.add((gx, gy))


def build_layer_shrunk_coverage(
    opaque_coords: set[tuple[int, int]],
    transform: LayerTransform,
    pixel_size_mm: tuple[float, float],
    *,
    bleed_mm: float = DEFAULT_OVERLAP_BLEED_MM,
    cell_mm: float = OVERLAP_CELL_MM,
) -> set[tuple[int, int]]:
    """Builds a ``cell_mm`` world occupancy mask of a layer shrunk by ``bleed_mm``.

    Only outer silhouette edges (bordering a transparent pixel) are inset by
    ``bleed_mm``; shared edges between adjacent opaque pixels stay flush so no
    false seam slits appear inside solid regions.

    Args:
        opaque_coords: Set of integer ``(x, y)`` pixel coordinates in the layer.
        transform: Rigid ``LayerTransform`` mapping layer-local mm to world mm.
        pixel_size_mm: Physical ``(width_mm, height_mm)`` of one pixel cell.
        bleed_mm: Inward margin preserved for tuck-under overlap (mm).
        cell_mm: Spatial mask cell size in millimeters.

    Returns:
        Set of covered ``(gx, gy)`` world grid indices.
    """
    covered: set[tuple[int, int]] = set()
    if not opaque_coords:
        return covered

    px_w, px_h = float(pixel_size_mm[0]), float(pixel_size_mm[1])
    if px_w <= 0.0 or px_h <= 0.0:
        return covered
    bleed = max(0.0, float(bleed_mm))

    for col, row in opaque_coords:
        x0 = col * px_w
        y0 = row * px_h
        x1 = (col + 1) * px_w
        y1 = (row + 1) * px_h

        if (col - 1, row) not in opaque_coords:
            x0 += bleed
        if (col + 1, row) not in opaque_coords:
            x1 -= bleed
        if (col, row - 1) not in opaque_coords:
            y0 += bleed
        if (col, row + 1) not in opaque_coords:
            y1 -= bleed

        if x1 <= x0 + 1e-6 or y1 <= y0 + 1e-6:
            continue

        corners = (
            transform.local_to_world(x0, y0),
            transform.local_to_world(x1, y0),
            transform.local_to_world(x1, y1),
            transform.local_to_world(x0, y1),
        )
        _rasterize_quad_cells(corners, cell_mm, covered)

    return covered


def _point_covered(
    x_mm: float,
    y_mm: float,
    covered_cells: set[tuple[int, int]],
    cell_mm: float,
) -> bool:
    return (math.floor(x_mm / cell_mm), math.floor(y_mm / cell_mm)) in covered_cells


_MIN_SUBRUN_STITCHES = 3
_BRIDGE_GAP_MAX_MM = 2.5


def _filter_run_against_coverage(
    run: StitchRun,
    covered_cells: set[tuple[int, int]],
    cell_mm: float,
) -> list[StitchRun]:
    """Splits ``run`` into visible sub-runs by omitting stitches inside ``covered_cells``.

    Drops degenerate micro-fragments (``< 3`` stitches) and bridges tiny covered
    notches (``<= 2.5 mm``) without emitting trim/lock knots along bleed borders.
    Longer cuts split cleanly with non-duplicate tie-off and tie-in lock stitches.
    """
    raw_segments: list[tuple[list[Stitch], bool, bool]] = []
    active: list[Stitch] = []
    cut_before = False
    skipped_any = False

    for stitch in run.stitches:
        if stitch.command != StitchCommand.STITCH:
            if active:
                active.append(stitch)
            continue

        if _point_covered(stitch.x_mm, stitch.y_mm, covered_cells, cell_mm):
            if active:
                raw_segments.append((active, cut_before, True))
                active = []
            cut_before = True
            skipped_any = True
            continue

        active.append(stitch)

    if active:
        raw_segments.append((active, cut_before, False))

    if not skipped_any:
        return [run]

    # Discard tiny border stubs that would only create trim/lock clutter.
    kept: list[tuple[list[Stitch], bool, bool]] = []
    for seg, had_start_cut, had_end_cut in raw_segments:
        needle_count = sum(1 for st in seg if st.command == StitchCommand.STITCH)
        if needle_count < _MIN_SUBRUN_STITCHES:
            continue
        if kept:
            prev_seg, prev_start_cut, _prev_end_cut = kept[-1]
            prev_end = prev_seg[-1]
            next_start = seg[0]
            gap_mm = math.hypot(next_start.x_mm - prev_end.x_mm, next_start.y_mm - prev_end.y_mm)
            if gap_mm <= _BRIDGE_GAP_MAX_MM:
                prev_seg.extend(seg)
                kept[-1] = (prev_seg, prev_start_cut, had_end_cut)
                continue
        kept.append((seg, had_start_cut, had_end_cut))

    sub_runs: list[StitchRun] = []
    for idx, (seg, had_start_cut, had_end_cut) in enumerate(kept):
        stitches = list(seg)
        if had_start_cut and len(stitches) >= 2:
            locks = generate_lock_stitches(
                (stitches[0].x_mm, stitches[0].y_mm),
                (stitches[1].x_mm, stitches[1].y_mm),
                (2.0, 2.0),
                is_tie_in=True,
            )
            if len(locks) >= 2:
                # Omit trailing duplicate anchor since stitches[0] is already at anchor.
                stitches = [
                    *(Stitch(lx, ly, StitchCommand.STITCH) for lx, ly in locks[:-1]),
                    *stitches,
                ]
        if had_end_cut and len(stitches) >= 2:
            # Step inward toward stitches[-2] so tie-off stays outside the covered region.
            locks = generate_lock_stitches(
                (stitches[-1].x_mm, stitches[-1].y_mm),
                (stitches[-2].x_mm, stitches[-2].y_mm),
                (2.0, 2.0),
                is_tie_in=True,
            )
            if len(locks) >= 2:
                # Omit leading duplicate anchor since stitches[-1] is already at anchor.
                stitches.extend(Stitch(lx, ly, StitchCommand.STITCH) for lx, ly in locks[1:])

        sub_runs.append(
            StitchRun(
                stitches=stitches,
                trim_before=run.trim_before if idx == 0 else True,
                is_underlay=run.is_underlay,
                partition_uuid=run.partition_uuid,
            )
        )

    return sub_runs


def suppress_hidden_overlaps(
    blocks: Sequence[ColorBlock],
    layer_order: Sequence[str],
    layer_coverages: dict[str, set[tuple[int, int]]],
    *,
    cell_mm: float = OVERLAP_CELL_MM,
) -> list[ColorBlock]:
    """Filters ``blocks`` to remove stitches hidden beneath any later layer.

    Args:
        blocks: Ordered ``ColorBlock`` sequence from ``StitchPlanner``.
        layer_order: Ordered layer UUIDs from bottom (sewn first) to top (sewn last).
        layer_coverages: Mapping ``layer_uuid -> shrunk world coverage cells``.
        cell_mm: Grid resolution used when building ``layer_coverages``.

    Returns:
        New list of ``ColorBlock`` instances with covered lower-layer stitches removed.
    """
    if len(layer_order) < 2:
        return list(blocks)

    # Precompute union of shrunk coverage of all layers strictly above each layer.
    above_coverage: dict[str, set[tuple[int, int]]] = {}
    running_union: set[tuple[int, int]] = set()
    for layer_uuid in reversed(layer_order):
        if running_union:
            above_coverage[layer_uuid] = set(running_union)
        layer_cells = layer_coverages.get(layer_uuid)
        if layer_cells:
            running_union.update(layer_cells)

    if not above_coverage:
        return list(blocks)

    filtered_blocks: list[ColorBlock] = []
    for block in blocks:
        if block.is_basting or block.layer_uuid is None:
            filtered_blocks.append(block)
            continue
        occluders = above_coverage.get(block.layer_uuid)
        if not occluders:
            filtered_blocks.append(block)
            continue

        new_runs: list[StitchRun] = []
        for run in block.runs:
            new_runs.extend(_filter_run_against_coverage(run, occluders, cell_mm))

        if new_runs:
            filtered_blocks.append(
                ColorBlock(
                    color_hex=block.color_hex,
                    thread=block.thread,
                    runs=new_runs,
                    layer_uuid=block.layer_uuid,
                    partition_uuids=block.partition_uuids,
                    jump_threshold_mm=block.jump_threshold_mm,
                    is_basting=block.is_basting,
                    stop_after=block.stop_after,
                )
            )
    return filtered_blocks
