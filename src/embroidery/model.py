# Pixem
# Copyright 2025 - Ricardo Quesada

"""Machine-independent stitch planning data structures and statistics.

Defines the immutable domain models, export exceptions, Brother PES/PEC capacity
constants, and canonical warning builders shared across planning, preview, UI,
and export.
"""

import math
from dataclasses import dataclass, field
from enum import IntEnum, auto
from typing import Any

_HOOP_BOUNDARY_EPSILON_MM = 1e-6

# Brother PEC/PES 128-byte color-index table holds 1 count byte + 127 stop indices;
# above 127 stops, PES/PEC headers truncate thread tables, while PEC's 8-bit
# color-change counter (0..255) hard-fails in pystitch at > 255 changes (>= 257 stops).
PES_MAX_COLOR_STOPS: int = 127
PES_MAX_COLOR_CHANGES: int = 255
PES_MAX_ENCODER_COLOR_STOPS: int = PES_MAX_COLOR_CHANGES + 1


class StitchCommand(IntEnum):
    """Machine-independent stitch action executed after moving to (x_mm, y_mm)."""

    STITCH = auto()
    JUMP = auto()
    TRIM = auto()


@dataclass(frozen=True, slots=True)
class Stitch:
    """Single needle coordinate in millimeters (hoop-world or layer-local, Y-down)."""

    x_mm: float
    y_mm: float
    command: StitchCommand = StitchCommand.STITCH


@dataclass(frozen=True, slots=True)
class ThreadSpec:
    """Thread metadata linking Pixem partition hex colors to chart entries."""

    hex_color: str
    rgb: tuple[int, int, int]
    name: str
    catalog_number: str | None = None
    brand: str | None = "Brother Embroidery"
    chart: str | None = "PEC"


@dataclass(frozen=True, slots=True)
class PixelRect:
    """Pure-Python axis-aligned pixel rectangle in layer-local millimeters."""

    x: int
    y: int
    width_mm: float
    height_mm: float

    @property
    def x0(self) -> float:
        return self.x * self.width_mm

    @property
    def y0(self) -> float:
        return self.y * self.height_mm

    @property
    def x1(self) -> float:
        return (self.x + 1) * self.width_mm

    @property
    def y1(self) -> float:
        return (self.y + 1) * self.height_mm

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x1, self.y1)

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x + 0.5) * self.width_mm, (self.y + 0.5) * self.height_mm)


@dataclass(frozen=True, slots=True)
class FillParams:
    """Pure-Python embroidery digitization parameters (duck-types EmbroideryParameters)."""

    pull_compensation_mm: float = 0.0
    max_stitch_length_mm: float = 1000.0
    fill_method: str = "contour_fill"
    odd_pixel_angle_degrees: int = 0
    even_pixel_angle_degrees: int = 90
    min_jump_stitch_length_mm: float = 0.0
    fill_underlay: bool = True
    row_spacing_mm: float = 0.25
    cross_stitch_passes: int = 1

    @classmethod
    def from_obj(cls, params: Any) -> "FillParams":
        """Normalize a ``FillParams`` or duck-typed ``EmbroideryParameters`` object.

        Duck-typing decouples the pure-Python ``embroidery`` package from Qt-heavy
        ``layer.py`` objects and worker-thread snapshot structures.

        Args:
            params: Source parameter object, or None to use defaults.

        Returns:
            Immutable ``FillParams`` instance.
        """
        if isinstance(params, cls):
            return params
        return cls(
            pull_compensation_mm=float(getattr(params, "pull_compensation_mm", 0.0)),
            max_stitch_length_mm=float(getattr(params, "max_stitch_length_mm", 1000.0)),
            fill_method=str(getattr(params, "fill_method", "contour_fill")),
            odd_pixel_angle_degrees=int(getattr(params, "odd_pixel_angle_degrees", 0)),
            even_pixel_angle_degrees=int(getattr(params, "even_pixel_angle_degrees", 90)),
            min_jump_stitch_length_mm=float(getattr(params, "min_jump_stitch_length_mm", 0.0)),
            fill_underlay=bool(getattr(params, "fill_underlay", True)),
            row_spacing_mm=float(getattr(params, "row_spacing_mm", 0.25)),
            cross_stitch_passes=int(getattr(params, "cross_stitch_passes", 1)),
        )


@dataclass(slots=True)
class StitchRun:
    """Contiguous thread path within one partition sewn without a thread cut."""

    stitches: list[Stitch]
    trim_before: bool = False
    is_underlay: bool = False
    partition_uuid: str | None = None


@dataclass(slots=True)
class LocalStitchRun:
    """Layer-local stitch path cached in Tier 1 prior to LayerTransform projection."""

    stitches: list[Stitch]
    is_underlay: bool = False
    partition_uuid: str | None = None
    color_hex: str | None = None
    rect_size_mm: tuple[float, float] | None = None


@dataclass(slots=True)
class ColorBlock:
    """Consecutive StitchRuns within one layer sharing a physical thread color."""

    color_hex: str
    thread: ThreadSpec
    runs: list[StitchRun]
    layer_uuid: str | None = None
    partition_uuids: tuple[str, ...] = ()
    jump_threshold_mm: float = 3.0

    @property
    def needle_stitch_count(self) -> int:
        """Count needle penetrations (StitchCommand.STITCH) in this block."""
        return sum(
            1
            for run in self.runs
            for stitch in run.stitches
            if stitch.command == StitchCommand.STITCH
        )


class EmbroideryExportError(RuntimeError):
    """Typed error surfaced cleanly to MainWindow and MCP on export failures."""


class EmptyStitchPlanError(EmbroideryExportError):
    """Raised before invoking pystitch when a plan contains zero stitches."""


class TooManyColorChangesError(EmbroideryExportError):
    """Raised when coalesced color stops exceed target machine format capacity."""


@dataclass(frozen=True, slots=True)
class StitchStats:
    """Summary metrics surfaced in MainWindow status bar and StitchPlayerWidget."""

    total_stitches: int
    total_trims: int
    total_jumps: int
    color_changes: int
    total_thread_length_mm: float
    estimated_duration_sec: float
    bounds_mm: tuple[float, float, float, float] | None
    exceeds_hoop: bool


@dataclass(slots=True)
class StitchPlan:
    """Complete multi-layer, multi-color digitized plan ready for preview or export."""

    hoop_size_mm: tuple[float, float]
    blocks: list[ColorBlock] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    default_spm: int = 400
    _cached_stats: StitchStats | None = field(default=None, init=False, repr=False, compare=False)
    _cached_stats_key: tuple[Any, ...] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def coalesced_export_blocks(self) -> list[ColorBlock]:
        """Concatenate adjacent equal-color blocks without mutating ``self.blocks``.

        Per-layer ``ColorBlock`` boundaries stay intact on ``self.blocks`` so
        ``Canvas`` can apply live drag deltas and Tier-2 caching per layer.
        Export and telemetry coalesce consecutive identical colors across layers
        to avoid redundant machine trims and color stops.

        Returns:
            New list of non-empty ``ColorBlock`` instances with consecutive
            equal-color blocks merged.
        """
        coalesced: list[ColorBlock] = []
        for block in self.blocks:
            if block.needle_stitch_count <= 0:
                continue
            non_empty_runs = [run for run in block.runs if run.stitches]

            if coalesced and coalesced[-1].color_hex.lower() == block.color_hex.lower():
                prev = coalesced[-1]
                prev.runs.extend(non_empty_runs)
                prev.partition_uuids = tuple(
                    dict.fromkeys((*prev.partition_uuids, *block.partition_uuids))
                )
                prev.jump_threshold_mm = min(prev.jump_threshold_mm, block.jump_threshold_mm)
                # Clear single-layer ownership when runs from different layers merge.
                if prev.layer_uuid != block.layer_uuid:
                    prev.layer_uuid = None
                continue

            coalesced.append(
                ColorBlock(
                    color_hex=block.color_hex,
                    thread=block.thread,
                    runs=non_empty_runs,
                    layer_uuid=block.layer_uuid,
                    partition_uuids=block.partition_uuids,
                    jump_threshold_mm=block.jump_threshold_mm,
                )
            )
        return coalesced

    def compute_stats(self) -> StitchStats:
        """Compute aggregate stitch, trim, jump, thread-length, and bounds metrics.

        Operates on ``coalesced_export_blocks()`` so status telemetry matches
        actual machine output 1:1.

        Returns:
            Immutable ``StitchStats`` summary for the plan.
        """
        cache_key = (
            self.hoop_size_mm,
            self.default_spm,
            len(self.blocks),
            tuple((id(b), len(b.runs), b.color_hex) for b in self.blocks),
        )
        if self._cached_stats is not None and self._cached_stats_key == cache_key:
            return self._cached_stats

        coalesced = self.coalesced_export_blocks()
        total_stitches = 0
        total_trims = 0
        total_jumps = 0
        total_thread_length_mm = 0.0

        min_x = math.inf
        min_y = math.inf
        max_x = -math.inf
        max_y = -math.inf

        for block in coalesced:
            prev_pos: tuple[float, float] | None = None
            non_empty_idx = 0
            for run in block.runs:
                if not run.stitches:
                    continue
                if run.trim_before:
                    if non_empty_idx > 0:
                        total_trims += 1
                    # Reset thread-length anchor across trims so jump distance is excluded.
                    prev_pos = None
                non_empty_idx += 1

                for stitch in run.stitches:
                    if stitch.command == StitchCommand.STITCH:
                        total_stitches += 1
                        if prev_pos is not None:
                            total_thread_length_mm += math.hypot(
                                stitch.x_mm - prev_pos[0], stitch.y_mm - prev_pos[1]
                            )
                        prev_pos = (stitch.x_mm, stitch.y_mm)
                        min_x = min(min_x, stitch.x_mm)
                        min_y = min(min_y, stitch.y_mm)
                        max_x = max(max_x, stitch.x_mm)
                        max_y = max(max_y, stitch.y_mm)
                        continue

                    if stitch.command == StitchCommand.JUMP:
                        total_jumps += 1
                    elif stitch.command == StitchCommand.TRIM:
                        total_trims += 1
                    prev_pos = None

        color_changes = max(0, len(coalesced) - 1)
        if total_stitches == 0:
            stats = StitchStats(
                total_stitches=0,
                total_trims=total_trims,
                total_jumps=total_jumps,
                color_changes=0,
                total_thread_length_mm=0.0,
                estimated_duration_sec=0.0,
                bounds_mm=None,
                exceeds_hoop=False,
            )
            self._cached_stats_key = cache_key
            self._cached_stats = stats
            return stats

        spm = max(1, self.default_spm)
        # Estimate machine time: needle run at default_spm + 2s/trim + 10s/color change.
        estimated_duration_sec = (
            (total_stitches / spm) * 60.0 + total_trims * 2.0 + color_changes * 10.0
        )
        bounds_mm = (min_x, min_y, max_x, max_y)
        exceeds_hoop = _exceeds_hoop_bounds(bounds_mm, self.hoop_size_mm)
        stats = StitchStats(
            total_stitches=total_stitches,
            total_trims=total_trims,
            total_jumps=total_jumps,
            color_changes=color_changes,
            total_thread_length_mm=total_thread_length_mm,
            estimated_duration_sec=estimated_duration_sec,
            bounds_mm=bounds_mm,
            exceeds_hoop=exceeds_hoop,
        )
        self._cached_stats_key = cache_key
        self._cached_stats = stats
        return stats


def _exceeds_hoop_bounds(
    bounds_mm: tuple[float, float, float, float] | None,
    hoop_size_mm: tuple[float, float],
) -> bool:
    """Return True if design bounds extend beyond ``[0, hoop_w] x [0, hoop_h]``."""
    # Allow 1e-6 mm tolerance so flush designs aligned on hoop edges do not trigger false warnings.
    if bounds_mm is None:
        return False
    min_x, min_y, max_x, max_y = bounds_mm
    hoop_w, hoop_h = hoop_size_mm
    return (
        min_x < -_HOOP_BOUNDARY_EPSILON_MM
        or min_y < -_HOOP_BOUNDARY_EPSILON_MM
        or max_x > hoop_w + _HOOP_BOUNDARY_EPSILON_MM
        or max_y > hoop_h + _HOOP_BOUNDARY_EPSILON_MM
    )


def format_hoop_exceeded_warning(
    stats: StitchStats,
    hoop_size_mm: tuple[float, float],
) -> str | None:
    """Build the canonical hoop-exceeded warning string when stitches fall outside hoop.

    Args:
        stats: Computed ``StitchStats`` for the plan.
        hoop_size_mm: Hoop dimensions ``(width_mm, height_mm)``.

    Returns:
        Warning text if design bounds exceed the hoop, or None if within bounds.
    """
    if stats.total_stitches <= 0:
        return None
    exceeds = (
        _exceeds_hoop_bounds(stats.bounds_mm, hoop_size_mm)
        if stats.bounds_mm is not None
        else stats.exceeds_hoop
    )
    if not exceeds:
        return None

    hoop_w, hoop_h = hoop_size_mm
    if stats.bounds_mm is not None:
        min_x, min_y, max_x, max_y = stats.bounds_mm
        width_mm = max_x - min_x
        height_mm = max_y - min_y
        return (
            f"Design ({width_mm:.1f} x {height_mm:.1f} mm, bounds "
            f"({min_x:.1f}, {min_y:.1f})..({max_x:.1f}, {max_y:.1f}) mm) "
            f"exceeds hoop ({hoop_w:.1f} x {hoop_h:.1f} mm); "
            "all stitches were preserved without clipping."
        )
    return (
        f"Design exceeds hoop ({hoop_w:.1f} x {hoop_h:.1f} mm); "
        "all stitches were preserved without clipping."
    )


def format_pes_color_warning(stats: StitchStats) -> str | None:
    """Build the canonical Brother PES/PEC color-stop capacity warning string.

    Args:
        stats: Computed ``StitchStats`` for the plan.

    Returns:
        Warning text when color stops exceed 127, or None otherwise.
    """
    color_stops = stats.color_changes + (1 if stats.total_stitches > 0 else 0)
    if color_stops <= PES_MAX_COLOR_STOPS:
        return None
    if stats.color_changes > PES_MAX_COLOR_CHANGES:
        return (
            f"Design has {color_stops} color stops ({stats.color_changes} color changes), "
            f"exceeding the {PES_MAX_COLOR_STOPS}-stop Brother PES/PEC palette capacity "
            f"and the {PES_MAX_COLOR_CHANGES} color-change "
            f"({PES_MAX_ENCODER_COLOR_STOPS}-stop) encoder hard limit; "
            ".pes/.pec export will fail unless colors are reduced."
        )
    if stats.color_changes == PES_MAX_COLOR_CHANGES:
        return (
            f"Design has {color_stops} color stops ({stats.color_changes} color changes), "
            f"exceeding the {PES_MAX_COLOR_STOPS}-stop Brother PES/PEC palette capacity "
            "(header thread metadata may truncate) and reaching the "
            f"{PES_MAX_COLOR_CHANGES} color-change "
            f"({PES_MAX_ENCODER_COLOR_STOPS}-stop) encoder hard limit."
        )
    return (
        f"Design has {color_stops} color stops ({stats.color_changes} color changes), "
        f"exceeding the {PES_MAX_COLOR_STOPS}-stop Brother PES/PEC palette capacity; "
        "header thread metadata may truncate in .pes/.pec (encoder hard limit is "
        f"{PES_MAX_COLOR_CHANGES} color changes / {PES_MAX_ENCODER_COLOR_STOPS} stops)."
    )


def _is_canonical_hoop_warning(warning: str) -> bool:
    return warning.startswith("Design") and "exceeds hoop (" in warning


def _is_canonical_pes_color_warning(warning: str) -> bool:
    return warning.startswith("Design has ") and "Brother PES/PEC palette capacity" in warning


def collect_stitch_plan_warnings(
    plan: StitchPlan,
    stats: StitchStats | None = None,
    hoop_size_mm: tuple[float, float] | None = None,
) -> list[str]:
    """Build deduplicated canonical telemetry and structural warnings for ``plan``.

    Replaces stale hoop or PES color warnings in ``plan.warnings`` with fresh
    canonical strings derived from ``stats``, then appends unique structural
    warnings.

    Args:
        plan: Target ``StitchPlan``.
        stats: Optional precomputed ``StitchStats`` to avoid recomputation.
        hoop_size_mm: Optional hoop dimensions override in millimetres.

    Returns:
        Ordered list of unique warning messages.
    """
    effective_stats = stats if stats is not None else plan.compute_stats()
    effective_hoop = hoop_size_mm if hoop_size_mm is not None else plan.hoop_size_mm

    warnings: list[str] = []
    hoop_warning = format_hoop_exceeded_warning(effective_stats, effective_hoop)
    if hoop_warning:
        warnings.append(hoop_warning)

    color_warning = format_pes_color_warning(effective_stats)
    if color_warning:
        warnings.append(color_warning)

    for warning in plan.warnings:
        if not warning:
            continue
        if _is_canonical_hoop_warning(warning) or _is_canonical_pes_color_warning(warning):
            continue
        if warning not in warnings:
            warnings.append(warning)
    return warnings
