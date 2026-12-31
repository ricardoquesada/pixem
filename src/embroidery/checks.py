# Pixem
# Copyright 2026 - Ricardo Quesada

"""Pure-Python pre-flight embroidery hazard checks and spotlight spot builders.

Inspects a digitized ``StitchPlan`` against practical machine-embroidery limits
(hoop fit, presser-foot clearance, Brother PES color-stop capacity, micro-stitches,
long snagging stitches, short trimmer-jamming runs, and thread density pile-ups)
and produces structured ``DesignIssue`` items with exact world-mm ``IssueSpot``
coordinates and optional one-click ``FixAction`` identifiers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import IntEnum, StrEnum

from .density import (
    DEFAULT_PILED_DENSITY_MM,
    DEFAULT_THICK_DENSITY_MM,
    ThreadDensityGrid,
)
from .model import (
    PES_MAX_COLOR_CHANGES,
    PES_MAX_COLOR_STOPS,
    PES_MAX_ENCODER_COLOR_STOPS,
    StitchCommand,
    StitchPlan,
)

__all__ = [
    "DEFAULT_CHECK_LIMITS",
    "MAX_SPOTS_PER_ISSUE",
    "CheckLimits",
    "DesignIssue",
    "FixAction",
    "IssueKind",
    "IssueSeverity",
    "IssueSpot",
    "PreFlightReport",
    "run_preflight_checks",
]

MAX_SPOTS_PER_ISSUE: int = 50
_HOOP_EPS_MM: float = 1e-6
# Skip intentional tie-in/tie-off lock stitches at the ends of a run when
# flagging micro-stitches so healthy lock stitches never trigger false positives.
_LOCK_BOUNDARY_STITCH_SKIP: int = 3


class IssueSeverity(IntEnum):
    """Severity level for a pre-flight embroidery issue (higher = more urgent)."""

    NOTE = 1
    WARNING = 2
    ERROR = 3


class IssueKind(StrEnum):
    """Canonical category identifier for pre-flight embroidery checks."""

    EXCEEDS_HOOP = "exceeds_hoop"
    HOOP_MARGIN = "hoop_margin"
    PES_COLOR_LIMIT = "pes_color_limit"
    STITCH_TOO_SHORT = "stitch_too_short"
    STITCH_TOO_LONG = "stitch_too_long"
    SHORT_TRIM_SEGMENT = "short_trim_segment"
    HIGH_DENSITY = "high_density"


class FixAction(StrEnum):
    """One-click undoable remediation actions supported by MainWindow."""

    FIT_TO_HOOP = "fit_to_hoop"
    CENTER_IN_HOOP = "center_in_hoop"
    CAP_MAX_STITCH_LENGTH = "cap_max_stitch_length"
    INCREASE_MIN_JUMP = "increase_min_jump"
    SHOW_DENSITY_MAP = "show_density_map"


@dataclass(frozen=True, slots=True)
class CheckLimits:
    """Thresholds controlling pre-flight design checks (all lengths in mm).

    Attributes:
        min_stitch_mm: Minimum safe stitch length; shorter stitches may be dropped.
        max_stitch_mm: Maximum safe stitch length before snagging or machine split.
        min_trim_run_mm: Minimum sewn path length between thread trims.
        min_trim_stitches: Minimum needle stitches between thread trims.
        thick_density_mm: Density threshold where the heatmap starts yellow.
        piled_density_mm: Density threshold where thread pile-up warnings fire.
        hoop_margin_mm: Recommended presser-foot clearance inside the hoop edge.
    """

    min_stitch_mm: float = 0.3
    max_stitch_mm: float = 12.1
    min_trim_run_mm: float = 2.0
    min_trim_stitches: int = 4
    thick_density_mm: float = DEFAULT_THICK_DENSITY_MM
    piled_density_mm: float = DEFAULT_PILED_DENSITY_MM
    hoop_margin_mm: float = 3.0


DEFAULT_CHECK_LIMITS: CheckLimits = CheckLimits()


@dataclass(frozen=True, slots=True)
class IssueSpot:
    """Exact world-millimeter location of one occurrence of a ``DesignIssue``.

    Attributes:
        x_mm: Focal horizontal coordinate in hoop-world millimeters.
        y_mm: Focal vertical coordinate in hoop-world millimeters.
        bounds_mm: Bounding box ``(min_x, min_y, max_x, max_y)`` to spotlight.
        label: Concise callout description for this specific occurrence.
        stitch_index: Optional 1-indexed global stitch number, or None.
        layer_uuid: Optional owning layer UUID, or None.
    """

    x_mm: float
    y_mm: float
    bounds_mm: tuple[float, float, float, float]
    label: str
    stitch_index: int | None = None
    layer_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class DesignIssue:
    """Aggregated pre-flight finding with zero or more spotlightable spots.

    Attributes:
        kind: Canonical ``IssueKind`` category.
        severity: ``IssueSeverity`` level.
        title: Concise single-line summary shown in the popover list.
        detail: Actionable explanation shown in tooltips and spotlight banners.
        spots: Ordered tuple of worst-first ``IssueSpot`` occurrences.
        total_occurrences: Full count before ``MAX_SPOTS_PER_ISSUE`` truncation.
        fix_action: Optional one-click ``FixAction``, or None.
        fix_label: Short button label for ``fix_action``, or empty string.
        layer_uuids: Unique owning layer UUIDs implicated by this issue.
    """

    kind: IssueKind
    severity: IssueSeverity
    title: str
    detail: str
    spots: tuple[IssueSpot, ...] = ()
    total_occurrences: int = 1
    fix_action: FixAction | None = None
    fix_label: str = ""
    layer_uuids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PreFlightReport:
    """Complete pre-flight check report and density grid for one ``StitchPlan``.

    Attributes:
        issues: Ordered tuple of ``DesignIssue`` entries (most severe first).
        density: Computed ``ThreadDensityGrid`` shared with Density Map view.
        limits: ``CheckLimits`` used to produce this report.
    """

    issues: tuple[DesignIssue, ...]
    density: ThreadDensityGrid
    limits: CheckLimits = DEFAULT_CHECK_LIMITS

    @property
    def error_count(self) -> int:
        """Number of ``IssueSeverity.ERROR`` findings."""
        return sum(1 for issue in self.issues if issue.severity == IssueSeverity.ERROR)

    @property
    def warning_count(self) -> int:
        """Number of ``IssueSeverity.WARNING`` findings."""
        return sum(1 for issue in self.issues if issue.severity == IssueSeverity.WARNING)

    @property
    def note_count(self) -> int:
        """Number of ``IssueSeverity.NOTE`` findings."""
        return sum(1 for issue in self.issues if issue.severity == IssueSeverity.NOTE)

    @property
    def total_count(self) -> int:
        """Total number of findings across all severities."""
        return len(self.issues)


def _check_hoop_fit(
    plan: StitchPlan,
    bounds_mm: tuple[float, float, float, float],
    limits: CheckLimits,
) -> DesignIssue | None:
    """Checks whether design stitches exceed the hoop or enter the margin zone."""
    min_x, min_y, max_x, max_y = bounds_mm
    hoop_w, hoop_h = plan.hoop_size_mm
    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)
    design_w = max_x - min_x
    design_h = max_y - min_y

    exceeds = (
        min_x < -_HOOP_EPS_MM
        or min_y < -_HOOP_EPS_MM
        or max_x > hoop_w + _HOOP_EPS_MM
        or max_y > hoop_h + _HOOP_EPS_MM
    )
    if exceeds:
        fits_if_centered = design_w <= hoop_w + _HOOP_EPS_MM and design_h <= hoop_h + _HOOP_EPS_MM
        fix_action = FixAction.CENTER_IN_HOOP if fits_if_centered else FixAction.FIT_TO_HOOP
        fix_label = "Center in Hoop" if fits_if_centered else "Fit to Hoop"
        return DesignIssue(
            kind=IssueKind.EXCEEDS_HOOP,
            severity=IssueSeverity.ERROR,
            title="Design extends outside hoop",
            detail=(
                f"Design ({design_w:.1f} × {design_h:.1f} mm) extends beyond the "
                f"{hoop_w:.1f} × {hoop_h:.1f} mm hoop boundary."
            ),
            spots=(
                IssueSpot(
                    x_mm=cx,
                    y_mm=cy,
                    bounds_mm=bounds_mm,
                    label=f"Design ({design_w:.1f} × {design_h:.1f} mm) outside hoop",
                ),
            ),
            total_occurrences=1,
            fix_action=fix_action,
            fix_label=fix_label,
        )

    margin = limits.hoop_margin_mm
    if margin <= 0.0:
        return None
    clearance = min(min_x, min_y, hoop_w - max_x, hoop_h - max_y)
    if clearance < margin - _HOOP_EPS_MM:
        fits_with_margin = (
            design_w <= hoop_w - 2.0 * margin + _HOOP_EPS_MM
            and design_h <= hoop_h - 2.0 * margin + _HOOP_EPS_MM
        )
        fix_action = FixAction.CENTER_IN_HOOP if fits_with_margin else FixAction.FIT_TO_HOOP
        fix_label = "Center in Hoop" if fits_with_margin else "Fit to Hoop"
        return DesignIssue(
            kind=IssueKind.HOOP_MARGIN,
            severity=IssueSeverity.WARNING,
            title=f"Close to hoop edge ({clearance:.1f} mm clearance)",
            detail=(
                f"Stitches come within {clearance:.1f} mm of the hoop frame "
                f"(recommended minimum clearance: {margin:.1f} mm for presser-foot safety)."
            ),
            spots=(
                IssueSpot(
                    x_mm=cx,
                    y_mm=cy,
                    bounds_mm=bounds_mm,
                    label=f"{clearance:.1f} mm clearance from hoop edge",
                ),
            ),
            total_occurrences=1,
            fix_action=fix_action,
            fix_label=fix_label,
        )
    return None


def _check_pes_color_stops(
    plan: StitchPlan, total_stitches: int, color_changes: int
) -> DesignIssue | None:
    """Checks Brother PES/PEC color-stop capacity limits."""
    color_stops = color_changes + (1 if total_stitches > 0 else 0)
    if color_stops <= PES_MAX_COLOR_STOPS:
        return None

    if color_changes > PES_MAX_COLOR_CHANGES:
        return DesignIssue(
            kind=IssueKind.PES_COLOR_LIMIT,
            severity=IssueSeverity.ERROR,
            title=f"Too many color stops for PES/PEC ({color_stops})",
            detail=(
                f"Design has {color_stops} color stops ({color_changes} changes), exceeding "
                f"the {PES_MAX_ENCODER_COLOR_STOPS}-stop PES/PEC hard limit."
            ),
            total_occurrences=1,
        )

    return DesignIssue(
        kind=IssueKind.PES_COLOR_LIMIT,
        severity=IssueSeverity.WARNING,
        title=f"High color-stop count for PES/PEC ({color_stops})",
        detail=(
            f"Design has {color_stops} color stops (above {PES_MAX_COLOR_STOPS}); "
            "PES/PEC header thread metadata may truncate."
        ),
        total_occurrences=1,
    )


def _scan_stitch_segments(
    plan: StitchPlan,
    limits: CheckLimits,
) -> tuple[
    list[tuple[float, IssueSpot]],
    list[tuple[float, IssueSpot]],
    list[tuple[float, IssueSpot]],
    set[str],
    set[str],
]:
    """Single linear pass collecting short/long stitches and short trimmed runs."""
    short_hits: list[tuple[float, IssueSpot]] = []
    long_hits: list[tuple[float, IssueSpot]] = []
    trim_hits: list[tuple[float, IssueSpot]] = []
    long_layers: set[str] = set()
    trim_layers: set[str] = set()

    global_stitch_idx = 0
    stitch_cmd = StitchCommand.STITCH
    hypot = math.hypot
    min_stitch_mm = limits.min_stitch_mm
    max_stitch_mm = limits.max_stitch_mm
    min_trim_stitches = limits.min_trim_stitches
    min_trim_run_mm = limits.min_trim_run_mm
    lock_skip = _LOCK_BOUNDARY_STITCH_SKIP

    for block in plan.blocks:
        layer_uuid = block.layer_uuid if not block.is_basting else None
        if block.is_basting:
            global_stitch_idx += block.needle_stitch_count
            continue

        runs = block.runs
        num_runs = len(runs)
        for run_idx, run in enumerate(runs):
            stitches = run.stitches
            needle_count = sum(1 for st in stitches if st.command == stitch_cmd)
            if needle_count == 0:
                continue

            run_start_global = global_stitch_idx + 1
            run_len_mm = 0.0
            min_x = math.inf
            min_y = math.inf
            max_x = -math.inf
            max_y = -math.inf

            has_prev = False
            px = 0.0
            py = 0.0
            prev_needle_ordinal = -1
            needle_ordinal = 0
            interior_end = needle_count - lock_skip

            for stitch in stitches:
                if stitch.command != stitch_cmd:
                    has_prev = False
                    continue

                global_stitch_idx += 1
                cx = stitch.x_mm
                cy = stitch.y_mm
                min_x = min(min_x, cx)
                min_y = min(min_y, cy)
                max_x = max(max_x, cx)
                max_y = max(max_y, cy)

                if has_prev:
                    seg_len = hypot(cx - px, cy - py)
                    run_len_mm += seg_len

                    # Exclude boundary lock stitches from short-stitch warnings.
                    if (
                        min_stitch_mm > 0.0
                        and prev_needle_ordinal >= lock_skip
                        and needle_ordinal < interior_end
                        and 1e-6 < seg_len < min_stitch_mm
                    ):
                        seg_bounds = (
                            min(cx, px),
                            min(cy, py),
                            max(cx, px),
                            max(cy, py),
                        )
                        short_hits.append(
                            (
                                seg_len,
                                IssueSpot(
                                    x_mm=0.5 * (px + cx),
                                    y_mm=0.5 * (py + cy),
                                    bounds_mm=seg_bounds,
                                    label=f"Short stitch ({seg_len:.2f} mm < {min_stitch_mm:.1f} mm)",
                                    stitch_index=global_stitch_idx,
                                    layer_uuid=layer_uuid,
                                ),
                            )
                        )

                    if max_stitch_mm > 0.0 and seg_len > max_stitch_mm:
                        if layer_uuid:
                            long_layers.add(layer_uuid)
                        seg_bounds = (
                            min(cx, px),
                            min(cy, py),
                            max(cx, px),
                            max(cy, py),
                        )
                        long_hits.append(
                            (
                                seg_len,
                                IssueSpot(
                                    x_mm=0.5 * (px + cx),
                                    y_mm=0.5 * (py + cy),
                                    bounds_mm=seg_bounds,
                                    label=f"Long stitch ({seg_len:.1f} mm > {max_stitch_mm:.1f} mm)",
                                    stitch_index=global_stitch_idx,
                                    layer_uuid=layer_uuid,
                                ),
                            )
                        )

                px = cx
                py = cy
                has_prev = True
                prev_needle_ordinal = needle_ordinal
                needle_ordinal += 1

            # Flag very short runs isolated by thread trims (hard for auto-trimmers to grab).
            has_trim_after = run_idx + 1 < num_runs and runs[run_idx + 1].trim_before
            isolated_by_trims = run.trim_before or has_trim_after
            if isolated_by_trims and (
                needle_count < min_trim_stitches or run_len_mm < min_trim_run_mm
            ):
                if layer_uuid:
                    trim_layers.add(layer_uuid)
                trim_hits.append(
                    (
                        run_len_mm,
                        IssueSpot(
                            x_mm=0.5 * (min_x + max_x),
                            y_mm=0.5 * (min_y + max_y),
                            bounds_mm=(min_x, min_y, max_x, max_y),
                            label=(
                                f"Short trimmed run ({needle_count} stitches, {run_len_mm:.1f} mm)"
                            ),
                            stitch_index=run_start_global,
                            layer_uuid=layer_uuid,
                        ),
                    )
                )

    return short_hits, long_hits, trim_hits, long_layers, trim_layers


def run_preflight_checks(
    plan: StitchPlan | None,
    limits: CheckLimits = DEFAULT_CHECK_LIMITS,
    density: ThreadDensityGrid | None = None,
) -> PreFlightReport:
    """Runs all pre-flight checks on ``plan`` and returns a ``PreFlightReport``.

    Args:
        plan: Digitized ``StitchPlan``, or None for an empty report.
        limits: Threshold configuration controlling which hazards are reported.
        density: Optional precomputed ``ThreadDensityGrid`` to avoid recomputation.

    Returns:
        Immutable ``PreFlightReport`` sorted from highest to lowest severity.
    """
    if plan is None:
        return PreFlightReport(
            issues=(),
            density=density if density is not None else ThreadDensityGrid({}),
            limits=limits,
        )

    stats = plan.compute_stats()
    if stats.total_stitches <= 0:
        return PreFlightReport(
            issues=(),
            density=density if density is not None else ThreadDensityGrid({}),
            limits=limits,
        )

    effective_density = density if density is not None else ThreadDensityGrid.from_plan(plan)

    issues: list[DesignIssue] = []

    design_bounds = plan.design_bounds_mm or stats.bounds_mm
    if design_bounds is not None:
        hoop_issue = _check_hoop_fit(plan, design_bounds, limits)
        if hoop_issue is not None:
            issues.append(hoop_issue)

    pes_issue = _check_pes_color_stops(plan, stats.total_stitches, stats.color_changes)
    if pes_issue is not None:
        issues.append(pes_issue)

    short_hits, long_hits, trim_hits, long_layers, trim_layers = _scan_stitch_segments(plan, limits)

    if long_hits:
        long_hits.sort(key=lambda item: -item[0])
        worst = long_hits[0][0]
        count = len(long_hits)
        plural = "stitch" if count == 1 else "stitches"
        issues.append(
            DesignIssue(
                kind=IssueKind.STITCH_TOO_LONG,
                severity=IssueSeverity.WARNING,
                title=f"{count} {plural} over {limits.max_stitch_mm:.1f} mm (longest {worst:.1f} mm)",
                detail=(
                    f"{count} {plural} exceed {limits.max_stitch_mm:.1f} mm and may snag or "
                    "trigger automatic machine splits. Cap Max Stitch Length to subdivide them."
                ),
                spots=tuple(spot for _, spot in long_hits[:MAX_SPOTS_PER_ISSUE]),
                total_occurrences=count,
                fix_action=FixAction.CAP_MAX_STITCH_LENGTH,
                fix_label="Cap Stitch Length",
                layer_uuids=tuple(sorted(long_layers)),
            )
        )

    if trim_hits:
        trim_hits.sort(key=lambda item: item[0])
        worst = trim_hits[0][0]
        count = len(trim_hits)
        plural = "piece" if count == 1 else "pieces"
        issues.append(
            DesignIssue(
                kind=IssueKind.SHORT_TRIM_SEGMENT,
                severity=IssueSeverity.WARNING,
                title=f"{count} short trimmed {plural} (shortest {worst:.1f} mm)",
                detail=(
                    f"{count} trimmed run {plural} have fewer than {limits.min_trim_stitches} "
                    f"stitches or under {limits.min_trim_run_mm:.1f} mm between cuts, which "
                    "auto-trimmers can miss. Increase Min Jump Stitch Length or optimize routes."
                ),
                spots=tuple(spot for _, spot in trim_hits[:MAX_SPOTS_PER_ISSUE]),
                total_occurrences=count,
                fix_action=FixAction.INCREASE_MIN_JUMP,
                fix_label="Raise Min Jump",
                layer_uuids=tuple(sorted(trim_layers)),
            )
        )

    density_clusters = effective_density.clusters_over(
        limits.piled_density_mm, max_clusters=MAX_SPOTS_PER_ISSUE
    )
    if density_clusters:
        worst_peak = density_clusters[0].peak_mm_per_mm2
        count = len(density_clusters)
        plural = "hotspot" if count == 1 else "hotspots"
        issues.append(
            DesignIssue(
                kind=IssueKind.HIGH_DENSITY,
                severity=IssueSeverity.WARNING,
                title=f"Dense thread buildup ({count} {plural}, peak {worst_peak:.1f} mm/mm²)",
                detail=(
                    f"Thread density exceeds {limits.piled_density_mm:.0f} mm/mm² "
                    f"(peak {worst_peak:.1f} mm/mm²), which can stiffen fabric or break needles. "
                    "Increase Row Spacing, reduce Pull Compensation, or inspect the Density Map."
                ),
                spots=tuple(
                    IssueSpot(
                        x_mm=cluster.peak_pos_mm[0],
                        y_mm=cluster.peak_pos_mm[1],
                        bounds_mm=cluster.bounds_mm,
                        label=f"Thread pile-up: {cluster.peak_mm_per_mm2:.1f} mm/mm²",
                    )
                    for cluster in density_clusters
                ),
                total_occurrences=count,
                fix_action=FixAction.SHOW_DENSITY_MAP,
                fix_label="Show Density Map",
            )
        )

    if short_hits:
        short_hits.sort(key=lambda item: item[0])
        worst = short_hits[0][0]
        count = len(short_hits)
        plural = "stitch" if count == 1 else "stitches"
        issues.append(
            DesignIssue(
                kind=IssueKind.STITCH_TOO_SHORT,
                severity=IssueSeverity.NOTE,
                title=f"{count} micro-{plural} under {limits.min_stitch_mm:.1f} mm (shortest {worst:.2f} mm)",
                detail=(
                    f"{count} interior {plural} are shorter than {limits.min_stitch_mm:.1f} mm; "
                    "some embroidery machines drop micro-stitches or build thread knots."
                ),
                spots=tuple(spot for _, spot in short_hits[:MAX_SPOTS_PER_ISSUE]),
                total_occurrences=count,
            )
        )

    issues.sort(key=lambda item: (-int(item.severity), item.kind.value))
    return PreFlightReport(issues=tuple(issues), density=effective_density, limits=limits)
