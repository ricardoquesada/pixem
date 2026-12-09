# Pixem
# Copyright 2025 - Ricardo Quesada

"""Running-stitch subdivision, Liang-Barsky clipping, perimeter walks, and locks.

Provides pure-Python geometry helpers used by fill generators and ``StitchPlanner``
to subdivide segments, preserve sharp pixel corners, clip scanlines and spirals
to pixel boundaries, route along inset perimeters, and anchor thread cuts.
"""

import math
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

_GEOM_EPS = 1e-9
# Maximum perimeter inset in mm; across a shared diagonal pixel corner,
# 2 * 0.12 * sqrt(2) ~= 0.3394 mm stays within the 0.35 mm direct-stitch band.
_PERIMETER_INSET_MAX_MM: float = 0.12


@runtime_checkable
class BoundsRect(Protocol):
    """Rectangle exposing precomputed edge coordinates in millimeters."""

    @property
    def x0(self) -> float: ...

    @property
    def y0(self) -> float: ...

    @property
    def x1(self) -> float: ...

    @property
    def y1(self) -> float: ...


@runtime_checkable
class GridRect(Protocol):
    """Pixel-grid rectangle storing integer indices and pixel size in mm."""

    x: int
    y: int
    width_mm: float
    height_mm: float


RectInput = BoundsRect | GridRect | tuple[float, float, float, float]


def extract_rect_bounds(rect: RectInput) -> tuple[float, float, float, float]:
    """Normalizes a ``PixelRect``, duck-typed rect, or 4-tuple into bounds.

    Args:
        rect: Four-tuple ``(x0, y0, x1, y1)``, object with ``x0/y0/x1/y1``, or
            grid rect with ``x``, ``y``, ``width_mm``, and ``height_mm``.

    Returns:
        Ordered bounds ``(min_x, min_y, max_x, max_y)`` in millimeters.
    """
    if isinstance(rect, tuple) and len(rect) == 4:
        x0, y0, x1, y1 = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
    elif isinstance(rect, BoundsRect):
        x0, y0, x1, y1 = float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)
    else:
        pw = float(rect.width_mm)
        ph = float(rect.height_mm)
        x0 = float(rect.x) * pw
        y0 = float(rect.y) * ph
        x1 = (float(rect.x) + 1.0) * pw
        y1 = (float(rect.y) + 1.0) * ph
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def subdivide_segment(
    a: tuple[float, float],
    b: tuple[float, float],
    max_len_mm: float,
    stagger_phase: float = 0.0,
    allow_stagger: bool = False,
) -> list[tuple[float, float]]:
    """Subdivides segment ``a -> b`` so no step exceeds ``max_len_mm``.

    When ``allow_stagger`` is True and the segment exceeds ``max_len_mm``,
    places internal needle drops at ``(k + phase) * max_len_mm`` to create
    Tatami brick staggering across adjacent scanlines.

    Args:
        a: Start coordinate ``(x, y)`` in millimeters.
        b: End coordinate ``(x, y)`` in millimeters.
        max_len_mm: Positive maximum allowed distance between consecutive drops.
        stagger_phase: Fractional phase offset in ``[0.0, 1.0)`` for Tatami stagger.
        allow_stagger: If True, use phased offsets instead of equal division.

    Returns:
        Ordered polyline points starting at ``a`` and ending at ``b``.

    Raises:
        ValueError: If ``max_len_mm <= 0``.

    Example:
        >>> subdivide_segment((0.0, 0.0), (4.0, 0.0), max_len_mm=2.0)
        [(0.0, 0.0), (2.0, 0.0), (4.0, 0.0)]
    """
    if not math.isfinite(max_len_mm) or max_len_mm <= 0.0:
        raise ValueError("max_len_mm must be finite and positive")

    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    dx = bx - ax
    dy = by - ay
    dist = math.hypot(dx, dy)
    if dist <= _GEOM_EPS:
        return [(ax, ay)]
    if dist <= max_len_mm + _GEOM_EPS:
        return [(ax, ay), (bx, by)]

    if allow_stagger:
        phase = stagger_phase % 1.0
        ux = dx / dist
        uy = dy / dist
        points: list[tuple[float, float]] = [(ax, ay)]
        step_idx = 0
        while True:
            step_dist = (step_idx + phase) * max_len_mm
            if step_dist >= dist - 1e-6:
                break
            if step_dist > 1e-6:
                points.append((ax + ux * step_dist, ay + uy * step_dist))
            step_idx += 1
        points.append((bx, by))
        return points

    segments = max(1, math.ceil(dist / max_len_mm - _GEOM_EPS))
    points = [(ax + dx * (i / segments), ay + dy * (i / segments)) for i in range(segments)]
    points.append((bx, by))
    return points


def _point_to_segment_distance(
    pt: tuple[float, float],
    seg_start: tuple[float, float],
    seg_end: tuple[float, float],
) -> float:
    """Computes perpendicular distance from ``pt`` to segment ``[seg_start, seg_end]``."""
    vx = seg_end[0] - seg_start[0]
    vy = seg_end[1] - seg_start[1]
    len_sq = vx * vx + vy * vy
    if len_sq <= 1e-18:
        return math.hypot(pt[0] - seg_start[0], pt[1] - seg_start[1])
    t = ((pt[0] - seg_start[0]) * vx + (pt[1] - seg_start[1]) * vy) / len_sq
    t = max(0.0, min(1.0, t))
    proj_x = seg_start[0] + t * vx
    proj_y = seg_start[1] + t * vy
    return math.hypot(pt[0] - proj_x, pt[1] - proj_y)


def _is_sharp_corner(
    p_prev: tuple[float, float],
    p_curr: tuple[float, float],
    p_next: tuple[float, float],
) -> bool:
    """Returns True if vertex ``p_curr`` forms a sharp turn (> 15 deg) across non-tiny legs."""
    v1x = p_curr[0] - p_prev[0]
    v1y = p_curr[1] - p_prev[1]
    v2x = p_next[0] - p_curr[0]
    v2y = p_next[1] - p_curr[1]
    len1 = math.hypot(v1x, v1y)
    len2 = math.hypot(v2x, v2y)
    if len1 <= 1e-6 or len2 <= 1e-6:
        return False
    cos_angle = (v1x * v2x + v1y * v2y) / (len1 * len2)
    cos_angle = max(-1.0, min(1.0, cos_angle))
    # Preserve genuine bends/corners (> 15 deg) while collapsing collinear steps.
    return cos_angle < math.cos(math.radians(15.0))


def _simplify_polyline(
    pts: Sequence[tuple[float, float]],
    tolerance_mm: float,
) -> list[tuple[float, float]]:
    """Simplifies collinear vertices within ``tolerance_mm`` while preserving sharp corners."""
    if len(pts) <= 2:
        return list(pts)

    keep = [False] * len(pts)
    keep[0] = True
    keep[-1] = True

    # Protect sharp pixel/path corners upfront so RDP never rounds 90-deg turns.
    for idx in range(1, len(pts) - 1):
        if _is_sharp_corner(pts[idx - 1], pts[idx], pts[idx + 1]):
            keep[idx] = True

    # Seed RDP spans between consecutive pre-kept indices so sharp corners never hide
    # sub-span deviations whose vertices stay within tolerance of the outer chord.
    kept = [idx for idx, flag in enumerate(keep) if flag]
    stack: list[tuple[int, int]] = [(kept[i], kept[i + 1]) for i in range(len(kept) - 1)]
    while stack:
        start_idx, end_idx = stack.pop()
        if end_idx - start_idx <= 1:
            continue
        max_dist = -1.0
        split_idx = -1
        for idx in range(start_idx + 1, end_idx):
            dist = _point_to_segment_distance(pts[idx], pts[start_idx], pts[end_idx])
            if dist > max_dist:
                max_dist = dist
                split_idx = idx
        if split_idx != -1 and max_dist > tolerance_mm:
            keep[split_idx] = True
            stack.append((start_idx, split_idx))
            stack.append((split_idx, end_idx))

    return [pt for idx, pt in enumerate(pts) if keep[idx]]


def subdivide_running_path(
    points_mm: Sequence[tuple[float, float]],
    step_mm: float = 2.5,
    tolerance_mm: float = 0.2,
) -> list[tuple[float, float]]:
    """Converts a polyline in millimeters into running stitches preserving corners.

    Removes zero-length duplicates, simplifies near-collinear vertices within
    ``tolerance_mm`` while locking turns sharper than 15 degrees, and subdivides
    every span to ``step_mm``.

    Args:
        points_mm: Input polyline vertices ``[(x, y), ...]`` in millimeters.
        step_mm: Positive maximum stitch length in millimeters.
        tolerance_mm: Ramer-Douglas-Peucker chord tolerance in millimeters.

    Returns:
        Subdivided running-stitch coordinates (empty or single-point if input is
        empty or stationary).

    Raises:
        ValueError: If ``step_mm <= 0``.
    """
    if step_mm <= 0.0:
        raise ValueError("step_mm must be positive")
    if not points_mm:
        return []

    cleaned: list[tuple[float, float]] = [(float(points_mm[0][0]), float(points_mm[0][1]))]
    for pt in points_mm[1:]:
        px, py = float(pt[0]), float(pt[1])
        if math.hypot(px - cleaned[-1][0], py - cleaned[-1][1]) > _GEOM_EPS:
            cleaned.append((px, py))

    if len(cleaned) == 1:
        return cleaned

    simplified = _simplify_polyline(cleaned, max(0.0, float(tolerance_mm)))
    result: list[tuple[float, float]] = [simplified[0]]
    for idx in range(len(simplified) - 1):
        seg = subdivide_segment(simplified[idx], simplified[idx + 1], step_mm, allow_stagger=False)
        result.extend(seg[1:])
    return result


def clip_line_to_rect(
    p0: tuple[float, float],
    p1: tuple[float, float],
    rect: RectInput,
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Clips segment ``(p0, p1)`` against an axis-aligned rectangle in O(1).

    Uses the parametric Liang-Barsky algorithm over ``t in [0, 1]`` and clamps
    clipped endpoints strictly inside the rectangle bounds.

    Args:
        p0: Segment start point ``(x, y)`` in millimeters.
        p1: Segment end point ``(x, y)`` in millimeters.
        rect: Target clipping rectangle accepted by :func:`extract_rect_bounds`.

    Returns:
        Clipped segment ``(q0, q1)``, or None if the segment lies completely outside.
    """
    x0, y0, x1, y1 = extract_rect_bounds(rect)
    dx = float(p1[0]) - float(p0[0])
    dy = float(p1[1]) - float(p0[1])

    t0 = 0.0
    t1 = 1.0
    # Encode left, right, top, and bottom half-planes as p * t <= q.
    checks = (
        (-dx, float(p0[0]) - x0),
        (dx, x1 - float(p0[0])),
        (-dy, float(p0[1]) - y0),
        (dy, y1 - float(p0[1])),
    )
    for p, q in checks:
        if abs(p) <= 1e-12:
            if q < -1e-12:
                return None
            continue
        ratio = q / p
        if p < 0.0:
            if ratio > t1 + 1e-12:
                return None
            t0 = max(t0, ratio)
        else:
            if ratio < t0 - 1e-12:
                return None
            t1 = min(t1, ratio)

    t0 = max(0.0, min(1.0, t0))
    t1 = max(0.0, min(1.0, t1))
    if t0 > t1 + 1e-12:
        return None

    qx0 = min(x1, max(x0, float(p0[0]) + t0 * dx))
    qy0 = min(y1, max(y0, float(p0[1]) + t0 * dy))
    qx1 = min(x1, max(x0, float(p0[0]) + t1 * dx))
    qy1 = min(y1, max(y0, float(p0[1]) + t1 * dy))
    return ((qx0, qy0), (qx1, qy1))


def _project_to_inset_perimeter(
    pt: tuple[float, float],
    ix0: float,
    iy0: float,
    ix1: float,
    iy1: float,
) -> tuple[tuple[float, float], float]:
    """Projects ``pt`` onto ``[ix0, iy0, ix1, iy1]`` boundary and returns ``(pt, arc_pos)``."""
    iw = ix1 - ix0
    ih = iy1 - iy0
    px, py = float(pt[0]), float(pt[1])
    cx = min(ix1, max(ix0, px))
    cy = min(iy1, max(iy0, py))

    candidates = (
        ((cx, iy0), cx - ix0),
        ((ix1, cy), iw + (cy - iy0)),
        ((cx, iy1), iw + ih + (ix1 - cx)),
        ((ix0, cy), 2.0 * iw + ih + (iy1 - cy)),
    )
    best_pt, best_u = candidates[0]
    best_d2 = (best_pt[0] - px) ** 2 + (best_pt[1] - py) ** 2
    for cand_pt, cand_u in candidates[1:]:
        d2 = (cand_pt[0] - px) ** 2 + (cand_pt[1] - py) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_pt = cand_pt
            best_u = cand_u
    return best_pt, best_u


def _collect_inset_waypoints(
    inset_bounds: tuple[float, float, float, float],
    start_pt: tuple[float, float],
    end_pt: tuple[float, float],
) -> list[tuple[float, float]]:
    """Builds ordered corner waypoints along the shorter inset perimeter arc."""
    ix0, iy0, ix1, iy1 = inset_bounds
    iw = ix1 - ix0
    ih = iy1 - iy0
    perimeter = 2.0 * (iw + ih)

    s_proj, u_s = _project_to_inset_perimeter(start_pt, ix0, iy0, ix1, iy1)
    e_proj, u_e = _project_to_inset_perimeter(end_pt, ix0, iy0, ix1, iy1)
    d_cw = (u_e - u_s) % perimeter
    d_ccw = (u_s - u_e) % perimeter

    corners = (
        (0.0, (ix0, iy0)),
        (iw, (ix1, iy0)),
        (iw + ih, (ix1, iy1)),
        (2.0 * iw + ih, (ix0, iy1)),
    )
    if d_cw <= d_ccw:
        ordered = sorted(
            ((u - u_s) % perimeter, corner_pt)
            for u, corner_pt in corners
            if 1e-6 < ((u - u_s) % perimeter) < d_cw - 1e-6
        )
    else:
        ordered = sorted(
            ((u_s - u) % perimeter, corner_pt)
            for u, corner_pt in corners
            if 1e-6 < ((u_s - u) % perimeter) < d_ccw - 1e-6
        )

    waypoints: list[tuple[float, float]] = [s_proj]
    for _, corner_pt in ordered:
        if math.hypot(corner_pt[0] - waypoints[-1][0], corner_pt[1] - waypoints[-1][1]) > 1e-6:
            waypoints.append(corner_pt)
    if math.hypot(e_proj[0] - waypoints[-1][0], e_proj[1] - waypoints[-1][1]) > 1e-6:
        waypoints.append(e_proj)
    return waypoints


def walk_rect_perimeter(
    rect: RectInput,
    start_pt: tuple[float, float],
    end_pt: tuple[float, float],
    max_stitch_length_mm: float = 1000.0,
) -> list[tuple[float, float]]:
    """Walks the shorter inset perimeter arc inside ``rect`` from start to end.

    Projects both endpoints onto a rectangle inset by ``min(0.12, 0.25 * min(w, h))``
    so travel connectors stay tucked under top-fill coverage while keeping diagonal
    shared-corner transitions (``~0.339 mm``) within ``0.35 mm``. Evaluates both
    clockwise and counter-clockwise arc lengths and subdivides along the shorter path.

    Args:
        rect: Bounding pixel rectangle in millimeters.
        start_pt: Current needle coordinate ``(x, y)`` in millimeters.
        end_pt: Target destination coordinate ``(x, y)`` in millimeters.
        max_stitch_length_mm: Maximum allowed segment length along the walk.

    Returns:
        Ordered perimeter waypoints from projected start to projected end.
    """
    x0, y0, x1, y1 = extract_rect_bounds(rect)
    width = x1 - x0
    height = y1 - y0
    if width <= _GEOM_EPS or height <= _GEOM_EPS:
        return [((x0 + x1) * 0.5, (y0 + y1) * 0.5)]

    inset = min(_PERIMETER_INSET_MAX_MM, 0.25 * min(width, height))
    inset_bounds = (x0 + inset, y0 + inset, x1 - inset, y1 - inset)
    perimeter = 2.0 * ((inset_bounds[2] - inset_bounds[0]) + (inset_bounds[3] - inset_bounds[1]))
    if perimeter <= _GEOM_EPS:
        return [((x0 + x1) * 0.5, (y0 + y1) * 0.5)]

    waypoints = _collect_inset_waypoints(inset_bounds, start_pt, end_pt)
    if len(waypoints) <= 1:
        return waypoints

    subdivided: list[tuple[float, float]] = [waypoints[0]]
    for idx in range(len(waypoints) - 1):
        seg = subdivide_segment(
            waypoints[idx],
            waypoints[idx + 1],
            max_stitch_length_mm,
            allow_stagger=False,
        )
        subdivided.extend(seg[1:])
    return subdivided


def generate_lock_stitches(
    anchor_pt: tuple[float, float],
    direction_pt: tuple[float, float],
    rect_size_mm: tuple[float, float],
    length_mm: float = 0.6,
    is_tie_in: bool = True,
) -> list[tuple[float, float]]:
    """Generates a compact 3-point tie-in or tie-off locking sequence around ``anchor_pt``.

    Computes unit vector ``u = normalize(direction_pt - anchor_pt)``. Tie-in
    steps forward along ``+u`` into the incoming run, while tie-off steps
    backward along ``-u`` into the completed run. Clamps lock length to at most
    half the reference leg and 40 percent of the smallest pixel dimension.

    Args:
        anchor_pt: Needle drop coordinate where the run starts or ends.
        direction_pt: Adjacent stitch coordinate defining forward travel direction.
        rect_size_mm: Owning pixel dimensions ``(width_mm, height_mm)``.
        length_mm: Nominal lock excursion in millimeters.
        is_tie_in: True for run-start tie-in, False for run-end tie-off.

    Returns:
        Three-point sequence ``[anchor, mid, anchor]``, or empty if geometry is degenerate.
    """
    ax, ay = float(anchor_pt[0]), float(anchor_pt[1])
    dx = float(direction_pt[0]) - ax
    dy = float(direction_pt[1]) - ay
    seg_len = math.hypot(dx, dy)
    min_dim = min(float(rect_size_mm[0]), float(rect_size_mm[1]))
    if seg_len < 1e-6 or min_dim <= 1e-6:
        return []

    lock_len = min(float(length_mm), 0.5 * seg_len, 0.4 * min_dim)
    if lock_len <= 1e-6:
        return []

    ux = dx / seg_len
    uy = dy / seg_len
    sign = 1.0 if is_tie_in else -1.0
    mid = (ax + sign * ux * lock_len, ay + sign * uy * lock_len)
    return [(ax, ay), mid, (ax, ay)]
