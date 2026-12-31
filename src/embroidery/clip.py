# Pixem
# Copyright 2026 - Ricardo Quesada

"""Rectangle stitch-plan clipping for ``File -> Export Test Area...``."""

from __future__ import annotations

import math

from .model import ColorBlock, Stitch, StitchCommand, StitchPlan, StitchRun
from .running import clip_line_to_rect, generate_lock_stitches

__all__ = ["clip_stitch_plan_to_rect"]

_POINT_EPS_MM: float = 1e-4


def _dist_mm(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _append_locked_subrun(
    out_runs: list[StitchRun],
    points: list[tuple[float, float]],
    *,
    trim_before: bool,
    is_underlay: bool,
    partition_uuid: str | None,
    was_clipped_start: bool,
    was_clipped_end: bool,
) -> None:
    """Commits a clipped polyline segment as a ``StitchRun`` with clean locks."""
    if len(points) < 2:
        return

    stitches: list[Stitch] = []
    if was_clipped_start:
        locks = generate_lock_stitches(points[0], points[1], (2.0, 2.0), is_tie_in=True)
        stitches.extend(Stitch(lx, ly, StitchCommand.STITCH) for lx, ly in locks)
    stitches.extend(Stitch(px, py, StitchCommand.STITCH) for px, py in points)
    if was_clipped_end:
        # Step inward toward points[-2] so lock stitches stay strictly inside the crop box.
        locks = generate_lock_stitches(points[-1], points[-2], (2.0, 2.0), is_tie_in=True)
        stitches.extend(Stitch(lx, ly, StitchCommand.STITCH) for lx, ly in locks)

    out_runs.append(
        StitchRun(
            stitches=stitches,
            trim_before=trim_before,
            is_underlay=is_underlay,
            partition_uuid=partition_uuid,
        )
    )


def clip_stitch_plan_to_rect(
    plan: StitchPlan,
    rect_mm: tuple[float, float, float, float],
) -> StitchPlan:
    """Clips ``plan`` stitches to ``rect_mm = (x0, y0, x1, y1)`` for test sew-outs.

    Non-basting stitch segments crossing ``rect_mm`` are clipped analytically
    via Liang-Barsky; exiting and re-entering the box starts a new trimmed
    sub-run with tie-off and tie-in lock stitches so the exported test patch
    sews cleanly on scrap fabric.

    Args:
        plan: Source digitized ``StitchPlan``.
        rect_mm: Inclusive clipping rectangle ``(min_x, min_y, max_x, max_y)`` in mm.

    Returns:
        New ``StitchPlan`` containing only clipped stitches inside ``rect_mm``.
    """
    x0, y0, x1, y1 = rect_mm
    min_x, max_x = (x0, x1) if x0 <= x1 else (x1, x0)
    min_y, max_y = (y0, y1) if y0 <= y1 else (y1, y0)
    clip_bounds = (min_x, min_y, max_x, max_y)

    if max_x - min_x <= _POINT_EPS_MM or max_y - min_y <= _POINT_EPS_MM:
        return StitchPlan(hoop_size_mm=plan.hoop_size_mm, blocks=[], default_spm=plan.default_spm)

    clipped_blocks: list[ColorBlock] = []
    for block in plan.coalesced_export_blocks():
        if block.is_basting:
            continue

        new_runs: list[StitchRun] = []
        for run in block.runs:
            active_pts: list[tuple[float, float]] = []
            clipped_start = False
            next_trim = run.trim_before or bool(new_runs)

            prev_pt: tuple[float, float] | None = None
            for stitch in run.stitches:
                if stitch.command != StitchCommand.STITCH:
                    if active_pts:
                        _append_locked_subrun(
                            new_runs,
                            active_pts,
                            trim_before=next_trim,
                            is_underlay=run.is_underlay,
                            partition_uuid=run.partition_uuid,
                            was_clipped_start=clipped_start,
                            was_clipped_end=False,
                        )
                        active_pts = []
                        next_trim = True
                    prev_pt = None
                    continue

                curr_pt = (stitch.x_mm, stitch.y_mm)
                if prev_pt is not None:
                    clipped_seg = clip_line_to_rect(prev_pt, curr_pt, clip_bounds)
                    if clipped_seg is None:
                        if active_pts:
                            _append_locked_subrun(
                                new_runs,
                                active_pts,
                                trim_before=next_trim,
                                is_underlay=run.is_underlay,
                                partition_uuid=run.partition_uuid,
                                was_clipped_start=clipped_start,
                                was_clipped_end=True,
                            )
                            active_pts = []
                            next_trim = True
                    else:
                        seg_a, seg_b = clipped_seg
                        entered_at_border = _dist_mm(seg_a, prev_pt) > _POINT_EPS_MM
                        exited_at_border = _dist_mm(seg_b, curr_pt) > _POINT_EPS_MM

                        if not active_pts:
                            active_pts = [seg_a, seg_b]
                            clipped_start = entered_at_border
                        elif _dist_mm(active_pts[-1], seg_a) <= _POINT_EPS_MM:
                            if _dist_mm(active_pts[-1], seg_b) > _POINT_EPS_MM:
                                active_pts.append(seg_b)
                        else:
                            _append_locked_subrun(
                                new_runs,
                                active_pts,
                                trim_before=next_trim,
                                is_underlay=run.is_underlay,
                                partition_uuid=run.partition_uuid,
                                was_clipped_start=clipped_start,
                                was_clipped_end=True,
                            )
                            active_pts = [seg_a, seg_b]
                            clipped_start = entered_at_border
                            next_trim = True

                        if exited_at_border:
                            _append_locked_subrun(
                                new_runs,
                                active_pts,
                                trim_before=next_trim,
                                is_underlay=run.is_underlay,
                                partition_uuid=run.partition_uuid,
                                was_clipped_start=clipped_start,
                                was_clipped_end=True,
                            )
                            active_pts = []
                            next_trim = True
                prev_pt = curr_pt

            if active_pts:
                _append_locked_subrun(
                    new_runs,
                    active_pts,
                    trim_before=next_trim,
                    is_underlay=run.is_underlay,
                    partition_uuid=run.partition_uuid,
                    was_clipped_start=clipped_start,
                    was_clipped_end=False,
                )

        if new_runs:
            clipped_blocks.append(
                ColorBlock(
                    color_hex=block.color_hex,
                    thread=block.thread,
                    runs=new_runs,
                    layer_uuid=block.layer_uuid,
                    partition_uuids=block.partition_uuids,
                    jump_threshold_mm=block.jump_threshold_mm,
                    is_basting=False,
                    stop_after=block.stop_after,
                )
            )

    return StitchPlan(
        hoop_size_mm=plan.hoop_size_mm,
        blocks=clipped_blocks,
        default_spm=plan.default_spm,
    )
