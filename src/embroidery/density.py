# Pixem
# Copyright 2026 - Ricardo Quesada

"""Sparse spatial thread-density estimator for machine embroidery plans.

Measures accumulated sewn thread length (in millimeters) per ``1.0 mm²`` area
sampled on a ``0.25 mm`` grid. Shared between the ``View -> Show Density Map``
canvas overlay and the pre-flight pile-up checker.
"""

from __future__ import annotations

import math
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


class ThreadDensityGrid:
    """Sparse ``0.25 mm`` spatial grid storing sewn thread ``mm / mm²`` density."""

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
        self._values = window_values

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
        if plan is None or not plan.blocks:
            return cls({}, cell_mm=cell_mm, window_cells=window_cells)

        sub_bins: dict[tuple[int, int], float] = {}
        for block in plan.coalesced_export_blocks():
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

        # Accumulate each populated 0.25 mm sub-bin into every 1.0 mm² window that covers it.
        # Window centered at (cx, cy) covers [cx - half_lo, cx + half_hi] in both axes.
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

    @property
    def cell_mm(self) -> float:
        """Grid sample resolution in millimeters."""
        return self._cell_mm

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
        return len(self._values)

    def density_at_cell(self, gx: int, gy: int) -> float:
        """Returns thread density ``mm / mm²`` at integer cell ``(gx, gy)``."""
        return self._values.get((gx, gy), 0.0)

    def cells_over(self, threshold_mm: float) -> list[tuple[int, int, float]]:
        """Returns ``(gx, gy, density_mm)`` cells strictly above ``threshold_mm``.

        Sorted by ``(gy, gx)`` so renderers can merge contiguous horizontal spans
        in a single linear pass.
        """
        hot = [(gx, gy, val) for (gx, gy), val in self._values.items() if val > threshold_mm]
        hot.sort(key=lambda item: (item[1], item[0]))
        return hot

    def count_over(self, threshold_mm: float) -> int:
        """Returns the number of grid cells strictly exceeding ``threshold_mm``."""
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
        hot_map = {cell: val for cell, val in self._values.items() if val > threshold_mm}
        if not hot_map:
            return []

        visited: set[tuple[int, int]] = set()
        clusters: list[DensityCluster] = []
        cell_mm = self._cell_mm
        neighbors = (
            (-1, -1),
            (0, -1),
            (1, -1),
            (-1, 0),
            (1, 0),
            (-1, 1),
            (0, 1),
            (1, 1),
        )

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

                for dx, dy in neighbors:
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
