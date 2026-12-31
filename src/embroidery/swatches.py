# Pixem
# Copyright 2026 - Ricardo Quesada

"""Pure-Python parameter stepping and grid layout math for Test Swatches."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from enum import StrEnum

from .model import FillParams

__all__ = [
    "FILL_METHOD_SWATCH_LABELS",
    "SwatchCell",
    "SwatchParameter",
    "SwatchSpec",
    "build_swatch_cells",
]


class SwatchParameter(StrEnum):
    """Embroidery parameter stepped across a test-swatch grid."""

    ROW_SPACING = "row_spacing_mm"
    PULL_COMPENSATION = "pull_compensation_mm"
    FILL_METHOD = "fill_method"


FILL_METHOD_SWATCH_LABELS: tuple[tuple[str, str], ...] = (
    ("contour_fill", "CONT"),
    ("auto_fill", "AUTO"),
    ("circular_fill", "CIRC"),
    ("legacy_fill", "LEGC"),
    ("cross_stitch", "X-ST"),
)


@dataclass(frozen=True, slots=True)
class SwatchSpec:
    """Configuration defining a stepped test-swatch sheet.

    Attributes:
        parameter: Which parameter varies across the grid.
        start_value: Starting numeric value (for spacing / pull compensation).
        end_value: Ending numeric value (for spacing / pull compensation).
        steps: Number of swatches to generate (``2..8``, ignored for ``FILL_METHOD``).
        columns: Maximum swatches per row before wrapping.
        gap_mm: Spacing between adjacent swatches in millimeters.
        include_labels: Whether to place PETSCII bitmap text labels below each swatch.
    """

    parameter: SwatchParameter = SwatchParameter.ROW_SPACING
    start_value: float = 0.25
    end_value: float = 0.50
    steps: int = 4
    columns: int = 3
    gap_mm: float = 6.0
    include_labels: bool = True


@dataclass(frozen=True, slots=True)
class SwatchCell:
    """Computed placement, label, and ``FillParams`` for one test swatch."""

    index: int
    label: str
    params: FillParams
    position_mm: tuple[float, float]
    label_position_mm: tuple[float, float]


def build_swatch_cells(
    base_params: FillParams,
    swatch_size_mm: tuple[float, float],
    hoop_size_mm: tuple[float, float],
    spec: SwatchSpec,
    *,
    label_height_mm: float = 6.0,
) -> tuple[list[SwatchCell], tuple[float, float]]:
    """Computes centered grid placements and stepped ``FillParams`` for each swatch.

    Args:
        base_params: Baseline ``FillParams`` copied for every swatch.
        swatch_size_mm: Physical ``(width_mm, height_mm)`` of one swatch motif.
        hoop_size_mm: Active hoop ``(width_mm, height_mm)`` for centering.
        spec: ``SwatchSpec`` controlling parameter range, columns, and labels.
        label_height_mm: Vertical space reserved under each swatch for PETSCII text.

    Returns:
        Tuple ``(cells, total_sheet_size_mm)``.
    """
    entries: list[tuple[str, FillParams]] = []
    if spec.parameter == SwatchParameter.FILL_METHOD:
        for method_key, short_label in FILL_METHOD_SWATCH_LABELS:
            entries.append((short_label, replace(base_params, fill_method=method_key)))
    else:
        count = max(2, min(8, int(spec.steps)))
        for i in range(count):
            t = i / (count - 1)
            val = round(spec.start_value + t * (spec.end_value - spec.start_value), 2)
            if spec.parameter == SwatchParameter.ROW_SPACING:
                clamped = max(0.15, min(2.0, val))
                entries.append((f"{clamped:.2f}", replace(base_params, row_spacing_mm=clamped)))
            else:
                clamped = max(0.0, min(5.0, val))
                entries.append(
                    (f"{clamped:.2f}", replace(base_params, pull_compensation_mm=clamped))
                )

    sw_w, sw_h = max(1.0, swatch_size_mm[0]), max(1.0, swatch_size_mm[1])
    cols = max(1, min(len(entries), int(spec.columns)))
    rows = math.ceil(len(entries) / cols)
    gap = max(1.0, float(spec.gap_mm))
    label_pad = (label_height_mm + 2.0) if spec.include_labels else 0.0

    cell_w = sw_w
    cell_h = sw_h + label_pad
    total_w = cols * cell_w + (cols - 1) * gap
    total_h = rows * cell_h + (rows - 1) * gap

    origin_x = (hoop_size_mm[0] - total_w) * 0.5
    origin_y = (hoop_size_mm[1] - total_h) * 0.5

    cells: list[SwatchCell] = []
    for idx, (label, params) in enumerate(entries):
        col = idx % cols
        row = idx // cols
        x_mm = round(origin_x + col * (cell_w + gap), 2)
        y_mm = round(origin_y + row * (cell_h + gap), 2)
        label_y_mm = round(y_mm + sw_h + 1.5, 2)
        cells.append(
            SwatchCell(
                index=idx,
                label=label,
                params=params,
                position_mm=(x_mm, y_mm),
                label_position_mm=(x_mm, label_y_mm),
            )
        )
    return cells, (round(total_w, 2), round(total_h, 2))
