# Pixem
# Copyright 2026 - Ricardo Quesada

"""Spatial thread-density estimator for machine embroidery plans.

Measures accumulated sewn thread length (in millimeters) per ``1.0 mm²`` area
sampled on a ``0.25 mm`` grid. Shared between the ``View -> Show Density Map``
canvas overlay and the pre-flight pile-up checker.

Uses a flat 1D dense grid with separable C-accelerated ``map(operator.add, ...)``
box summation for normal design bounds, automatically falling back to a sparse
dictionary accumulator when synthetic coordinates exceed ``_MAX_DENSE_CELLS``.
"""

from __future__ import annotations

import math
import operator
from collections import deque
from dataclasses import dataclass

from .model import StitchCommand, StitchPlan

__all__ = [
    "DEFAULT_PILED_DENSITY_MM",
    "DEFAULT_THICK_DENSITY_MM",
    "DENSITY_CELL_MM",
    "DENSITY_WINDOW_CELLS",
    "DensityCluster",
    "ThreadDensityGrid",
]

DENSITY_CELL_MM: float = 0.25
DENSITY_WINDOW_CELLS: int = 4  # 4 * 0.25 mm = 1.0 mm -> 1.0 mm² window
DEFAULT_THICK_DENSITY_MM: float = 12.0
DEFAULT_PILED_DENSITY_MM: float = 20.0
_SEGMENT_EPS_MM: float = 1e-6
# Cap dense 1D allocation (~32 MB of Python float refs) so huge synthetic
# coordinates fall back safely to the sparse dictionary path.
_MAX_DENSE_CELLS: int = 4_000_000

_NEIGHBORS_8: tuple[tuple[int, int], ...] = (
    (-1, -1),
    (0, -1),
    (1, -1),
    (-1, 0),
    (1, 0),
    (-1, 1),
    (0, 1),
    (1, 1),
)


@dataclass(frozen=True, slots=True)
class DensityCluster:
    """Contiguous region of cells exceeding a density threshold.

    Attributes:
        peak_mm_per_mm2: Maximum thread density within this cluster.
        peak_pos_mm: World coordinate ``(x_mm, y_mm)`` of the cluster peak.
        bounds_mm: Bounding box ``(min_x, min_y, max_x, max_y)`` in millimeters.
        cell_count: Number of ``0.25 mm`` cells in this cluster.
    """

    peak_mm_per_mm2: float
    peak_pos_mm: tuple[float, float]
    bounds_mm: tuple[float, float, float, float]
    cell_count: int


def _accumulate_segment_dda(
    sub_bins: dict[tuple[int, int], float],
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    cell_mm: float,
) -> None:
    """Distributes segment length across crossed ``cell_mm`` grid bins via 2D DDA."""
    dx = x1 - x0
    dy = y1 - y0
    seg_len = math.hypot(dx, dy)
    if seg_len <= _SEGMENT_EPS_MM:
        return

    inv_cell = 1.0 / cell_mm
    gx = math.floor(x0 * inv_cell)
    gy = math.floor(y0 * inv_cell)
    end_gx = math.floor(x1 * inv_cell)
    end_gy = math.floor(y1 * inv_cell)

    if gx == end_gx and gy == end_gy:
        key = (gx, gy)
        sub_bins[key] = sub_bins.get(key, 0.0) + seg_len
        return

    step_x = 1 if dx > 0.0 else (-1 if dx < 0.0 else 0)
    step_y = 1 if dy > 0.0 else (-1 if dy < 0.0 else 0)

    if step_x > 0:
        next_x_mm = (gx + 1) * cell_mm
        t_max_x = (next_x_mm - x0) / dx
        t_delta_x = cell_mm / dx
    elif step_x < 0:
        next_x_mm = gx * cell_mm
        t_max_x = (next_x_mm - x0) / dx
        t_delta_x = -cell_mm / dx
    else:
        t_max_x = math.inf
        t_delta_x = math.inf

    if step_y > 0:
        next_y_mm = (gy + 1) * cell_mm
        t_max_y = (next_y_mm - y0) / dy
        t_delta_y = cell_mm / dy
    elif step_y < 0:
        next_y_mm = gy * cell_mm
        t_max_y = (next_y_mm - y0) / dy
        t_delta_y = -cell_mm / dy
    else:
        t_max_y = math.inf
        t_delta_y = math.inf

    t_curr = 0.0
    # Bound iterations defensively against floating-point edge rounding.
    max_steps = abs(end_gx - gx) + abs(end_gy - gy) + 4
    for _ in range(max_steps):
        if gx == end_gx and gy == end_gy:
            frac = max(0.0, 1.0 - t_curr)
            if frac > 0.0:
                key = (gx, gy)
                sub_bins[key] = sub_bins.get(key, 0.0) + seg_len * frac
            return

        t_next = min(1.0, t_max_x, t_max_y)
        frac = max(0.0, t_next - t_curr)
        if frac > 0.0:
            key = (gx, gy)
            sub_bins[key] = sub_bins.get(key, 0.0) + seg_len * frac
        t_curr = t_next
        if t_curr >= 1.0 - 1e-12:
            return

        if t_max_x <= t_max_y:
            gx += step_x
            t_max_x += t_delta_x
        else:
            gy += step_y
            t_max_y += t_delta_y


def _box_sum_1d(values: list[float], count: int, step: int) -> list[float]:
    """Computes strided ``count``-term box sums via binary doubling in C.

    For every output index ``i`` in ``range(len(values) - (count - 1) * step)``,
    produces ``sum(values[i + k * step] for k in range(count))`` using only
    additions (no subtractions), avoiding floating-point cancellation ghosts on
    empty cells.
    """
    if count <= 1:
        return values

    add = operator.add
    acc: list[float] | None = None
    acc_span = 0
    block = values
    bit = 1
    rem = count
    while rem > 0:
        if rem & 1:
            if acc is None:
                acc = block
            else:
                acc = list(map(add, acc, block[acc_span * step :]))
            acc_span += bit
        rem >>= 1
        if rem > 0:
            block = list(map(add, block, block[bit * step :]))
            bit <<= 1
    return acc if acc is not None else values


def _accumulate_diagonal_dense(
    sub: list[float],
    stride: int,
    ox_off: int,
    oy_off: int,
    px: float,
    py: float,
    pgx: int,
    pgy: int,
    gx1: int,
    gy1: int,
    dx: float,
    dy: float,
    scaled_len: float,
    cell_mm: float,
) -> None:
    """Distributes a diagonal stitch segment into flat 1D ``sub`` via 2D DDA."""
    gx = pgx
    gy = pgy
    if dx > 0.0:
        step_x = 1
        t_max_x = ((gx + 1) * cell_mm - px) / dx
        t_delta_x = cell_mm / dx
    else:
        step_x = -1
        t_max_x = (gx * cell_mm - px) / dx
        t_delta_x = -cell_mm / dx

    if dy > 0.0:
        step_y = 1
        t_max_y = ((gy + 1) * cell_mm - py) / dy
        t_delta_y = cell_mm / dy
    else:
        step_y = -1
        t_max_y = (gy * cell_mm - py) / dy
        t_delta_y = -cell_mm / dy

    t_curr = 0.0
    idx = (gy + oy_off) * stride + (gx + ox_off)
    idx_step_y = step_y * stride
    max_steps = abs(gx1 - gx) + abs(gy1 - gy) + 4
    for _ in range(max_steps):
        if gx == gx1 and gy == gy1:
            frac = 1.0 - t_curr
            if frac > 0.0:
                sub[idx] += scaled_len * frac
            return

        t_next = min(t_max_y, t_max_x)
        t_next = min(t_next, 1.0)
        frac = t_next - t_curr
        if frac > 0.0:
            sub[idx] += scaled_len * frac
        t_curr = t_next
        if t_curr >= 1.0 - 1e-12:
            return

        if t_max_x <= t_max_y:
            gx += step_x
            idx += step_x
            t_max_x += t_delta_x
        else:
            gy += step_y
            idx += idx_step_y
            t_max_y += t_delta_y


def _accumulate_plan_dense(
    plan: StitchPlan,
    sub: list[float],
    stride: int,
    ox_off: int,
    oy_off: int,
    cell_mm: float,
    inv_area: float,
) -> None:
    """Populates flat 1D ``sub`` with scaled sewn thread length per sub-bin."""
    inv_cell = 1.0 / cell_mm
    floor = math.floor
    hypot = math.hypot
    stitch_cmd = StitchCommand.STITCH
    eps = _SEGMENT_EPS_MM

    for block in plan.blocks:
        if block.is_basting:
            continue
        for run in block.runs:
            has_prev = False
            px = 0.0
            py = 0.0
            pgx = 0
            pgy = 0
            for stitch in run.stitches:
                if stitch.command != stitch_cmd:
                    has_prev = False
                    continue

                x1 = stitch.x_mm
                y1 = stitch.y_mm
                gx1 = floor(x1 * inv_cell)
                gy1 = floor(y1 * inv_cell)

                if has_prev:
                    dx = x1 - px
                    dy = y1 - py
                    if pgx == gx1 and pgy == gy1:
                        seg_len = hypot(dx, dy)
                        if seg_len > eps:
                            sub[(pgy + oy_off) * stride + (pgx + ox_off)] += seg_len * inv_area
                    elif pgy == gy1:
                        seg_len = abs(dx) if dy == 0.0 else hypot(dx, dy)
                        if seg_len > eps:
                            row_off = (pgy + oy_off) * stride + ox_off
                            if dx > 0.0:
                                rate = (seg_len * inv_area) / dx
                                step_len = cell_mm * rate
                                first_d = (pgx + 1) * cell_mm - px
                                if first_d > 0.0:
                                    sub[row_off + pgx] += first_d * rate
                                for idx in range(row_off + pgx + 1, row_off + gx1):
                                    sub[idx] += step_len
                                last_d = x1 - gx1 * cell_mm
                                if last_d > 0.0:
                                    sub[row_off + gx1] += last_d * rate
                            else:
                                rate = (-seg_len * inv_area) / dx
                                step_len = cell_mm * rate
                                first_d = px - pgx * cell_mm
                                if first_d > 0.0:
                                    sub[row_off + pgx] += first_d * rate
                                for idx in range(row_off + gx1 + 1, row_off + pgx):
                                    sub[idx] += step_len
                                last_d = (gx1 + 1) * cell_mm - x1
                                if last_d > 0.0:
                                    sub[row_off + gx1] += last_d * rate
                    elif pgx == gx1:
                        seg_len = abs(dy) if dx == 0.0 else hypot(dx, dy)
                        if seg_len > eps:
                            col_idx = pgx + ox_off
                            idx0 = (pgy + oy_off) * stride + col_idx
                            idx1 = (gy1 + oy_off) * stride + col_idx
                            if dy > 0.0:
                                rate = (seg_len * inv_area) / dy
                                step_len = cell_mm * rate
                                first_d = (pgy + 1) * cell_mm - py
                                if first_d > 0.0:
                                    sub[idx0] += first_d * rate
                                for idx in range(idx0 + stride, idx1, stride):
                                    sub[idx] += step_len
                                last_d = y1 - gy1 * cell_mm
                                if last_d > 0.0:
                                    sub[idx1] += last_d * rate
                            else:
                                rate = (-seg_len * inv_area) / dy
                                step_len = cell_mm * rate
                                first_d = py - pgy * cell_mm
                                if first_d > 0.0:
                                    sub[idx0] += first_d * rate
                                for idx in range(idx1 + stride, idx0, stride):
                                    sub[idx] += step_len
                                last_d = (gy1 + 1) * cell_mm - y1
                                if last_d > 0.0:
                                    sub[idx1] += last_d * rate
                    else:
                        seg_len = hypot(dx, dy)
                        if seg_len > eps:
                            _accumulate_diagonal_dense(
                                sub,
                                stride,
                                ox_off,
                                oy_off,
                                px,
                                py,
                                pgx,
                                pgy,
                                gx1,
                                gy1,
                                dx,
                                dy,
                                seg_len * inv_area,
                                cell_mm,
                            )

                px = x1
                py = y1
                pgx = gx1
                pgy = gy1
                has_prev = True


def _build_clusters_from_hot_map(
    hot_map: dict[tuple[int, int], float],
    cell_mm: float,
    max_clusters: int,
) -> list[DensityCluster]:
    """Groups 8-connected cells in ``hot_map`` into peak-sorted ``DensityCluster``s."""
    if not hot_map:
        return []

    visited: set[tuple[int, int]] = set()
    clusters: list[DensityCluster] = []

    for start_cell in hot_map:
        if start_cell in visited:
            continue
        queue: deque[tuple[int, int]] = deque([start_cell])
        visited.add(start_cell)

        peak_val = -1.0
        peak_cell = start_cell
        min_gx = start_cell[0]
        max_gx = start_cell[0]
        min_gy = start_cell[1]
        max_gy = start_cell[1]
        count = 0

        while queue:
            cx, cy = queue.popleft()
            val = hot_map[(cx, cy)]
            count += 1
            if val > peak_val:
                peak_val = val
                peak_cell = (cx, cy)
            min_gx = min(min_gx, cx)
            max_gx = max(max_gx, cx)
            min_gy = min(min_gy, cy)
            max_gy = max(max_gy, cy)

            for dx, dy in _NEIGHBORS_8:
                nxt = (cx + dx, cy + dy)
                if nxt in hot_map and nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)

        clusters.append(
            DensityCluster(
                peak_mm_per_mm2=peak_val,
                peak_pos_mm=(
                    (peak_cell[0] + 0.5) * cell_mm,
                    (peak_cell[1] + 0.5) * cell_mm,
                ),
                bounds_mm=(
                    min_gx * cell_mm,
                    min_gy * cell_mm,
                    (max_gx + 1) * cell_mm,
                    (max_gy + 1) * cell_mm,
                ),
                cell_count=count,
            )
        )

    clusters.sort(key=lambda item: (-item.peak_mm_per_mm2, -item.cell_count))
    return clusters[:max_clusters]


class ThreadDensityGrid:
    """Spatial ``0.25 mm`` grid storing sewn thread ``mm / mm²`` density."""

    def __init__(
        self,
        window_values: dict[tuple[int, int], float],
        *,
        cell_mm: float = DENSITY_CELL_MM,
        window_cells: int = DENSITY_WINDOW_CELLS,
    ):
        """Initializes the grid from pre-aggregated ``1.0 mm²`` cell values.

        Args:
            window_values: Mapping from ``(gx, gy)`` cell index to total thread
                length (in mm) within the ``1.0 mm²`` neighborhood centered on
                ``(gx, gy)``.
            cell_mm: Width and height of one sample cell in millimeters.
            window_cells: Side length of the square aggregation kernel in cells.
        """
        self._cell_mm = cell_mm
        self._window_cells = window_cells
        self._values: dict[tuple[int, int], float] = window_values
        self._dense: list[float] | None = None
        self._origin_x: int = 0
        self._origin_y: int = 0
        self._width: int = 0
        self._height: int = 0
        self._stride: int = 0
        self._sample_count: int = len(window_values)

        peak_val = 0.0
        peak_cell: tuple[int, int] | None = None
        for cell, val in window_values.items():
            if val > peak_val:
                peak_val = val
                peak_cell = cell

        self._peak_mm_per_mm2 = peak_val
        self._peak_pos_mm: tuple[float, float] | None = (
            ((peak_cell[0] + 0.5) * cell_mm, (peak_cell[1] + 0.5) * cell_mm)
            if peak_cell is not None
            else None
        )

    @classmethod
    def _from_dense(
        cls,
        dense: list[float],
        *,
        origin_x: int,
        origin_y: int,
        width: int,
        height: int,
        stride: int,
        cell_mm: float,
        window_cells: int,
    ) -> ThreadDensityGrid:
        """Constructs a ``ThreadDensityGrid`` backed by a flat 1D dense buffer."""
        peak_val = max(dense) if dense else 0.0
        if peak_val <= 0.0:
            return cls({}, cell_mm=cell_mm, window_cells=window_cells)

        grid = cls.__new__(cls)
        grid._cell_mm = cell_mm
        grid._window_cells = window_cells
        grid._values = {}
        grid._dense = dense
        grid._origin_x = origin_x
        grid._origin_y = origin_y
        grid._width = width
        grid._height = height
        grid._stride = stride
        # Tail padding columns are guaranteed 0.0, so counting non-zeros is exact.
        grid._sample_count = len(dense) - dense.count(0.0)
        grid._peak_mm_per_mm2 = peak_val
        peak_idx = dense.index(peak_val)
        peak_iy, peak_ix = divmod(peak_idx, stride)
        grid._peak_pos_mm = (
            (origin_x + peak_ix + 0.5) * cell_mm,
            (origin_y + peak_iy + 0.5) * cell_mm,
        )
        return grid

    @classmethod
    def _from_plan_sparse(
        cls,
        plan: StitchPlan,
        *,
        cell_mm: float,
        window_cells: int,
    ) -> ThreadDensityGrid:
        """Sparse dictionary fallback when design bounds exceed ``_MAX_DENSE_CELLS``."""
        sub_bins: dict[tuple[int, int], float] = {}
        for block in plan.blocks:
            if block.is_basting:
                continue
            for run in block.runs:
                prev_pt: tuple[float, float] | None = None
                for stitch in run.stitches:
                    if stitch.command != StitchCommand.STITCH:
                        prev_pt = None
                        continue
                    curr_pt = (stitch.x_mm, stitch.y_mm)
                    if prev_pt is not None:
                        _accumulate_segment_dda(
                            sub_bins, prev_pt[0], prev_pt[1], curr_pt[0], curr_pt[1], cell_mm
                        )
                    prev_pt = curr_pt

        if not sub_bins:
            return cls({}, cell_mm=cell_mm, window_cells=window_cells)

        half_lo = (window_cells - 1) // 2
        half_hi = window_cells - 1 - half_lo
        area_mm2 = (window_cells * cell_mm) ** 2
        inv_area = 1.0 / area_mm2 if area_mm2 > 0.0 else 1.0

        window_totals: dict[tuple[int, int], float] = {}
        offsets = range(-half_hi, half_lo + 1)
        for (bx, by), length_mm in sub_bins.items():
            scaled = length_mm * inv_area
            for oy in offsets:
                wy = by + oy
                for ox in offsets:
                    key = (bx + ox, wy)
                    window_totals[key] = window_totals.get(key, 0.0) + scaled

        return cls(window_totals, cell_mm=cell_mm, window_cells=window_cells)

    @classmethod
    def from_plan(
        cls,
        plan: StitchPlan | None,
        *,
        cell_mm: float = DENSITY_CELL_MM,
        window_cells: int = DENSITY_WINDOW_CELLS,
    ) -> ThreadDensityGrid:
        """Computes a ``ThreadDensityGrid`` across all non-basting stitches in ``plan``.

        Args:
            plan: Source ``StitchPlan``, or None for an empty grid.
            cell_mm: Grid sample spacing in millimeters (default ``0.25``).
            window_cells: Kernel size in cells (default ``4`` -> ``1.0 mm²``).

        Returns:
            Populated ``ThreadDensityGrid`` instance.
        """
        if plan is None or not plan.blocks or cell_mm <= 0.0 or window_cells <= 0:
            return cls({}, cell_mm=cell_mm, window_cells=window_cells)

        design_bounds = plan.design_bounds_mm
        if design_bounds is None:
            return cls({}, cell_mm=cell_mm, window_cells=window_cells)

        min_x, min_y, max_x, max_y = design_bounds
        inv_cell = 1.0 / cell_mm
        sub_min_x = math.floor(min_x * inv_cell)
        sub_max_x = math.floor(max_x * inv_cell)
        sub_min_y = math.floor(min_y * inv_cell)
        sub_max_y = math.floor(max_y * inv_cell)

        pad = window_cells - 1
        half_lo = pad // 2
        half_hi = pad - half_lo

        sub_w = sub_max_x - sub_min_x + 1
        sub_h = sub_max_y - sub_min_y + 1
        win_w = sub_w + pad
        win_h = sub_h + pad
        stride = win_w + pad
        total_cells = stride * (win_h + pad)

        if total_cells > _MAX_DENSE_CELLS:
            return cls._from_plan_sparse(plan, cell_mm=cell_mm, window_cells=window_cells)

        area_mm2 = (window_cells * cell_mm) ** 2
        inv_area = 1.0 / area_mm2 if area_mm2 > 0.0 else 1.0

        sub = [0.0] * total_cells
        _accumulate_plan_dense(
            plan,
            sub,
            stride,
            pad - sub_min_x,
            pad - sub_min_y,
            cell_mm,
            inv_area,
        )

        # Separable 1D horizontal + vertical box sums over zero-padded rows/cols.
        hsum = _box_sum_1d(sub, window_cells, 1)
        wsum = _box_sum_1d(hsum, window_cells, stride)

        return cls._from_dense(
            wsum,
            origin_x=sub_min_x - half_hi,
            origin_y=sub_min_y - half_hi,
            width=win_w,
            height=win_h,
            stride=stride,
            cell_mm=cell_mm,
            window_cells=window_cells,
        )

    @property
    def cell_mm(self) -> float:
        """Grid sample resolution in millimeters."""
        return self._cell_mm

    @property
    def window_cells(self) -> int:
        """Side length of the square aggregation kernel in cells."""
        return self._window_cells

    @property
    def peak_mm_per_mm2(self) -> float:
        """Highest thread density in ``mm / mm²`` anywhere in the design."""
        return self._peak_mm_per_mm2

    @property
    def peak_pos_mm(self) -> tuple[float, float] | None:
        """World ``(x_mm, y_mm)`` center of the densest cell, or None if empty."""
        return self._peak_pos_mm

    @property
    def sample_count(self) -> int:
        """Total number of populated density grid samples."""
        return self._sample_count

    def density_at_cell(self, gx: int, gy: int) -> float:
        """Returns thread density ``mm / mm²`` at integer cell ``(gx, gy)``."""
        dense = self._dense
        if dense is not None:
            ix = gx - self._origin_x
            iy = gy - self._origin_y
            if 0 <= ix < self._width and 0 <= iy < self._height:
                return dense[iy * self._stride + ix]
            return 0.0
        return self._values.get((gx, gy), 0.0)

    def cells_over(self, threshold_mm: float) -> list[tuple[int, int, float]]:
        """Returns ``(gx, gy, density_mm)`` cells strictly above ``threshold_mm``.

        Sorted by ``(gy, gx)`` so renderers can merge contiguous horizontal spans
        in a single linear pass.
        """
        dense = self._dense
        if dense is not None:
            eff_thresh = max(threshold_mm, 0.0)
            if self._peak_mm_per_mm2 <= eff_thresh:
                return []
            hot: list[tuple[int, int, float]] = []
            origin_x = self._origin_x
            origin_y = self._origin_y
            width = self._width
            stride = self._stride
            for iy in range(self._height):
                row_start = iy * stride
                row = dense[row_start : row_start + width]
                if max(row) <= eff_thresh:
                    continue
                gy = origin_y + iy
                for ix, val in enumerate(row):
                    if val > eff_thresh:
                        hot.append((origin_x + ix, gy, val))
            return hot

        hot = [(gx, gy, val) for (gx, gy), val in self._values.items() if val > threshold_mm]
        hot.sort(key=lambda item: (item[1], item[0]))
        return hot

    def count_over(self, threshold_mm: float) -> int:
        """Returns the number of grid cells strictly exceeding ``threshold_mm``."""
        dense = self._dense
        if dense is not None:
            if threshold_mm < 0.0:
                return self._sample_count
            if self._peak_mm_per_mm2 <= threshold_mm:
                return 0
            return sum(1 for val in dense if val > threshold_mm)
        return sum(1 for val in self._values.values() if val > threshold_mm)

    def clusters_over(
        self,
        threshold_mm: float,
        *,
        max_clusters: int = 50,
    ) -> list[DensityCluster]:
        """Groups 8-connected cells above ``threshold_mm`` into hotspot clusters.

        Args:
            threshold_mm: Minimum ``mm / mm²`` density threshold.
            max_clusters: Maximum number of worst clusters returned.

        Returns:
            List of ``DensityCluster`` objects ordered by descending peak density.
        """
        dense = self._dense
        if dense is not None:
            eff_thresh = max(threshold_mm, 0.0)
            if self._peak_mm_per_mm2 <= eff_thresh:
                return []
            hot_map: dict[tuple[int, int], float] = {}
            origin_x = self._origin_x
            origin_y = self._origin_y
            width = self._width
            stride = self._stride
            for iy in range(self._height):
                row_start = iy * stride
                row = dense[row_start : row_start + width]
                if max(row) <= eff_thresh:
                    continue
                gy = origin_y + iy
                for ix, val in enumerate(row):
                    if val > eff_thresh:
                        hot_map[(origin_x + ix, gy)] = val
            return _build_clusters_from_hot_map(hot_map, self._cell_mm, max_clusters)

        hot_map = {cell: val for cell, val in self._values.items() if val > threshold_mm}
        return _build_clusters_from_hot_map(hot_map, self._cell_mm, max_clusters)
