# Pixem
# Copyright 2025 - Ricardo Quesada

"""Analytical pixel-rectangle stitch generators for all five Pixem fill modes.

Digitizes single pixel rectangles in layer-local millimeters across
``auto_fill``, ``legacy_fill``, ``contour_fill``, ``circular_fill``, and
``cross_stitch``. Uses analytical geometry so Tier-1 plans remain exact and
independent of world placement.
"""

import math
from collections.abc import Sequence

from .model import FillParams, FillParamsLike, Stitch, StitchRun
from .running import (
    RectInput,
    clip_line_to_rect,
    extract_rect_bounds,
    subdivide_segment,
    walk_rect_perimeter,
)

SUPPORTED_FILL_METHODS: frozenset[str] = frozenset(
    {"auto_fill", "legacy_fill", "contour_fill", "circular_fill", "cross_stitch"}
)

_TANGENCY_MIN_LEN_MM = 1e-4
_DEDUP_EPS_MM = 1e-6
_MIN_STITCH_LENGTH_MM = 0.2


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _pts_to_stitches(pts: Sequence[tuple[float, float]]) -> list[Stitch]:
    """Converts raw point sequence into ``Stitch`` list, collapsing numeric duplicates."""
    if not pts:
        return []
    out: list[Stitch] = [Stitch(pts[0][0], pts[0][1])]
    for px, py in pts[1:]:
        if math.hypot(px - out[-1].x_mm, py - out[-1].y_mm) > _DEDUP_EPS_MM:
            out.append(Stitch(px, py))
    return out


def _clamp_point_to_rect(
    pt: tuple[float, float],
    rect: tuple[float, float, float, float],
) -> tuple[float, float]:
    x0, y0, x1, y1 = rect
    return (min(x1, max(x0, float(pt[0]))), min(y1, max(y0, float(pt[1]))))


def _project_to_rect_boundary(
    pt: tuple[float, float],
    rect: tuple[float, float, float, float],
) -> tuple[float, float]:
    """Projects ``pt`` onto the nearest point along the 4 outer edges of ``rect``."""
    x0, y0, x1, y1 = rect
    px, py = float(pt[0]), float(pt[1])
    cx = min(x1, max(x0, px))
    cy = min(y1, max(y0, py))
    candidates = ((cx, y0), (x1, cy), (cx, y1), (x0, cy))
    return min(candidates, key=lambda cand: (cand[0] - px) ** 2 + (cand[1] - py) ** 2)


def _effective_max_stitch_len(params: FillParams) -> float:
    """Returns configured max stitch length clamped to a safe >= 0.2 mm floor."""
    if params.max_stitch_length_mm <= 0.0:
        return 1000.0
    return max(_MIN_STITCH_LENGTH_MM, float(params.max_stitch_length_mm))


def _rect_corners(rect: tuple[float, float, float, float]) -> tuple[
    tuple[float, float],
    tuple[float, float],
    tuple[float, float],
    tuple[float, float],
]:
    """Returns corners in clockwise Y-down order: ``(TL, TR, BR, BL)``."""
    x0, y0, x1, y1 = rect
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def _append_leg(
    pts: list[tuple[float, float]],
    target: tuple[float, float],
    max_stitch_len: float,
) -> None:
    """Appends subdivided segment from ``pts[-1]`` to ``target`` without duplicates."""
    if not pts:
        pts.append(target)
        return
    if _dist(pts[-1], target) <= _DEDUP_EPS_MM:
        return
    seg = subdivide_segment(pts[-1], target, max_stitch_len, allow_stagger=False)
    pts.extend(seg[1:])


def _scanline_rows(
    bounds: tuple[float, float, float, float],
    angle_deg: float,
    spacing_mm: float,
    pull_mm: float,
    clamp_narrow_underlay: bool = False,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Generates clipped scanline chords along ``angle_deg`` with tangency filtering."""
    x0, y0, x1, y1 = bounds
    if x1 - x0 <= _DEDUP_EPS_MM or y1 - y0 <= _DEDUP_EPS_MM:
        return []

    rad = math.radians(angle_deg % 180.0)
    ux = math.cos(rad)
    uy = math.sin(rad)
    vx = -uy
    vy = ux

    corners = _rect_corners(bounds)
    u_vals = [cx * ux + cy * uy for cx, cy in corners]
    v_vals = [cx * vx + cy * vy for cx, cy in corners]
    u_min, u_max = min(u_vals), max(u_vals)
    v_min, v_max = min(v_vals), max(v_vals)
    span_v = v_max - v_min
    if span_v <= _DEDUP_EPS_MM:
        return []

    if clamp_narrow_underlay and span_v < 0.75:
        v_positions = [0.5 * (v_min + v_max)]
    else:
        n_rows = max(1, math.ceil(span_v / max(0.05, spacing_mm) - 1e-9))
        actual_step = span_v / n_rows
        # Center scanlines inside each strip so top and bottom edges receive symmetric inset.
        v_positions = [v_min + (i + 0.5) * actual_step for i in range(n_rows)]

    rows: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for v_val in v_positions:
        p0 = ((u_min - 1.0) * ux + v_val * vx, (u_min - 1.0) * uy + v_val * vy)
        p1 = ((u_max + 1.0) * ux + v_val * vx, (u_max + 1.0) * uy + v_val * vy)
        clipped = clip_line_to_rect(p0, p1, bounds)
        if clipped is None:
            continue
        q0, q1 = clipped
        # Skip corner tangencies before applying pull compensation to avoid needle spurs.
        if _dist(q0, q1) <= _TANGENCY_MIN_LEN_MM:
            continue

        # Orient every chord along +u so flip_parity controls boustrophedon alternation reliably.
        if (q1[0] - q0[0]) * ux + (q1[1] - q0[1]) * uy < 0.0:
            q0, q1 = q1, q0

        e0 = (q0[0] - pull_mm * ux, q0[1] - pull_mm * uy)
        e1 = (q1[0] + pull_mm * ux, q1[1] + pull_mm * uy)
        rows.append((e0, e1))

    return rows


def _choose_sweep_orientation(
    rows: Sequence[tuple[tuple[float, float], tuple[float, float]]],
    entry_hint: tuple[float, float] | None,
    exit_hint: tuple[float, float] | None,
) -> tuple[bool, bool]:
    """Selects ``(reverse_order, flip_parity)`` minimizing entry and exit travel."""
    if not rows:
        return (False, False)

    row_count = len(rows)
    best_cfg = (False, False)
    best_score = math.inf
    for reverse_order in (False, True):
        first_row = rows[-1] if reverse_order else rows[0]
        last_row = rows[0] if reverse_order else rows[-1]
        for flip_parity in (False, True):
            start_pt = first_row[1 if flip_parity else 0]
            end_idx = ((row_count - 1) % 2) ^ (1 if flip_parity else 0)
            end_pt = last_row[end_idx]

            if entry_hint is not None:
                entry_dist = _dist(entry_hint, start_pt)
                exit_dist = _dist(end_pt, exit_hint) if exit_hint is not None else 0.0
                score = entry_dist + 1e-4 * exit_dist
            elif exit_hint is not None:
                score = _dist(end_pt, exit_hint)
            else:
                return (False, False)

            if score < best_score:
                best_score = score
                best_cfg = (reverse_order, flip_parity)
    return best_cfg


def _sweep_rows(
    rows: Sequence[tuple[tuple[float, float], tuple[float, float]]],
    max_stitch_len: float,
    allow_stagger: bool,
    entry_hint: tuple[float, float] | None,
    exit_hint: tuple[float, float] | None,
) -> list[tuple[float, float]]:
    """Converts parallel rows into a boustrophedon stitch polyline."""
    if not rows:
        return []

    reverse_order, flip_parity = _choose_sweep_orientation(rows, entry_hint, exit_hint)
    ordered = list(reversed(rows)) if reverse_order else list(rows)

    pts: list[tuple[float, float]] = []
    for row_idx, (e0, e1) in enumerate(ordered):
        phase = (row_idx % 4) / 4.0
        seg_pts = subdivide_segment(
            e0,
            e1,
            max_stitch_len,
            stagger_phase=phase,
            allow_stagger=allow_stagger,
        )
        if bool((row_idx % 2) ^ (1 if flip_parity else 0)):
            seg_pts.reverse()

        if pts and _dist(pts[-1], seg_pts[0]) > max_stitch_len:
            _append_leg(pts, seg_pts[0], max_stitch_len)
        if pts and _dist(pts[-1], seg_pts[0]) <= _DEDUP_EPS_MM:
            pts.extend(seg_pts[1:])
        else:
            pts.extend(seg_pts)
    return pts


def _build_underlay_points(
    raw_rect: tuple[float, float, float, float],
    angle_deg: float,
    row_spacing: float,
    max_stitch_len: float,
    entry_hint: tuple[float, float] | None,
    top_start: tuple[float, float],
) -> list[tuple[float, float]]:
    """Generates perpendicular inset underlay points ending near ``top_start``."""
    x0, y0, x1, y1 = raw_rect
    width, height = x1 - x0, y1 - y0
    if min(width, height) < 0.2:
        return []

    inset = min(0.25, 0.2 * min(width, height))
    underlay_rect = (x0 + inset, y0 + inset, x1 - inset, y1 - inset)
    underlay_rows = _scanline_rows(
        underlay_rect,
        (angle_deg + 90.0) % 180.0,
        spacing_mm=3.0 * row_spacing,
        pull_mm=0.0,
        clamp_narrow_underlay=True,
    )
    if not underlay_rows:
        return []
    return _sweep_rows(
        underlay_rows,
        max_stitch_len=max_stitch_len,
        allow_stagger=False,
        entry_hint=entry_hint,
        exit_hint=top_start,
    )


def _bridge_entry_along_perimeter(
    raw_rect: tuple[float, float, float, float],
    entry_hint: tuple[float, float],
    pts: list[tuple[float, float]],
    max_stitch_len: float,
) -> list[tuple[float, float]]:
    """Prepends an inset perimeter bridge when ``entry_hint`` starts adjacent to ``raw_rect``."""
    if _dist(entry_hint, pts[0]) <= 0.35:
        return pts
    peri_entry = walk_rect_perimeter(raw_rect, entry_hint, pts[0], max_stitch_len)
    if not peri_entry or _dist(entry_hint, peri_entry[0]) > 0.35:
        return pts
    entry_bridge = list(peri_entry)
    _append_leg(entry_bridge, pts[0], max_stitch_len)
    tail = pts[1:] if _dist(entry_bridge[-1], pts[0]) <= _DEDUP_EPS_MM else pts
    return entry_bridge + tail


def _generate_scanline_fill(
    raw_rect: tuple[float, float, float, float],
    angle_deg: float,
    params: FillParams,
    allow_stagger: bool,
    entry_hint: tuple[float, float] | None,
    exit_hint: tuple[float, float] | None,
    exit_bounds: tuple[float, float, float, float] | None = None,
) -> list[StitchRun]:
    """Generates ``auto_fill`` (Tatami stagger) or ``legacy_fill`` StitchRuns.

    Args:
        raw_rect: Local pixel rectangle bounds ``(x0, y0, x1, y1)`` in millimeters.
        angle_deg: Scanline angle in degrees.
        params: Normalized fill parameters.
        allow_stagger: Whether to apply Tatami row stagger (``auto_fill``).
        entry_hint: Previous needle coordinate ``(x, y)`` in millimeters, or None.
        exit_hint: Next target coordinate ``(x, y)`` used for macro scanline sweep
            orientation, or None.
        exit_bounds: Optional ``(x0, y0, x1, y1)`` millimeter bounds of the next
            pixel rectangle. When provided, the perimeter exit clamps to the
            nearest point inside ``exit_bounds`` instead of detouring toward the
            next pixel's center.

    Returns:
        Ordered list of ``StitchRun`` items (optional underlay followed by top fill).
    """
    pull = max(0.0, params.pull_compensation_mm)
    max_stitch_len = _effective_max_stitch_len(params)
    row_spacing = max(0.05, params.row_spacing_mm)

    top_rows = _scanline_rows(
        raw_rect,
        angle_deg,
        spacing_mm=row_spacing,
        pull_mm=pull,
        clamp_narrow_underlay=False,
    )
    if not top_rows:
        return []

    top_pts = _sweep_rows(
        top_rows,
        max_stitch_len=max_stitch_len,
        allow_stagger=allow_stagger,
        entry_hint=entry_hint,
        exit_hint=exit_hint,
    )
    if not top_pts:
        return []

    if params.fill_underlay:
        underlay_pts = _build_underlay_points(
            raw_rect, angle_deg, row_spacing, max_stitch_len, entry_hint, top_pts[0]
        )
    else:
        underlay_pts = []

    if entry_hint is not None:
        if underlay_pts:
            underlay_pts = _bridge_entry_along_perimeter(
                raw_rect, entry_hint, underlay_pts, max_stitch_len
            )
        else:
            top_pts = _bridge_entry_along_perimeter(raw_rect, entry_hint, top_pts, max_stitch_len)

    runs: list[StitchRun] = []
    if underlay_pts:
        underlay_stitches = _pts_to_stitches(underlay_pts)
        if underlay_stitches:
            runs.append(StitchRun(stitches=underlay_stitches, is_underlay=True))
        # Route underlay end to top-fill start via inset perimeter inside top run
        # so the underlay run itself stays 100% strictly inside underlay_rect.
        if _dist(underlay_pts[-1], top_pts[0]) > 0.35:
            peri = walk_rect_perimeter(raw_rect, underlay_pts[-1], top_pts[0], max_stitch_len)
            if peri:
                bridge_pts = list(peri)
                _append_leg(bridge_pts, top_pts[0], max_stitch_len)
                top_pts = bridge_pts + top_pts[1:]

    # Keep _sweep_rows oriented toward exit_hint (next pixel center), but clamp
    # the final perimeter walk onto exit_bounds so adjacent pixels join directly
    # without detouring through the next pixel's midpoint.
    exit_target = (
        _clamp_point_to_rect(top_pts[-1], exit_bounds) if exit_bounds is not None else exit_hint
    )
    if exit_target is not None and _dist(top_pts[-1], exit_target) > 0.15:
        for target in walk_rect_perimeter(raw_rect, top_pts[-1], exit_target, max_stitch_len):
            _append_leg(top_pts, target, max_stitch_len)

    top_stitches = _pts_to_stitches(top_pts)
    if top_stitches:
        runs.append(StitchRun(stitches=top_stitches, is_underlay=False))
    return runs


def _build_contour_rings(
    expanded_rect: tuple[float, float, float, float],
    row_spacing: float,
) -> list[tuple[float, float, float, float]]:
    """Generates concentric inset rectangles from outer to inner.

    Stops once either dimension drops below ``row_spacing`` so degenerate
    micro-boxes are handled as centerlines or center points by
    :func:`_build_contour_core_points`.
    """
    rings: list[tuple[float, float, float, float]] = []
    ring_idx = 0
    while True:
        inset = ring_idx * row_spacing
        rx0 = expanded_rect[0] + inset
        ry0 = expanded_rect[1] + inset
        rx1 = expanded_rect[2] - inset
        ry1 = expanded_rect[3] - inset
        if (rx1 - rx0) < row_spacing - 1e-9 or (ry1 - ry0) < row_spacing - 1e-9:
            break
        rings.append((rx0, ry0, rx1, ry1))
        ring_idx += 1
    return rings


def _build_contour_core_points(
    expanded_rect: tuple[float, float, float, float],
    ring_count: int,
    row_spacing: float,
    target_corner: tuple[float, float],
) -> list[tuple[float, float]]:
    """Builds centerline or center-anchor points for the innermost residual core.

    When an integer number of ``row_spacing`` rings leaves an interior core
    narrower than ``row_spacing`` (for example, a ``0.15 x 0.15 mm`` remnant on
    a ``2.65 mm`` square), tracing a 4-corner box creates clustered micro-drops.
    Collapsing that remnant to an oriented centerline or single center anchor
    preserves coverage while eliminating redundant stitches.

    Args:
        expanded_rect: Expanded pixel bounds ``(x0, y0, x1, y1)`` in millimeters.
        ring_count: Number of full rectangular rings generated around the core.
        row_spacing: Ring step spacing in millimeters.
        target_corner: Innermost spiral start corner ``(x, y)`` used to orient
            any centerline so its final endpoint lies closest to the spiral start.

    Returns:
        Zero, one (center anchor), or two (oriented centerline) points in mm.
    """
    inset = ring_count * row_spacing
    cx0 = expanded_rect[0] + inset
    cy0 = expanded_rect[1] + inset
    cx1 = expanded_rect[2] - inset
    cy1 = expanded_rect[3] - inset
    cw = cx1 - cx0
    ch = cy1 - cy0
    if cw < 0.5 * row_spacing - 1e-9 or ch < 0.5 * row_spacing - 1e-9:
        return []

    xmid = 0.5 * (cx0 + cx1)
    ymid = 0.5 * (cy0 + cy1)
    if cw >= row_spacing - 1e-9:
        p_a, p_b = (cx0, ymid), (cx1, ymid)
        return [p_a, p_b] if _dist(p_b, target_corner) <= _dist(p_a, target_corner) else [p_b, p_a]
    if ch >= row_spacing - 1e-9:
        p_a, p_b = (xmid, cy0), (xmid, cy1)
        return [p_a, p_b] if _dist(p_b, target_corner) <= _dist(p_a, target_corner) else [p_b, p_a]
    return [(xmid, ymid)]


def _contour_spiral_step_point(
    inner_ring: tuple[float, float, float, float],
    outer_ring: tuple[float, float, float, float],
    exit_idx: int,
) -> tuple[float, float]:
    """Computes the 90-degree spiral step point from ``inner_ring`` to ``outer_ring``.

    Extends the 4th edge of ``inner_ring`` (``(exit_idx + 3) % 4 -> exit_idx``)
    straight outward onto the boundary line of ``outer_ring``'s first edge
    (``exit_idx -> (exit_idx + 1) % 4``), replacing closed-ring diagonal step-outs
    with clean orthogonal turns.
    """
    c_in = _rect_corners(inner_ring)
    c_out = _rect_corners(outer_ring)
    br = c_in[(exit_idx + 3) % 4]
    bl = c_in[exit_idx]
    out_bl = c_out[exit_idx]
    if abs(br[1] - bl[1]) <= _DEDUP_EPS_MM:
        return (out_bl[0], br[1])
    return (br[0], out_bl[1])


def _resolve_contour_entry_point(
    outer_ring: tuple[float, float, float, float],
    outer_corners: Sequence[tuple[float, float]],
    entry_idx: int,
    entry_hint: tuple[float, float] | None,
) -> tuple[float, float]:
    """Returns the initial outer entry point without detouring along the perimeter.

    When ``entry_hint`` lies outside the strict interior of ``outer_ring`` and
    within the 0.15 mm boundary snap window (typical with pull compensation
    across adjacent pixels), snaps directly onto ``outer_ring``'s boundary so
    the buried inward leg launches straight from the handoff point.
    """
    if entry_hint is None:
        return outer_corners[entry_idx]

    rx0, ry0, rx1, ry1 = outer_ring
    px, py = float(entry_hint[0]), float(entry_hint[1])
    inside_strict_interior = (
        rx0 + _DEDUP_EPS_MM < px < rx1 - _DEDUP_EPS_MM
        and ry0 + _DEDUP_EPS_MM < py < ry1 - _DEDUP_EPS_MM
    )
    if inside_strict_interior:
        return outer_corners[entry_idx]

    boundary_pt = _project_to_rect_boundary(entry_hint, outer_ring)
    if (
        _dist(entry_hint, boundary_pt) <= 0.15
        and _dist(boundary_pt, outer_corners[entry_idx]) > _DEDUP_EPS_MM
    ):
        return boundary_pt
    return outer_corners[entry_idx]


def _select_contour_corner_indices(
    outer_corners: Sequence[tuple[float, float]],
    entry_hint: tuple[float, float] | None,
    exit_hint: tuple[float, float] | None,
) -> tuple[int, int]:
    """Chooses optimal outer entry and exit corner indices."""
    if entry_hint is not None:
        entry_idx = min(range(4), key=lambda idx: _dist(entry_hint, outer_corners[idx]))
    elif exit_hint is not None:
        entry_idx = min(range(4), key=lambda idx: _dist(exit_hint, outer_corners[idx]))
    else:
        entry_idx = 0

    exit_idx = (
        min(range(4), key=lambda idx: _dist(exit_hint, outer_corners[idx]))
        if exit_hint is not None
        else entry_idx
    )
    return entry_idx, exit_idx


def _generate_contour_fill(
    raw_rect: tuple[float, float, float, float],
    params: FillParams,
    entry_hint: tuple[float, float] | None,
    exit_hint: tuple[float, float] | None,
) -> list[StitchRun]:
    """Generates an exit-anchored outward rectangular contour spiral."""
    x0, y0, x1, y1 = raw_rect
    pull = max(0.0, params.pull_compensation_mm)
    max_stitch_len = _effective_max_stitch_len(params)
    row_spacing = max(0.05, params.row_spacing_mm)

    exp = (x0 - pull, y0 - pull, x1 + pull, y1 + pull)
    exp_w = exp[2] - exp[0]
    exp_h = exp[3] - exp[1]
    if exp_w <= _DEDUP_EPS_MM or exp_h <= _DEDUP_EPS_MM:
        return []

    rings = _build_contour_rings(exp, row_spacing)
    if not rings:
        # Micro-pixel fallback: single centerline along longer axis.
        if exp_w >= exp_h:
            ymid = 0.5 * (exp[1] + exp[3])
            pts = subdivide_segment((exp[0], ymid), (exp[2], ymid), max_stitch_len)
        else:
            xmid = 0.5 * (exp[0] + exp[2])
            pts = subdivide_segment((xmid, exp[1]), (xmid, exp[3]), max_stitch_len)
        stitches = _pts_to_stitches(pts)
        return [StitchRun(stitches=stitches, is_underlay=False)] if stitches else []

    outer_corners = _rect_corners(rings[0])
    entry_idx, exit_idx = _select_contour_corner_indices(outer_corners, entry_hint, exit_hint)
    entry_start = _resolve_contour_entry_point(rings[0], outer_corners, entry_idx, entry_hint)
    pts: list[tuple[float, float]] = [entry_start]

    # Target the innermost corner aligned with exit_idx so the continuous outward
    # spiral finishes directly on outer_corners[exit_idx] without perimeter retrace.
    inner_start = _rect_corners(rings[-1])[exit_idx]
    core_pts = _build_contour_core_points(exp, len(rings), row_spacing, inner_start)
    for core_pt in core_pts:
        _append_leg(pts, core_pt, max_stitch_len)
    _append_leg(pts, inner_start, max_stitch_len)

    i_tl = (exit_idx + 1) % 4
    i_tr = (exit_idx + 2) % 4
    i_br = (exit_idx + 3) % 4
    for ring_idx in range(len(rings) - 1, -1, -1):
        corners = _rect_corners(rings[ring_idx])
        _append_leg(pts, corners[i_tl], max_stitch_len)
        _append_leg(pts, corners[i_tr], max_stitch_len)
        _append_leg(pts, corners[i_br], max_stitch_len)
        if ring_idx > 0:
            # Overshoot the 4th edge straight onto the next outer ring for a 90-deg turn.
            step_pt = _contour_spiral_step_point(rings[ring_idx], rings[ring_idx - 1], exit_idx)
            _append_leg(pts, step_pt, max_stitch_len)
        else:
            _append_leg(pts, corners[exit_idx], max_stitch_len)

    stitches = _pts_to_stitches(pts)
    return [StitchRun(stitches=stitches, is_underlay=False)] if stitches else []


def _sample_archimedean_spiral(
    expanded_rect: tuple[float, float, float, float],
    row_spacing: float,
    max_stitch_len: float,
) -> list[tuple[float, float]]:
    """Samples an Archimedean spiral spanning ``expanded_rect`` into its corners."""
    ew = expanded_rect[2] - expanded_rect[0]
    eh = expanded_rect[3] - expanded_rect[1]
    cx = 0.5 * (expanded_rect[0] + expanded_rect[2])
    cy = 0.5 * (expanded_rect[1] + expanded_rect[3])
    r_max = 0.5 * math.hypot(ew, eh)
    if r_max <= _DEDUP_EPS_MM:
        return []

    r0 = min(0.2, 0.15 * min(ew, eh))
    if r0 >= r_max:
        r0 = 0.5 * r_max

    coeff = row_spacing / (2.0 * math.pi)
    theta = r0 / coeff
    r_outer = r_max + row_spacing
    theta_end = r_outer / coeff
    est_arc_len = math.pi * max(0.0, r_outer * r_outer - r0 * r0) / row_spacing + max(
        0.0, r_outer - r0
    )
    chord_step = min(max_stitch_len, max(0.25, est_arc_len / 50000.0))

    spiral_pts: list[tuple[float, float]] = [(cx + r0 * math.cos(theta), cy + r0 * math.sin(theta))]
    max_steps = max(
        100000,
        min(500000, math.ceil(est_arc_len / max(chord_step, _MIN_STITCH_LENGTH_MM)) + 1024),
    )
    for _ in range(max_steps):
        if theta >= theta_end:
            break
        r_curr = coeff * theta
        dtheta = min(math.pi / 4.0, chord_step / max(r_curr, 1e-4))
        theta = min(theta_end, theta + dtheta)
        r_next = coeff * theta
        spiral_pts.append((cx + r_next * math.cos(theta), cy + r_next * math.sin(theta)))
    return spiral_pts


def _generate_circular_fill(
    raw_rect: tuple[float, float, float, float],
    params: FillParams,
    entry_hint: tuple[float, float] | None,
    exit_hint: tuple[float, float] | None,
) -> list[StitchRun]:
    """Generates Liang-Barsky clipped Archimedean spiral with perimeter corner connectors."""
    x0, y0, x1, y1 = raw_rect
    pull = max(0.0, params.pull_compensation_mm)
    max_stitch_len = _effective_max_stitch_len(params)
    row_spacing = max(0.05, params.row_spacing_mm)

    exp = (x0 - pull, y0 - pull, x1 + pull, y1 + pull)
    if (exp[2] - exp[0]) <= _DEDUP_EPS_MM or (exp[3] - exp[1]) <= _DEDUP_EPS_MM:
        return []

    spiral_pts = _sample_archimedean_spiral(exp, row_spacing, max_stitch_len)
    if not spiral_pts:
        return []

    pts: list[tuple[float, float]] = []
    if entry_hint is not None:
        entry_anchor = _clamp_point_to_rect(entry_hint, exp)
        pts.extend(subdivide_segment(entry_anchor, spiral_pts[0], max_stitch_len))
    else:
        pts.append(spiral_pts[0])

    pen_at = pts[-1]
    for idx in range(len(spiral_pts) - 1):
        clipped = clip_line_to_rect(spiral_pts[idx], spiral_pts[idx + 1], exp)
        if clipped is None:
            continue
        q0, q1 = clipped
        # Route re-entering corner arcs along the inset perimeter instead of crossing center.
        if _dist(pen_at, q0) > 1e-4:
            for target in walk_rect_perimeter(exp, pen_at, q0, max_stitch_len):
                _append_leg(pts, target, max_stitch_len)
            _append_leg(pts, q0, max_stitch_len)
        _append_leg(pts, q1, max_stitch_len)
        pen_at = pts[-1]

    if exit_hint is not None:
        exit_anchor = _clamp_point_to_rect(exit_hint, exp)
        if _dist(pen_at, exit_anchor) > 0.15:
            for target in walk_rect_perimeter(exp, pen_at, exit_anchor, max_stitch_len):
                _append_leg(pts, target, max_stitch_len)
            _append_leg(pts, exit_anchor, max_stitch_len)

    stitches = _pts_to_stitches(pts)
    return [StitchRun(stitches=stitches, is_underlay=False)] if stitches else []


def _select_cross_top_diagonal(
    tl: tuple[float, float],
    br: tuple[float, float],
    passes: int,
    exit_hint: tuple[float, float] | None,
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Chooses top-diagonal ``(BR <-> TL)`` endpoints aligned with ``exit_hint``."""
    if exit_hint is None:
        return br, tl
    if passes % 2 == 0:
        # Even pass counts return to t_start after tracing t_start -> t_end -> t_start.
        return (br, tl) if _dist(exit_hint, br) <= _dist(exit_hint, tl) else (tl, br)
    return (tl, br) if _dist(exit_hint, br) < _dist(exit_hint, tl) else (br, tl)


def cross_stitch_margin_mm(width_mm: float, height_mm: float) -> float:
    """Returns the corner inset margin in millimeters for one cross-stitch pixel."""
    return min(0.12, 0.08 * min(width_mm, height_mm))


def _generate_cross_stitch(
    raw_rect: tuple[float, float, float, float],
    params: FillParams,
    entry_hint: tuple[float, float] | None,
    exit_hint: tuple[float, float] | None,
) -> list[StitchRun]:
    """Generates pixel X-stitch routed strictly along diagonals via pixel center.

    Every segment inside the pixel lies on either the ``BL <-> TR`` or
    ``TL <-> BR`` diagonal (passing through the pixel center to switch diagonals
    or reach entry/exit corners), avoiding straight horizontal or vertical edge
    lines.
    """
    x0, y0, x1, y1 = raw_rect
    width = x1 - x0
    height = y1 - y0
    if width <= _DEDUP_EPS_MM or height <= _DEDUP_EPS_MM:
        return []

    max_stitch_len = _effective_max_stitch_len(params)
    passes = 2 if int(params.cross_stitch_passes) >= 2 else 1

    margin = cross_stitch_margin_mm(width, height)
    inset_box = (x0 + margin, y0 + margin, x1 - margin, y1 - margin)
    tl = (inset_box[0], inset_box[1])
    tr = (inset_box[2], inset_box[1])
    bl = (inset_box[0], inset_box[3])
    br = (inset_box[2], inset_box[3])
    center = (0.5 * (x0 + x1), 0.5 * (y0 + y1))

    if entry_hint is not None and _dist(entry_hint, tr) < _dist(entry_hint, bl):
        u_start, u_end = tr, bl
    else:
        u_start, u_end = bl, tr

    if entry_hint is not None:
        closest_entry = min((bl, tr, tl, br), key=lambda pt: _dist(entry_hint, pt))
        if _dist(entry_hint, closest_entry) <= 0.35:
            if closest_entry in (bl, tr):
                u_start = closest_entry
                u_end = tr if u_start == bl else bl
                pts: list[tuple[float, float]] = [u_start]
            else:
                pts = [closest_entry]
                _append_leg(pts, center, max_stitch_len)
                _append_leg(pts, u_start, max_stitch_len)
        else:
            pts = [u_start]
    else:
        pts = [u_start]

    for pass_idx in range(passes):
        _append_leg(pts, u_end if (pass_idx % 2 == 0) else u_start, max_stitch_len)

    t_start, t_end = _select_cross_top_diagonal(tl, br, passes, exit_hint)
    # Route through pixel center to switch diagonals without drawing straight edge bars.
    _append_leg(pts, center, max_stitch_len)
    _append_leg(pts, t_start, max_stitch_len)
    for pass_idx in range(passes):
        _append_leg(pts, t_end if (pass_idx % 2 == 0) else t_start, max_stitch_len)

    if exit_hint is not None:
        closest_exit = min((tl, br, bl, tr), key=lambda pt: _dist(exit_hint, pt))
        if closest_exit != pts[-1] and _dist(exit_hint, closest_exit) + 1e-6 < _dist(
            exit_hint, pts[-1]
        ):
            _append_leg(pts, center, max_stitch_len)
            _append_leg(pts, closest_exit, max_stitch_len)

    stitches = _pts_to_stitches(pts)
    return [StitchRun(stitches=stitches, is_underlay=False)] if stitches else []


def generate_rect_stitches(
    rect: RectInput,
    angle_deg: float,
    params: FillParamsLike | object | None,
    entry_hint: tuple[float, float] | None = None,
    exit_hint: tuple[float, float] | None = None,
    exit_bounds: tuple[float, float, float, float] | None = None,
) -> list[StitchRun]:
    """Digitizes one axis-aligned local pixel rectangle using ``params.fill_method``.

    Args:
        rect: Local ``PixelRect`` or 4-tuple ``(x0, y0, x1, y1)`` in millimeters.
        angle_deg: Primary scanline angle in degrees (used by ``auto_fill`` and
            ``legacy_fill``).
        params: ``FillParams``, duck-typed ``EmbroideryParameters``, or None to
            use default parameters.
        entry_hint: Previous needle coordinate ``(x, y)`` used to orient entry,
            or None if unavailable.
        exit_hint: Upcoming target coordinate ``(x, y)`` used to orient exit,
            or None if unavailable.
        exit_bounds: Optional ``(x0, y0, x1, y1)`` millimeter bounds of the next
            pixel rectangle used to clamp perimeter exit targets to the nearest
            reachable point on the next pixel, or None if unavailable.

    Returns:
        Ordered list of ``StitchRun`` items (underlay first when enabled).

    Raises:
        ValueError: If ``params.fill_method`` is not in ``SUPPORTED_FILL_METHODS``.

    Example:
        >>> runs = generate_rect_stitches(PixelRect(0, 0, 2.5, 2.5), 0.0, FillParams())
        >>> len(runs) >= 1
        True
    """
    raw_rect = extract_rect_bounds(rect)
    fill_params = FillParams.from_obj(params)
    method = fill_params.fill_method

    match method:
        case "auto_fill":
            return _generate_scanline_fill(
                raw_rect,
                angle_deg,
                fill_params,
                allow_stagger=True,
                entry_hint=entry_hint,
                exit_hint=exit_hint,
                exit_bounds=exit_bounds,
            )
        case "legacy_fill":
            return _generate_scanline_fill(
                raw_rect,
                angle_deg,
                fill_params,
                allow_stagger=False,
                entry_hint=entry_hint,
                exit_hint=exit_hint,
                exit_bounds=exit_bounds,
            )
        case "contour_fill":
            return _generate_contour_fill(raw_rect, fill_params, entry_hint, exit_hint)
        case "circular_fill":
            return _generate_circular_fill(raw_rect, fill_params, entry_hint, exit_hint)
        case "cross_stitch":
            return _generate_cross_stitch(raw_rect, fill_params, entry_hint, exit_hint)
        case _:
            raise ValueError(f"Unsupported fill_method: {method!r}")
