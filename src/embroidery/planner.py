# Pixem
# Copyright 2025 - Ricardo Quesada

"""Clean-room machine-embroidery stitch planner.

Transforms ordered Pixem layers, partitions, and shapes (``Rect`` and ``Path``)
into a hierarchical, machine-ready ``StitchPlan`` using a two-tier pipeline:

1. **Tier 1 (Local Layer Digitization):** Digitizes each active layer into
   layer-local millimetre runs (``LocalLayerPlan``), independent of layer
   position, rotation, or neighboring layers.
2. **Tier 2 (World Projection & Global Seam Routing):** Applies rigid
   ``LayerTransform`` projection into hoop-world millimetres, preserves layer
   and partition painter order, and applies the unified 3-band gap router
   (direct stitch, trimless jump, or lock-and-trim) across both intra-block
   runs and neighbor-aware cross-layer same-color boundaries.
"""

from __future__ import annotations

import itertools
import logging
import math
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, TypeGuard

from .fills import cross_stitch_margin_mm, generate_rect_stitches
from .model import (
    BASTING_BOX_LAYER_UUID,
    PES_MAX_COLOR_CHANGES,
    PES_MAX_COLOR_STOPS,
    PES_MAX_ENCODER_COLOR_STOPS,
    ColorBlock,
    FillParams,
    LocalStitchRun,
    PixelRect,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchRun,
    ThreadSpec,
    collect_stitch_plan_warnings,
)
from .overlaps import (
    DEFAULT_OVERLAP_BLEED_MM,
    build_layer_shrunk_coverage,
    suppress_hidden_overlaps,
)
from .running import generate_lock_stitches, subdivide_running_path, subdivide_segment
from .threads import ThreadMatcher, normalize_hex_color
from .transform import LayerTransform

__all__ = [
    "DEFAULT_BASTING_COLOR",
    "DEFAULT_BASTING_MARGIN_MM",
    "DEFAULT_BASTING_STITCH_LENGTH_MM",
    "DEFAULT_MIN_JUMP_MM",
    "INCHES_TO_MM",
    "LOCK_LENGTH_MM",
    "MICRO_MOVE_MIN_MM",
    "PES_MAX_COLOR_CHANGES",
    "PES_MAX_COLOR_STOPS",
    "PES_MAX_ENCODER_COLOR_STOPS",
    "RUNNING_STEP_MM",
    "RUNNING_TOLERANCE_MM",
    "STITCH_JOIN_TOLERANCE_MM",
    "BastingBoxConfig",
    "LocalLayerPlan",
    "StitchPlanner",
    "build_basting_box_block",
    "compute_basting_box_rect_mm",
]

logger = logging.getLogger(__name__)

INCHES_TO_MM: float = 25.4
STITCH_JOIN_TOLERANCE_MM: float = 0.35
# Tiny tolerance prevents IEEE-754 subtraction drift (e.g. 1.2 - 0.85 = 0.3500000000000001)
# from misclassifying adjacent 1.0 mm auto-fill bridges into Band 2 jumps.
_BAND1_ULP_EPS_MM: float = 1e-6
DEFAULT_MIN_JUMP_MM: float = 3.0
DEFAULT_BASTING_MARGIN_MM: float = 5.0
DEFAULT_BASTING_STITCH_LENGTH_MM: float = 6.0
DEFAULT_BASTING_COLOR: str = "#808080"
MICRO_MOVE_MIN_MM: float = 0.1
RUNNING_STEP_MM: float = 2.5
RUNNING_TOLERANCE_MM: float = 0.2
LOCK_LENGTH_MM: float = 0.6
_EXACT_POINT_EPS_MM: float = 1e-6


@dataclass(frozen=True, slots=True)
class BastingBoxConfig:
    """Configuration for an automatic document-level basting perimeter.

    Attributes:
        enabled: Whether to prepend a basting box color block before design layers.
        margin_mm: Outward offset from the design bounding box in millimeters.
        stitch_length_mm: Long running-stitch step length along the perimeter in mm.
        color_hex: Display and thread-match color for the basting stitch block.
    """

    enabled: bool = False
    margin_mm: float = DEFAULT_BASTING_MARGIN_MM
    stitch_length_mm: float = DEFAULT_BASTING_STITCH_LENGTH_MM
    color_hex: str = DEFAULT_BASTING_COLOR


def compute_basting_box_rect_mm(
    design_bounds_mm: tuple[float, float, float, float],
    hoop_size_mm: tuple[float, float],
    margin_mm: float = DEFAULT_BASTING_MARGIN_MM,
) -> tuple[float, float, float, float] | None:
    """Computes the clamped basting-box rectangle ``(x0, y0, x1, y1)`` in mm.

    Expands ``design_bounds_mm`` by ``margin_mm`` on each side and clamps to
    ``[0, hoop_w] x [0, hoop_h]`` when the design fits inside the hoop. Returns
    None when the clamped rectangle collapses to zero width or height.
    """
    min_x, min_y, max_x, max_y = design_bounds_mm
    hoop_w, hoop_h = hoop_size_mm
    margin = max(0.5, float(margin_mm))
    x0 = min_x - margin
    y0 = min_y - margin
    x1 = max_x + margin
    y1 = max_y + margin

    # Keep the basting box inside the hoop when the design itself fits inside.
    if min_x >= 0.0 and min_y >= 0.0 and max_x <= hoop_w and max_y <= hoop_h:
        x0 = max(0.0, x0)
        y0 = max(0.0, y0)
        x1 = min(hoop_w, x1)
        y1 = min(hoop_h, y1)

    if x1 - x0 < 1.0 or y1 - y0 < 1.0:
        return None
    return (x0, y0, x1, y1)


def build_basting_box_block(
    design_bounds_mm: tuple[float, float, float, float],
    hoop_size_mm: tuple[float, float],
    config: BastingBoxConfig,
    thread_matcher: ThreadMatcher,
) -> tuple[ColorBlock | None, str | None]:
    """Builds a first-sewn long-stitch basting box ``ColorBlock`` around the design.

    Args:
        design_bounds_mm: Combined bounds ``(min_x, min_y, max_x, max_y)`` of design blocks.
        hoop_size_mm: Active hoop dimensions ``(width_mm, height_mm)``.
        config: ``BastingBoxConfig`` controlling margin, stitch length, and color.
        thread_matcher: ``ThreadMatcher`` used to tag the basting thread color.

    Returns:
        Tuple ``(color_block, warning)`` where either may be None.
    """
    rect = compute_basting_box_rect_mm(design_bounds_mm, hoop_size_mm, config.margin_mm)
    if rect is None:
        return None, "No room in hoop for a basting box."

    x0, y0, x1, y1 = rect
    step = max(2.0, min(12.0, float(config.stitch_length_mm)))
    corners = (
        (x0, y0),
        (x1, y0),
        (x1, y1),
        (x0, y1),
        (x0, y0),
    )

    perimeter_pts: list[tuple[float, float]] = [corners[0]]
    for start_pt, end_pt in itertools.pairwise(corners):
        seg_pts = subdivide_segment(start_pt, end_pt, step)
        perimeter_pts.extend(seg_pts[1:])

    raw_stitches = [Stitch(px, py, StitchCommand.STITCH) for px, py in perimeter_pts]
    lock_size = (2.5, 2.5)
    locked_stitches = _append_tie_off(_prepend_tie_in(raw_stitches, lock_size), lock_size)

    try:
        color_hex = normalize_hex_color(config.color_hex)
    except ValueError:
        color_hex = DEFAULT_BASTING_COLOR
    matched = thread_matcher.match(color_hex, preserve_color=True)
    basting_thread = ThreadSpec(
        hex_color=matched.hex_color,
        rgb=matched.rgb,
        name=f"Basting Box ({matched.name})",
        catalog_number=matched.catalog_number,
        brand=matched.brand,
        chart=matched.chart,
    )
    block = ColorBlock(
        color_hex=color_hex,
        thread=basting_thread,
        runs=[StitchRun(stitches=locked_stitches, trim_before=False, is_underlay=False)],
        layer_uuid=BASTING_BOX_LAYER_UUID,
        partition_uuids=(),
        jump_threshold_mm=DEFAULT_MIN_JUMP_MM,
        is_basting=True,
    )
    return block, None


class _PathShape(Protocol):
    @property
    def path(self) -> Sequence[object]: ...


class _RectShape(Protocol):
    x: int | float
    y: int | float


@dataclass(frozen=True)
class LocalLayerPlan:
    """Layer-local digitized stitch geometry before world placement.

    This representation is invariant to layer ``position`` and ``rotation`` so
    it can be cached per layer across interactive placement updates.

    Attributes:
        layer_uuid: Unique layer identifier.
        runs: Ordered ``LocalStitchRun`` entries across all layer partitions.
        warnings: Non-fatal digitization warnings produced for this layer.
    """

    layer_uuid: str
    runs: list[LocalStitchRun]
    warnings: tuple[str, ...] = ()


@dataclass
class _DraftBlock:
    """Intermediate transformed color block before neighbor-aware lock routing."""

    layer_uuid: str
    color_hex: str
    thread: ThreadSpec
    jump_threshold_mm: float
    runs: list[LocalStitchRun]
    partition_uuids: list[str]
    stop_after: bool = False


def _dist_mm(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _get_layer_visibility(layer: object) -> bool:
    visible = getattr(layer, "visible", None)
    if visible is not None:
        return bool(visible)
    props = getattr(layer, "properties", None)
    if props is None:
        return True
    return bool(getattr(props, "visible", True))


def _get_layer_opacity(layer: object) -> float:
    opacity = getattr(layer, "opacity", None)
    if opacity is not None:
        return float(opacity)
    props = getattr(layer, "properties", None)
    if props is None:
        return 1.0
    return float(getattr(props, "opacity", 1.0))


def _get_image_size_px(layer: object) -> tuple[int, int]:
    explicit_size = getattr(layer, "image_size_px", None)
    if explicit_size is None:
        explicit_size = getattr(layer, "image_size", None)
    if explicit_size is not None:
        return int(explicit_size[0]), int(explicit_size[1])

    image = getattr(layer, "image", None)
    if image is None:
        return (0, 0)

    width_attr = getattr(image, "width", None)
    height_attr = getattr(image, "height", None)
    if callable(width_attr) and callable(height_attr):
        return int(width_attr()), int(height_attr())
    if width_attr is not None and height_attr is not None:
        return int(width_attr), int(height_attr)

    size_attr = getattr(image, "size", None)
    if callable(size_attr):
        sz = size_attr()
        if hasattr(sz, "width") and hasattr(sz, "height"):
            return int(sz.width()), int(sz.height())
        return int(sz[0]), int(sz[1])
    if size_attr is not None:
        return int(size_attr[0]), int(size_attr[1])
    return (0, 0)


def _iter_partitions(layer: object) -> Iterable[tuple[str, object]]:
    partitions = getattr(layer, "partitions", None)
    if not partitions:
        return ()
    if isinstance(partitions, Mapping):
        return partitions.items()
    items: list[tuple[str, object]] = []
    for idx, part in enumerate(partitions):
        puuid = str(getattr(part, "uuid", None) or getattr(part, "name", f"part_{idx}"))
        items.append((puuid, part))
    return items


def _is_path_shape(shape: object) -> TypeGuard[_PathShape]:
    return hasattr(shape, "path")


def _is_rect_shape(shape: object) -> TypeGuard[_RectShape]:
    return hasattr(shape, "x") and hasattr(shape, "y") and not hasattr(shape, "path")


def _extract_path_points_mm(
    shape: object,
    pixel_size_mm: tuple[float, float],
) -> list[tuple[float, float]]:
    raw_points = getattr(shape, "path", ()) or ()
    pw, ph = pixel_size_mm
    points: list[tuple[float, float]] = []
    for pt in raw_points:
        if hasattr(pt, "x") and hasattr(pt, "y"):
            points.append((float(pt.x) * pw, float(pt.y) * ph))
        elif isinstance(pt, (tuple, list)) and len(pt) >= 2:
            points.append((float(pt[0]) * pw, float(pt[1]) * ph))
    return points


def _adjacent_grid_cells(
    v0: tuple[int, int], v1: tuple[int, int]
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Returns the two pixel cells bordering unit grid edge ``v0 -> v1``."""
    x0, y0 = v0
    x1, y1 = v1
    if y0 == y1:
        ex = min(x0, x1)
        return ((ex, y0 - 1), (ex, y0))
    ey = min(y0, y1)
    return ((x0 - 1, ey), (x0, ey))


def _sign(delta: int) -> int:
    """Returns 1, -1, or 0 for the sign of ``delta``."""
    if delta > 0:
        return 1
    if delta < 0:
        return -1
    return 0


def _extract_cross_stitch_unit_edges(
    oriented_mm: Sequence[tuple[float, float]],
    pixel_size_mm: tuple[float, float],
) -> list[tuple[tuple[int, int], tuple[int, int]]] | None:
    """Decomposes an axis-aligned pixel-grid path in mm into unit grid edges.

    Returns:
        Ordered list of unit grid edges, or None when the path is empty,
        non-axis-aligned, off-grid, or ``pixel_size_mm`` is non-positive.
    """
    pw, ph = pixel_size_mm
    if pw <= 0.0 or ph <= 0.0 or len(oriented_mm) < 2:
        return None

    grid_pts: list[tuple[int, int]] = []
    for x_mm, y_mm in oriented_mm:
        gx = x_mm / pw
        gy = y_mm / ph
        rx, ry = round(gx), round(gy)
        if abs(gx - rx) > 1e-4 or abs(gy - ry) > 1e-4:
            return None
        grid_pts.append((rx, ry))

    edges: list[tuple[tuple[int, int], tuple[int, int]]] = []
    for (ax, ay), (bx, by) in itertools.pairwise(grid_pts):
        if (ax, ay) == (bx, by):
            continue
        if not ((ax == bx) ^ (ay == by)):
            return None
        dx = _sign(bx - ax)
        dy = _sign(by - ay)
        cx, cy = ax, ay
        while (cx, cy) != (bx, by):
            nx, ny = cx + dx, cy + dy
            edges.append(((cx, cy), (nx, ny)))
            cx, cy = nx, ny
    return edges or None


def _is_same_color_cross_stitch_path(
    shape: _PathShape,
    pixel_size_mm: tuple[float, float],
    partition_rects: frozenset[tuple[int, int]],
) -> bool:
    """Returns True if a ``Path`` stays along same-color pixels for cross-stitch."""
    raw_pts = _extract_path_points_mm(shape, pixel_size_mm)
    if not raw_pts:
        return False
    if len(raw_pts) == 1:
        return True
    edges = _extract_cross_stitch_unit_edges(raw_pts, pixel_size_mm)
    if not edges:
        return False
    return all(
        any(cell in partition_rects for cell in _adjacent_grid_cells(v0, v1)) for v0, v1 in edges
    )


def _pixel_inset_corner_mm(
    cell: tuple[int, int],
    vertex: tuple[int, int],
    pixel_size_mm: tuple[float, float],
    margin: float,
) -> tuple[float, float]:
    """Returns the inset corner of ``cell`` corresponding to grid ``vertex``."""
    px, py = cell
    vx, vy = vertex
    pw, ph = pixel_size_mm
    x_mm = px * pw + margin if vx == px else (px + 1) * pw - margin
    y_mm = py * ph + margin if vy == py else (py + 1) * ph - margin
    return (x_mm, y_mm)


def _route_cross_stitch_path_points_mm(
    oriented_mm: Sequence[tuple[float, float]],
    pixel_size_mm: tuple[float, float],
    partition_rects: frozenset[tuple[int, int]],
    max_step_mm: float,
    prev_end_pt: tuple[float, float] | None,
) -> list[tuple[float, float]] | None:
    """Routes a same-color cross-stitch ``Path`` diagonally through pixel centers.

    Each unit grid edge along a same-color pixel detours from the pixel's inset
    entry corner through the pixel center to the exit corner, hiding travel
    inside existing X diagonals. Returns None if any segment leaves the
    partition's pixels so the caller can jump or trim cleanly instead.
    """
    edges = _extract_cross_stitch_unit_edges(oriented_mm, pixel_size_mm)
    if not edges:
        return None

    pw, ph = pixel_size_mm
    margin = cross_stitch_margin_mm(pw, ph)
    pts: list[tuple[float, float]] = []
    anchor = prev_end_pt

    for v0, v1 in edges:
        same_color = [c for c in _adjacent_grid_cells(v0, v1) if c in partition_rects]
        if not same_color:
            return None
        if len(same_color) == 1 or anchor is None:
            cell = same_color[0]
        else:
            cell = min(
                same_color,
                key=lambda c: _dist_mm(
                    anchor, _pixel_inset_corner_mm(c, v0, pixel_size_mm, margin)
                ),
            )

        start_corner = _pixel_inset_corner_mm(cell, v0, pixel_size_mm, margin)
        end_corner = _pixel_inset_corner_mm(cell, v1, pixel_size_mm, margin)
        center = ((cell[0] + 0.5) * pw, (cell[1] + 0.5) * ph)

        if not pts or _dist_mm(pts[-1], start_corner) > _EXACT_POINT_EPS_MM:
            pts.append(start_corner)
        pts.extend(subdivide_segment(pts[-1], center, max_step_mm, allow_stagger=False)[1:])
        pts.extend(subdivide_segment(center, end_corner, max_step_mm, allow_stagger=False)[1:])
        anchor = pts[-1]

    return pts


def _next_effective_shape(
    route: Sequence[object],
    start_idx: int,
    pixel_size_mm: tuple[float, float],
    cross_stitch_rects: frozenset[tuple[int, int]] | None = None,
) -> object | None:
    """Returns the next non-empty shape in ``route`` at or after ``start_idx``, or None."""
    for cand_idx in range(start_idx, len(route)):
        cand = route[cand_idx]
        if _is_rect_shape(cand):
            return cand
        if _is_path_shape(cand) and _extract_path_points_mm(cand, pixel_size_mm):
            if cross_stitch_rects is not None and not _is_same_color_cross_stitch_path(
                cand, pixel_size_mm, cross_stitch_rects
            ):
                continue
            return cand
    return None


def _compute_exit_hint(
    next_shape: object | None,
    pixel_size_mm: tuple[float, float],
    current_anchor_mm: tuple[float, float] | None = None,
) -> tuple[float, float] | None:
    if next_shape is None:
        return None
    pw, ph = pixel_size_mm
    if _is_rect_shape(next_shape):
        return ((float(next_shape.x) + 0.5) * pw, (float(next_shape.y) + 0.5) * ph)
    if _is_path_shape(next_shape):
        pts = _extract_path_points_mm(next_shape, pixel_size_mm)
        if not pts:
            return None
        if current_anchor_mm is None or len(pts) == 1:
            return pts[0]
        d_start = _dist_mm(current_anchor_mm, pts[0])
        d_end = _dist_mm(current_anchor_mm, pts[-1])
        return pts[-1] if d_end < d_start else pts[0]
    return None


def _dedup_points_mm(
    points: Sequence[tuple[float, float]],
    min_step_mm: float,
    preserve_nonzero: bool = False,
) -> list[tuple[float, float]]:
    """Collapses consecutive micro-moves below ``min_step_mm``."""
    if len(points) <= 1:
        return list(points)

    threshold = _EXACT_POINT_EPS_MM if preserve_nonzero else min_step_mm
    kept: list[tuple[float, float]] = [points[0]]
    for pt in points[1:-1]:
        if _dist_mm(kept[-1], pt) >= threshold:
            kept.append(pt)

    last_pt = points[-1]
    if _dist_mm(kept[-1], last_pt) >= threshold:
        kept.append(last_pt)
        return kept

    # Preserve exact destination vertex when the overall path still advances cleanly.
    if len(kept) >= 2 and _dist_mm(kept[-2], last_pt) >= threshold:
        kept[-1] = last_pt
    return kept


def _find_tie_in_direction(stitches: Sequence[Stitch]) -> tuple[float, float]:
    first = (stitches[0].x_mm, stitches[0].y_mm)
    for stitch in stitches[1:]:
        cand = (stitch.x_mm, stitch.y_mm)
        if _dist_mm(first, cand) > _EXACT_POINT_EPS_MM:
            return cand
    return (first[0] + 1.0, first[1])


def _find_tie_off_forward_direction(stitches: Sequence[Stitch]) -> tuple[float, float]:
    anchor = (stitches[-1].x_mm, stitches[-1].y_mm)
    for stitch in reversed(stitches[:-1]):
        prev = (stitch.x_mm, stitch.y_mm)
        if _dist_mm(anchor, prev) > _EXACT_POINT_EPS_MM:
            # Running lock helper defines forward vector u = direction - anchor and steps
            # along -u for tie-off; projecting past anchor steps back into the completed run.
            return (2.0 * anchor[0] - prev[0], 2.0 * anchor[1] - prev[1])
    return (anchor[0] + 1.0, anchor[1])


def _prepend_tie_in(
    stitches: Sequence[Stitch],
    rect_size_mm: tuple[float, float],
    lock_length_mm: float = LOCK_LENGTH_MM,
) -> list[Stitch]:
    if not stitches:
        return []
    anchor = (stitches[0].x_mm, stitches[0].y_mm)
    direction = _find_tie_in_direction(stitches)
    lock_pts = generate_lock_stitches(
        anchor,
        direction,
        rect_size_mm,
        length_mm=lock_length_mm,
        is_tie_in=True,
    )
    # lock_pts is [anchor, mid, anchor]; drop trailing anchor so stitches[0] serves as anchor.
    lock_prefix = [Stitch(pt[0], pt[1], StitchCommand.STITCH) for pt in lock_pts[:-1]]
    return lock_prefix + list(stitches)


def _append_tie_off(
    stitches: Sequence[Stitch],
    rect_size_mm: tuple[float, float],
    lock_length_mm: float = LOCK_LENGTH_MM,
) -> list[Stitch]:
    if not stitches:
        return []
    anchor = (stitches[-1].x_mm, stitches[-1].y_mm)
    forward_dir = _find_tie_off_forward_direction(stitches)
    lock_pts = generate_lock_stitches(
        anchor,
        forward_dir,
        rect_size_mm,
        length_mm=lock_length_mm,
        is_tie_in=False,
    )
    # lock_pts is [anchor, mid, anchor]; stitches[-1] is already anchor.
    lock_suffix = [Stitch(pt[0], pt[1], StitchCommand.STITCH) for pt in lock_pts[1:]]
    return list(stitches) + lock_suffix


def _orient_path_points(
    raw_pts: list[tuple[float, float]],
    prev_end_pt: tuple[float, float] | None,
    next_shape: object | None,
    pixel_size_mm: tuple[float, float],
) -> list[tuple[float, float]]:
    """Orients a multi-point running path toward previous exit or upcoming shape."""
    if prev_end_pt is not None:
        if _dist_mm(prev_end_pt, raw_pts[-1]) < _dist_mm(prev_end_pt, raw_pts[0]):
            return list(reversed(raw_pts))
        return raw_pts

    if next_shape is None:
        return raw_pts

    next_cands: list[tuple[float, float]] = []
    if _is_rect_shape(next_shape):
        next_cands = [
            (
                (float(next_shape.x) + 0.5) * pixel_size_mm[0],
                (float(next_shape.y) + 0.5) * pixel_size_mm[1],
            )
        ]
    elif _is_path_shape(next_shape):
        pts = _extract_path_points_mm(next_shape, pixel_size_mm)
        if pts:
            next_cands = [pts[0], pts[-1]]

    if not next_cands:
        return raw_pts

    dist_keep = min(_dist_mm(raw_pts[-1], cand) for cand in next_cands)
    dist_rev = min(_dist_mm(raw_pts[0], cand) for cand in next_cands)
    return list(reversed(raw_pts)) if dist_rev < dist_keep else raw_pts


class StitchPlanner:
    """Transforms Pixem layers into machine-embroidery stitch plans.

    Example:
        >>> planner = StitchPlanner()
        >>> plan = planner.plan_project(layers, hoop_size_inches=(7.0, 5.0))
        >>> stats = plan.compute_stats()
    """

    def __init__(
        self,
        thread_matcher: ThreadMatcher | None = None,
        stitch_join_tolerance_mm: float = STITCH_JOIN_TOLERANCE_MM,
        default_min_jump_mm: float = DEFAULT_MIN_JUMP_MM,
        micro_move_min_mm: float = MICRO_MOVE_MIN_MM,
    ):
        """Initializes the instance with thread-matching and seam-routing settings.

        Args:
            thread_matcher: Optional custom ``ThreadMatcher``, or None to use
                the default Brother PEC matcher.
            stitch_join_tolerance_mm: Maximum gap merged directly as a Band 1 stitch.
            default_min_jump_mm: Default Band 2 / Band 3 threshold when layer uses ``0.0``.
            micro_move_min_mm: Minimum step retained during consecutive point deduplication.
        """
        self._thread_matcher = thread_matcher if thread_matcher is not None else ThreadMatcher()
        self._stitch_join_tolerance_mm = float(stitch_join_tolerance_mm)
        self._default_min_jump_mm = float(default_min_jump_mm)
        self._micro_move_min_mm = float(micro_move_min_mm)

    @property
    def thread_matcher(self) -> ThreadMatcher:
        """Active ``ThreadMatcher`` used when assembling world color blocks."""
        return self._thread_matcher

    def set_thread_matcher(self, matcher: ThreadMatcher) -> None:
        """Replaces the ``ThreadMatcher`` used during Tier-2 block assembly.

        Args:
            matcher: New ``ThreadMatcher`` instance.
        """
        self._thread_matcher = matcher

    def resolve_jump_threshold_mm(self, params: FillParams) -> float:
        """Returns effective Band 2 / Band 3 jump threshold in millimeters.

        Args:
            params: Layer fill parameters.

        Returns:
            Positive jump threshold in millimeters.
        """
        raw = float(params.min_jump_stitch_length_mm)
        return raw if raw > 0.0 else self._default_min_jump_mm

    def classify_gap_band(self, dist_mm: float, jump_threshold_mm: float) -> int:
        """Classifies Euclidean transition distance into seam band 1, 2, or 3.

        Args:
            dist_mm: Euclidean gap between outgoing and incoming stitch points.
            jump_threshold_mm: Positive Band 2 upper limit in millimeters.

        Returns:
            ``1`` for direct stitch bridge (``<= 0.35 mm``),
            ``2`` for trimless short jump (``0.35 < dist <= jump_threshold_mm``), or
            ``3`` for tie-off, trim, jump, and tie-in (``dist > jump_threshold_mm``).
        """
        if dist_mm <= self._stitch_join_tolerance_mm + _BAND1_ULP_EPS_MM:
            return 1
        if dist_mm <= jump_threshold_mm:
            return 2
        return 3

    def digitize_local_layer(
        self,
        layer: object,
        cancel_event: threading.Event | None = None,
    ) -> LocalLayerPlan:
        """Digitizes a single layer into layer-local millimeter runs.

        Skips hidden (``not visible``) and zero-opacity (``opacity <= 0.0``)
        layers while preserving positive partial opacity (such as ``0.5``).

        Args:
            layer: Pixem ``Layer`` or pure-Python worker snapshot.
            cancel_event: Optional cooperative cancellation event for background
                workers, or None for uncancellable execution.

        Returns:
            ``LocalLayerPlan`` independent of layer position and rotation.
        """
        layer_uuid = str(getattr(layer, "uuid", ""))
        if not _get_layer_visibility(layer) or _get_layer_opacity(layer) <= 0.0:
            return LocalLayerPlan(layer_uuid=layer_uuid, runs=[])

        img_w, img_h = _get_image_size_px(layer)
        if img_w <= 0 or img_h <= 0:
            return LocalLayerPlan(
                layer_uuid=layer_uuid,
                runs=[],
                warnings=(f"Layer {layer_uuid or '<unnamed>'} has empty image dimensions.",),
            )

        props = getattr(layer, "properties", None)
        raw_px = getattr(props, "pixel_size", (1.0, 1.0)) if props is not None else (1.0, 1.0)
        pixel_size_mm = (float(raw_px[0]), float(raw_px[1]))
        if pixel_size_mm[0] <= 0.0 or pixel_size_mm[1] <= 0.0:
            return LocalLayerPlan(
                layer_uuid=layer_uuid,
                runs=[],
                warnings=(f"Layer {layer_uuid or '<unnamed>'} has non-positive pixel_size.",),
            )

        params = FillParams.from_obj(getattr(layer, "embroidery_params", None))
        all_runs: list[LocalStitchRun] = []
        layer_warnings: list[str] = []

        for partition_uuid, partition in _iter_partitions(layer):
            if cancel_event is not None and cancel_event.is_set():
                break
            part_runs, part_warnings = self._digitize_local_partition(
                partition_uuid=str(partition_uuid),
                partition=partition,
                pixel_size_mm=pixel_size_mm,
                params=params,
                cancel_event=cancel_event,
            )
            all_runs.extend(part_runs)
            layer_warnings.extend(part_warnings)

        return LocalLayerPlan(
            layer_uuid=layer_uuid,
            runs=all_runs,
            warnings=tuple(layer_warnings),
        )

    def _digitize_rect_shape(
        self,
        shape: _RectShape,
        next_shape: object | None,
        pixel_size_mm: tuple[float, float],
        params: FillParams,
        partition_uuid: str,
        color_hex: str,
        prev_end_pt: tuple[float, float] | None,
    ) -> tuple[list[LocalStitchRun], tuple[float, float] | None]:
        """Digitizes one pixel ``Rect`` into layer-local stitch runs.

        Args:
            shape: Target ``Rect``-like shape in pixel-grid coordinates.
            next_shape: Following shape in the partition route used for exit
                orientation and ``exit_bounds`` clamping, or None if last.
            pixel_size_mm: Pixel width and height ``(pw, ph)`` in millimeters.
            params: Normalized fill parameters for this layer.
            partition_uuid: Owning partition identifier.
            color_hex: Partition thread color in ``#RRGGBB`` format.
            prev_end_pt: End coordinate ``(x, y)`` of the preceding run, or None.

        Returns:
            Tuple of generated ``LocalStitchRun`` objects and the updated end
            coordinate ``(x, y)`` in layer-local millimeters.
        """
        rect = PixelRect(
            x=int(shape.x),
            y=int(shape.y),
            width_mm=pixel_size_mm[0],
            height_mm=pixel_size_mm[1],
        )
        angle = (
            params.even_pixel_angle_degrees
            if (rect.x + rect.y) % 2 == 0
            else params.odd_pixel_angle_degrees
        )
        exit_hint = _compute_exit_hint(
            next_shape,
            pixel_size_mm,
            current_anchor_mm=rect.center,
        )
        # Provide the next pixel's millimeter bounds so scanline fills clamp
        # perimeter exits to the nearest edge point rather than its center.
        exit_bounds: tuple[float, float, float, float] | None = None
        if _is_rect_shape(next_shape):
            pw, ph = pixel_size_mm
            nx_idx = float(next_shape.x)
            ny_idx = float(next_shape.y)
            exit_bounds = (
                nx_idx * pw,
                ny_idx * ph,
                (nx_idx + 1.0) * pw,
                (ny_idx + 1.0) * ph,
            )
        rect_runs = generate_rect_stitches(
            rect,
            angle,
            params,
            entry_hint=prev_end_pt,
            exit_hint=exit_hint,
            exit_bounds=exit_bounds,
        )
        preserve_fill_retrace = params.fill_method == "cross_stitch"
        runs: list[LocalStitchRun] = []
        end_pt = prev_end_pt
        for rect_run in rect_runs:
            pts = [(stitch.x_mm, stitch.y_mm) for stitch in rect_run.stitches]
            dedup_pts = _dedup_points_mm(
                pts,
                min_step_mm=self._micro_move_min_mm,
                preserve_nonzero=preserve_fill_retrace,
            )
            if not dedup_pts:
                continue
            runs.append(
                LocalStitchRun(
                    stitches=[Stitch(x, y, StitchCommand.STITCH) for x, y in dedup_pts],
                    is_underlay=rect_run.is_underlay,
                    partition_uuid=partition_uuid,
                    color_hex=color_hex,
                    rect_size_mm=pixel_size_mm,
                )
            )
            end_pt = dedup_pts[-1]
        return runs, end_pt

    def _digitize_path_shape(
        self,
        shape: _PathShape,
        next_shape: object | None,
        pixel_size_mm: tuple[float, float],
        params: FillParams,
        partition_uuid: str,
        color_hex: str,
        prev_end_pt: tuple[float, float] | None,
        partition_rects: frozenset[tuple[int, int]] | None = None,
    ) -> tuple[LocalStitchRun | None, tuple[float, float] | None]:
        """Digitizes one connecting ``Path`` into a local running-stitch run.

        Returns:
            Tuple ``(run, end_pt)`` where ``run`` is None (and ``end_pt`` stays
            ``prev_end_pt``) when the path has no emittable points.
        """
        raw_pts = _extract_path_points_mm(shape, pixel_size_mm)
        if not raw_pts:
            return None, prev_end_pt

        if len(raw_pts) == 1:
            # PathFinder emits 1-point bridges where diagonal pixels share a vertex.
            if prev_end_pt is None or next_shape is None:
                return None, prev_end_pt
            dedup_pts = raw_pts
        elif params.fill_method == "cross_stitch":
            oriented = _orient_path_points(raw_pts, prev_end_pt, next_shape, pixel_size_mm)
            max_len = (
                max(0.2, float(params.max_stitch_length_mm))
                if params.max_stitch_length_mm > 0.0
                else 1000.0
            )
            zigzag_pts = _route_cross_stitch_path_points_mm(
                oriented,
                pixel_size_mm,
                partition_rects or frozenset(),
                max_len,
                prev_end_pt,
            )
            if not zigzag_pts:
                return None, prev_end_pt
            dedup_pts = _dedup_points_mm(
                zigzag_pts,
                min_step_mm=self._micro_move_min_mm,
                preserve_nonzero=True,
            )
        else:
            oriented = _orient_path_points(raw_pts, prev_end_pt, next_shape, pixel_size_mm)
            # Bridge pull-compensation corner offset from preceding contour/fill Rect so
            # Rect -> Path transitions remain seam-free without emitting Band-2 JUMPs.
            if (
                prev_end_pt is not None
                and params.pull_compensation_mm > 0.0
                and 0.35
                < _dist_mm(prev_end_pt, oriented[0])
                <= params.pull_compensation_mm * math.sqrt(2.0) + 0.05
            ):
                oriented = [prev_end_pt, *oriented]
            step_mm = (
                max(0.2, min(RUNNING_STEP_MM, params.max_stitch_length_mm))
                if params.max_stitch_length_mm > 0.0
                else RUNNING_STEP_MM
            )
            sub_pts = subdivide_running_path(
                oriented,
                step_mm=step_mm,
                tolerance_mm=RUNNING_TOLERANCE_MM,
            )
            dedup_pts = _dedup_points_mm(
                sub_pts,
                min_step_mm=self._micro_move_min_mm,
                preserve_nonzero=False,
            )

        if not dedup_pts:
            return None, prev_end_pt
        if (
            len(dedup_pts) == 1
            and prev_end_pt is not None
            and _dist_mm(prev_end_pt, dedup_pts[0]) < self._micro_move_min_mm
        ):
            return None, prev_end_pt

        run = LocalStitchRun(
            stitches=[Stitch(x, y, StitchCommand.STITCH) for x, y in dedup_pts],
            is_underlay=False,
            partition_uuid=partition_uuid,
            color_hex=color_hex,
            rect_size_mm=pixel_size_mm,
        )
        return run, dedup_pts[-1]

    def _digitize_local_partition(
        self,
        partition_uuid: str,
        partition: object,
        pixel_size_mm: tuple[float, float],
        params: FillParams,
        cancel_event: threading.Event | None = None,
    ) -> tuple[list[LocalStitchRun], tuple[str, ...]]:
        """Digitizes all shapes in one partition into local runs and warnings."""
        raw_color = str(getattr(partition, "color", "#000000") or "#000000")
        color_hex = normalize_hex_color(raw_color)
        route = list(getattr(partition, "route", ()) or ())
        if not route:
            return [], ()

        runs: list[LocalStitchRun] = []
        warnings: list[str] = []
        prev_end_pt: tuple[float, float] | None = None
        cross_stitch_rects = (
            frozenset((int(s.x), int(s.y)) for s in route if _is_rect_shape(s))
            if params.fill_method == "cross_stitch"
            else None
        )

        for idx, shape in enumerate(route):
            if idx & 63 == 0 and cancel_event is not None and cancel_event.is_set():
                break
            next_shape = _next_effective_shape(
                route, idx + 1, pixel_size_mm, cross_stitch_rects=cross_stitch_rects
            )

            if _is_rect_shape(shape):
                rect_runs, prev_end_pt = self._digitize_rect_shape(
                    shape,
                    next_shape,
                    pixel_size_mm,
                    params,
                    partition_uuid,
                    color_hex,
                    prev_end_pt,
                )
                runs.extend(rect_runs)
                continue

            if _is_path_shape(shape):
                path_run, prev_end_pt = self._digitize_path_shape(
                    shape,
                    next_shape,
                    pixel_size_mm,
                    params,
                    partition_uuid,
                    color_hex,
                    prev_end_pt,
                    partition_rects=cross_stitch_rects,
                )
                if path_run is not None:
                    runs.append(path_run)
                continue

            warnings.append(
                f"Skipped unsupported shape {type(shape).__name__} in partition {partition_uuid}."
            )

        if runs and bool(getattr(partition, "stop_after", False)):
            runs[-1].stop_after = True

        return runs, tuple(warnings)

    def _collect_layer_opaque_coords(self, layer: object) -> set[tuple[int, int]]:
        """Extracts integer ``(x, y)`` pixel coordinates from a layer's partitions."""
        coords: set[tuple[int, int]] = set()
        partitions = getattr(layer, "partitions", None)
        if not isinstance(partitions, Mapping):
            return coords
        for part in partitions.values():
            route = getattr(part, "route", ())
            for shape in route:
                if _is_rect_shape(shape):
                    coords.add((int(shape.x), int(shape.y)))
        return coords

    def _collect_draft_blocks_from_pairs(
        self,
        layer_plan_pairs: Iterable[tuple[object, LocalLayerPlan]],
    ) -> tuple[list[_DraftBlock], list[str]]:
        """Projects visible layers' local plans into world-space draft blocks."""
        warnings: list[str] = []
        draft_blocks: list[_DraftBlock] = []

        for layer, local_plan in layer_plan_pairs:
            if not _get_layer_visibility(layer) or _get_layer_opacity(layer) <= 0.0:
                continue

            layer_uuid = str(getattr(layer, "uuid", ""))
            warnings.extend(local_plan.warnings)
            if not local_plan.runs:
                continue

            transform = self._build_layer_transform(layer)
            if transform is None:
                warnings.append(f"Skipped layer {layer_uuid or '<unnamed>'} with invalid layout.")
                continue

            params = FillParams.from_obj(getattr(layer, "embroidery_params", None))
            jump_threshold_mm = self.resolve_jump_threshold_mm(params)
            draft_blocks.extend(
                self._transform_and_group_layer_runs(
                    layer_uuid=layer_uuid,
                    local_runs=local_plan.runs,
                    transform=transform,
                    jump_threshold_mm=jump_threshold_mm,
                )
            )
        return draft_blocks, warnings

    def _assemble_from_pairs(
        self,
        layer_plan_pairs: Iterable[tuple[object, LocalLayerPlan]],
        hoop_size_inches: tuple[float, float],
        default_spm: int = 400,
        basting_box: BastingBoxConfig | None = None,
        remove_overlaps: bool = False,
        remove_overlaps_bleed_mm: float = DEFAULT_OVERLAP_BLEED_MM,
    ) -> StitchPlan:
        """Assembles pre-paired ``(layer, LocalLayerPlan)`` items into a ``StitchPlan``."""
        pairs_list = list(layer_plan_pairs)
        hoop_size_mm = (
            float(hoop_size_inches[0]) * INCHES_TO_MM,
            float(hoop_size_inches[1]) * INCHES_TO_MM,
        )
        draft_blocks, warnings = self._collect_draft_blocks_from_pairs(pairs_list)
        if not draft_blocks:
            return StitchPlan(
                hoop_size_mm=hoop_size_mm,
                blocks=[],
                warnings=warnings,
                default_spm=default_spm,
            )

        blocks = self._route_draft_blocks(draft_blocks)
        if remove_overlaps and len(pairs_list) >= 2:
            layer_order: list[str] = []
            layer_coverages: dict[str, set[tuple[int, int]]] = {}
            for layer, _local_plan in pairs_list:
                if not _get_layer_visibility(layer) or _get_layer_opacity(layer) <= 0.0:
                    continue
                layer_uuid = str(getattr(layer, "uuid", ""))
                transform = self._build_layer_transform(layer)
                if not layer_uuid or transform is None:
                    continue
                layer_order.append(layer_uuid)
                coords = self._collect_layer_opaque_coords(layer)
                if coords:
                    props = getattr(layer, "properties", None)
                    px = (
                        getattr(props, "pixel_size", (1.0, 1.0))
                        if props is not None
                        else (1.0, 1.0)
                    )
                    px_mm = (float(px[0]), float(px[1]))
                    layer_coverages[layer_uuid] = build_layer_shrunk_coverage(
                        coords, transform, px_mm, bleed_mm=remove_overlaps_bleed_mm
                    )
            blocks = suppress_hidden_overlaps(blocks, layer_order, layer_coverages)

        if basting_box is not None and basting_box.enabled:
            design_plan = StitchPlan(hoop_size_mm=hoop_size_mm, blocks=blocks)
            design_bounds = design_plan.design_bounds_mm
            if design_bounds is not None:
                basting_block, basting_warning = build_basting_box_block(
                    design_bounds, hoop_size_mm, basting_box, self._thread_matcher
                )
                if basting_warning:
                    warnings.append(basting_warning)
                if basting_block is not None:
                    blocks = [basting_block, *blocks]

        plan = StitchPlan(
            hoop_size_mm=hoop_size_mm,
            blocks=blocks,
            warnings=warnings,
            default_spm=default_spm,
        )
        stats = plan.compute_stats()
        plan.warnings = list(
            collect_stitch_plan_warnings(
                plan,
                stats=stats,
                hoop_size_mm=hoop_size_mm,
            )
        )
        return plan

    def assemble_project(
        self,
        layers: Iterable[object],
        local_plans: Mapping[str, LocalLayerPlan] | None,
        hoop_size_inches: tuple[float, float],
        default_spm: int = 400,
        basting_box: BastingBoxConfig | None = None,
        remove_overlaps: bool = False,
        remove_overlaps_bleed_mm: float = DEFAULT_OVERLAP_BLEED_MM,
    ) -> StitchPlan:
        """Transforms cached local layer plans to world space and routes seams.

        Runs Tier 2 of the pipeline. Projects cached ``LocalLayerPlan`` items
        with each layer's ``LayerTransform``, groups consecutive same-color runs,
        and routes intra-block and cross-layer gaps.

        Args:
            layers: Ordered project layers (painter order).
            local_plans: Optional map ``layer_uuid -> LocalLayerPlan`` from Tier 1,
                or None to digitize all layers inline.
            hoop_size_inches: Target hoop size ``(width, height)`` in inches.
            default_spm: Baseline simulation speed in stitches per minute.
            basting_box: Optional document-level ``BastingBoxConfig``, or None.
            remove_overlaps: When True, suppresses lower-layer stitches hidden
                underneath higher layers (preserving ``remove_overlaps_bleed_mm``).
            remove_overlaps_bleed_mm: Tuck-under margin kept at upper-layer edges.

        Returns:
            Assembled ``StitchPlan`` ready for preview, telemetry, or export.
        """
        cached = local_plans or {}
        pairs: list[tuple[object, LocalLayerPlan]] = []
        for layer in layers:
            if not _get_layer_visibility(layer) or _get_layer_opacity(layer) <= 0.0:
                continue
            layer_uuid = str(getattr(layer, "uuid", ""))
            local_plan = cached.get(layer_uuid)
            if local_plan is None:
                local_plan = self.digitize_local_layer(layer)
            pairs.append((layer, local_plan))
        return self._assemble_from_pairs(
            pairs,
            hoop_size_inches,
            default_spm=default_spm,
            basting_box=basting_box,
            remove_overlaps=remove_overlaps,
            remove_overlaps_bleed_mm=remove_overlaps_bleed_mm,
        )

    def plan_project(
        self,
        layers: Iterable[object],
        hoop_size_inches: tuple[float, float],
        default_spm: int = 400,
        basting_box: BastingBoxConfig | None = None,
        remove_overlaps: bool = False,
        remove_overlaps_bleed_mm: float = DEFAULT_OVERLAP_BLEED_MM,
    ) -> StitchPlan:
        """Runs full Tier-1 and Tier-2 stitch planning across all project layers.

        Args:
            layers: Ordered project layers (painter order).
            hoop_size_inches: Target hoop size ``(width, height)`` in inches.
            default_spm: Baseline simulation speed in stitches per minute.
            basting_box: Optional document-level ``BastingBoxConfig``, or None.
            remove_overlaps: When True, suppresses lower-layer stitches covered
                by higher layers.
            remove_overlaps_bleed_mm: Tuck-under margin kept at upper-layer edges.

        Returns:
            Complete ``StitchPlan`` in world hoop millimeters.
        """
        pairs = [
            (layer, self.digitize_local_layer(layer))
            for layer in layers
            if _get_layer_visibility(layer) and _get_layer_opacity(layer) > 0.0
        ]
        return self._assemble_from_pairs(
            pairs,
            hoop_size_inches,
            default_spm=default_spm,
            basting_box=basting_box,
            remove_overlaps=remove_overlaps,
            remove_overlaps_bleed_mm=remove_overlaps_bleed_mm,
        )

    def route_seam_or_jump(
        self,
        outgoing_stitches: Sequence[Stitch],
        incoming_stitches: Sequence[Stitch],
        outgoing_rect_size_mm: tuple[float, float],
        incoming_rect_size_mm: tuple[float, float],
        jump_threshold_mm: float,
    ) -> tuple[list[Stitch], list[Stitch], bool, bool]:
        """Applies the 3-band seam router between two consecutive same-color stitch lists.

        Args:
            outgoing_stitches: Completed stitches of the previous run.
            incoming_stitches: Planned stitches of the next run.
            outgoing_rect_size_mm: Pixel dimensions ``(w, h)`` for tie-off scaling.
            incoming_rect_size_mm: Pixel dimensions ``(w, h)`` for tie-in scaling.
            jump_threshold_mm: Band 2 / Band 3 threshold in millimeters.

        Returns:
            Tuple ``(updated_outgoing, updated_incoming, trim_before, merged_directly)``.
            Band 1 (``<= 0.35 mm``) sets ``merged_directly=True`` and drops exact
            junction duplicates. Band 2 (``0.35..jump_threshold_mm``) prepends a
            trimless ``StitchCommand.JUMP``. Band 3 (``> jump_threshold_mm``) adds
            tie-off and tie-in locks and sets ``trim_before=True``.
        """
        if not outgoing_stitches or not incoming_stitches:
            return list(outgoing_stitches), list(incoming_stitches), False, False

        end_pt = (outgoing_stitches[-1].x_mm, outgoing_stitches[-1].y_mm)
        start_pt = (incoming_stitches[0].x_mm, incoming_stitches[0].y_mm)
        band = self.classify_gap_band(_dist_mm(end_pt, start_pt), jump_threshold_mm)

        if band == 1:
            trimmed_incoming = (
                list(incoming_stitches[1:])
                if _dist_mm(end_pt, start_pt) < _EXACT_POINT_EPS_MM
                else list(incoming_stitches)
            )
            return list(outgoing_stitches), trimmed_incoming, False, True

        if band == 2:
            jump_stitch = Stitch(start_pt[0], start_pt[1], StitchCommand.JUMP)
            return list(outgoing_stitches), [jump_stitch, *incoming_stitches], False, False

        locked_out = _append_tie_off(outgoing_stitches, outgoing_rect_size_mm)
        locked_in = _prepend_tie_in(incoming_stitches, incoming_rect_size_mm)
        return locked_out, locked_in, True, False

    def _build_layer_transform(self, layer: object) -> LayerTransform | None:
        img_w, img_h = _get_image_size_px(layer)
        if img_w <= 0 or img_h <= 0:
            return None
        props = getattr(layer, "properties", None)
        pos = getattr(props, "position", (0.0, 0.0)) if props is not None else (0.0, 0.0)
        rot = float(getattr(props, "rotation", 0.0)) if props is not None else 0.0
        px = getattr(props, "pixel_size", (1.0, 1.0)) if props is not None else (1.0, 1.0)
        px_mm = (float(px[0]), float(px[1]))
        if px_mm[0] <= 0.0 or px_mm[1] <= 0.0:
            return None
        return LayerTransform.from_layer(
            position_mm=(float(pos[0]), float(pos[1])),
            rotation_deg=rot,
            pixel_size_mm=px_mm,
            image_size_px=(img_w, img_h),
        )

    def _transform_and_group_layer_runs(
        self,
        layer_uuid: str,
        local_runs: Sequence[LocalStitchRun],
        transform: LayerTransform,
        jump_threshold_mm: float,
    ) -> list[_DraftBlock]:
        blocks: list[_DraftBlock] = []
        for local_run in local_runs:
            if not local_run.stitches:
                continue
            color_hex = normalize_hex_color(local_run.color_hex or "#000000")

            world_stitches = [
                Stitch(*transform.local_to_world(s.x_mm, s.y_mm), command=s.command)
                for s in local_run.stitches
            ]
            world_run = LocalStitchRun(
                stitches=world_stitches,
                is_underlay=local_run.is_underlay,
                partition_uuid=local_run.partition_uuid,
                color_hex=color_hex,
                rect_size_mm=local_run.rect_size_mm,
                stop_after=local_run.stop_after,
            )
            if blocks and not blocks[-1].stop_after and blocks[-1].color_hex == color_hex:
                blocks[-1].runs.append(world_run)
                if local_run.stop_after:
                    blocks[-1].stop_after = True
                if local_run.partition_uuid and (
                    not blocks[-1].partition_uuids
                    or blocks[-1].partition_uuids[-1] != local_run.partition_uuid
                ):
                    blocks[-1].partition_uuids.append(local_run.partition_uuid)
                continue

            thread = self._thread_matcher.match(color_hex, preserve_color=True)
            part_uuids = [local_run.partition_uuid] if local_run.partition_uuid else []
            blocks.append(
                _DraftBlock(
                    layer_uuid=layer_uuid,
                    color_hex=color_hex,
                    thread=thread,
                    jump_threshold_mm=jump_threshold_mm,
                    runs=[world_run],
                    partition_uuids=part_uuids,
                    stop_after=local_run.stop_after,
                )
            )
        return blocks

    def _route_draft_blocks(self, draft_blocks: Sequence[_DraftBlock]) -> list[ColorBlock]:
        count = len(draft_blocks)
        need_start_tie_in = [False] * count
        need_end_tie_off = [False] * count
        cross_block_join: list[str | None] = [None] * count

        need_start_tie_in[0] = True
        need_end_tie_off[-1] = True

        # Resolve neighbor boundaries globally first so same-color adjacent layers
        # do not inject spurious tie-off/tie-in locks on Band 1 or Band 2 transitions.
        for idx in range(1, count):
            prev_block = draft_blocks[idx - 1]
            curr_block = draft_blocks[idx]
            if prev_block.color_hex != curr_block.color_hex or prev_block.stop_after:
                need_end_tie_off[idx - 1] = True
                need_start_tie_in[idx] = True
                continue

            end_stitch = prev_block.runs[-1].stitches[-1]
            start_stitch = curr_block.runs[0].stitches[0]
            dist = _dist_mm(
                (end_stitch.x_mm, end_stitch.y_mm),
                (start_stitch.x_mm, start_stitch.y_mm),
            )
            threshold = min(prev_block.jump_threshold_mm, curr_block.jump_threshold_mm)
            band = self.classify_gap_band(dist, threshold)
            if band == 1:
                cross_block_join[idx] = "band1_exact" if dist < _EXACT_POINT_EPS_MM else "band1"
            elif band == 2:
                cross_block_join[idx] = "band2"
            else:
                need_end_tie_off[idx - 1] = True
                need_start_tie_in[idx] = True
                cross_block_join[idx] = "band3"

        result_blocks: list[ColorBlock] = []
        for idx, draft in enumerate(draft_blocks):
            routed_runs = self._route_intra_block_runs(
                draft.runs,
                jump_threshold_mm=draft.jump_threshold_mm,
                add_start_tie_in=need_start_tie_in[idx],
                add_end_tie_off=need_end_tie_off[idx],
                cross_block_mode=cross_block_join[idx],
            )
            result_blocks.append(
                ColorBlock(
                    color_hex=draft.color_hex,
                    thread=draft.thread,
                    runs=routed_runs,
                    layer_uuid=draft.layer_uuid,
                    partition_uuids=tuple(draft.partition_uuids),
                    jump_threshold_mm=draft.jump_threshold_mm,
                    stop_after=draft.stop_after,
                )
            )
        return result_blocks

    def _prepare_first_block_run(
        self,
        first_run: LocalStitchRun,
        add_start_tie_in: bool,
        cross_block_mode: str | None,
    ) -> tuple[list[Stitch], bool, tuple[float, float]]:
        """Applies start tie-in or cross-layer join mode to the first run of a block."""
        first_rect_size = first_run.rect_size_mm or (1.0, 1.0)
        first_stitches = list(first_run.stitches)
        first_trim = False

        if add_start_tie_in:
            first_stitches = _prepend_tie_in(first_stitches, first_rect_size)
        elif cross_block_mode == "band1_exact" and len(first_stitches) > 1:
            # Drop the overlapping entry point across an exact cross-layer Band 1 join.
            first_stitches = first_stitches[1:]

        if cross_block_mode == "band2":
            p0 = first_stitches[0]
            first_stitches = [Stitch(p0.x_mm, p0.y_mm, StitchCommand.JUMP), *first_stitches]
        elif cross_block_mode == "band3":
            first_trim = True

        return first_stitches, first_trim, first_rect_size

    def _route_intra_block_runs(
        self,
        local_runs: Sequence[LocalStitchRun],
        jump_threshold_mm: float,
        add_start_tie_in: bool,
        add_end_tie_off: bool,
        cross_block_mode: str | None,
    ) -> list[StitchRun]:
        """Merges and routes all ``LocalStitchRun`` entries within one ``ColorBlock``."""
        routed: list[StitchRun] = []
        first_run = local_runs[0]
        active_stitches, active_trim, active_rect_size = self._prepare_first_block_run(
            first_run, add_start_tie_in, cross_block_mode
        )
        active_underlay = first_run.is_underlay
        active_partition = first_run.partition_uuid

        for incoming in local_runs[1:]:
            incoming_rect_size = incoming.rect_size_mm or (1.0, 1.0)
            if not active_stitches:
                active_stitches = list(incoming.stitches)
                active_underlay = incoming.is_underlay
                active_partition = incoming.partition_uuid
                active_rect_size = incoming_rect_size
                continue

            # Only the tail stitches affect seam distance, tie-off direction, and merge checks;
            # slicing a bounded suffix avoids O(N^2) list concatenation across long runs.
            tail_len = min(len(active_stitches), 8)
            out_tail, in_stitches, trim_before, merged = self.route_seam_or_jump(
                outgoing_stitches=active_stitches[-tail_len:],
                incoming_stitches=incoming.stitches,
                outgoing_rect_size_mm=active_rect_size,
                incoming_rect_size_mm=incoming_rect_size,
                jump_threshold_mm=jump_threshold_mm,
            )
            active_stitches[-tail_len:] = out_tail
            if not in_stitches:
                continue

            # Keep separate StitchRuns across partition or underlay boundaries so
            # Canvas selection dimming highlights each partition cleanly.
            if (
                merged
                and incoming.partition_uuid == active_partition
                and incoming.is_underlay == active_underlay
            ):
                active_stitches.extend(in_stitches)
                active_rect_size = incoming_rect_size
                continue

            routed.append(
                StitchRun(
                    stitches=active_stitches,
                    trim_before=active_trim,
                    is_underlay=active_underlay,
                    partition_uuid=active_partition,
                )
            )
            active_stitches = in_stitches
            active_trim = trim_before
            active_underlay = incoming.is_underlay
            active_partition = incoming.partition_uuid
            active_rect_size = incoming_rect_size

        if add_end_tie_off and active_stitches:
            active_stitches = _append_tie_off(active_stitches, active_rect_size)

        if active_stitches:
            routed.append(
                StitchRun(
                    stitches=active_stitches,
                    trim_before=active_trim,
                    is_underlay=active_underlay,
                    partition_uuid=active_partition,
                )
            )
        return routed
