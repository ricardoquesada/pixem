# Pixem
# Copyright 2025 - Ricardo Quesada

"""Machine-independent stitch planning data structures and statistics.

Defines the immutable domain models, export exceptions, Brother PES/PEC capacity
constants, and canonical warning builders shared across planning, preview, UI,
and export.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import IntEnum, auto
from typing import Protocol, Self

_HOOP_BOUNDARY_EPSILON_MM = 1e-6

# Brother PEC/PES 128-byte color-index table holds 1 count byte + 127 stop indices;
# above 127 stops, PES/PEC headers truncate thread tables, while PEC's 8-bit
# color-change counter (0..255) hard-fails in pystitch at > 255 changes (>= 257 stops).
PES_MAX_COLOR_STOPS: int = 127
PES_MAX_COLOR_CHANGES: int = 255
PES_MAX_ENCODER_COLOR_STOPS: int = PES_MAX_COLOR_CHANGES + 1
BASTING_BOX_LAYER_UUID: str = "__basting_box__"


class FillParamsLike(Protocol):
    """Structural interface satisfied by ``FillParams`` and ``EmbroideryParameters``."""

    pull_compensation_mm: float
    max_stitch_length_mm: float
    fill_method: str
    odd_pixel_angle_degrees: int
    even_pixel_angle_degrees: int
    min_jump_stitch_length_mm: float
    fill_underlay: bool
    row_spacing_mm: float
    cross_stitch_passes: int


class StitchCommand(IntEnum):
    """Machine-independent stitch action executed after moving to (x_mm, y_mm)."""

    STITCH = auto()
    JUMP = auto()
    TRIM = auto()


@dataclass(frozen=True, slots=True)
class Stitch:
    """Single needle coordinate in millimeters (hoop-world or layer-local, Y-down).

    Attributes:
        x_mm: Horizontal stitch coordinate in millimeters.
        y_mm: Vertical stitch coordinate in millimeters.
        command: Machine action executed at this coordinate.
    """

    x_mm: float
    y_mm: float
    command: StitchCommand = StitchCommand.STITCH


@dataclass(frozen=True, slots=True)
class ThreadSpec:
    """Thread metadata linking Pixem partition hex colors to chart entries.

    Attributes:
        hex_color: Normalized ``#rrggbb`` hex color string.
        rgb: 8-bit ``(red, green, blue)`` color channels.
        name: Human-readable thread color name.
        catalog_number: Optional manufacturer thread catalog code, or None.
        brand: Optional thread manufacturer name, or None.
        chart: Optional thread chart identifier (e.g., ``"PEC"``), or None.
    """

    hex_color: str
    rgb: tuple[int, int, int]
    name: str
    catalog_number: str | None = None
    brand: str | None = "Brother Embroidery"
    chart: str | None = "PEC"


@dataclass(frozen=True, slots=True)
class PixelRect:
    """Pure-Python axis-aligned pixel rectangle in layer-local millimeters.

    Attributes:
        x: Integer pixel-grid column index.
        y: Integer pixel-grid row index.
        width_mm: Physical pixel width in millimeters.
        height_mm: Physical pixel height in millimeters.
    """

    x: int
    y: int
    width_mm: float
    height_mm: float

    @property
    def x0(self) -> float:
        """Left X edge in layer-local millimeters."""
        return self.x * self.width_mm

    @property
    def y0(self) -> float:
        """Top Y edge in layer-local millimeters."""
        return self.y * self.height_mm

    @property
    def x1(self) -> float:
        """Right X edge in layer-local millimeters."""
        return (self.x + 1) * self.width_mm

    @property
    def y1(self) -> float:
        """Bottom Y edge in layer-local millimeters."""
        return (self.y + 1) * self.height_mm

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """Axis-aligned bounds ``(x0, y0, x1, y1)`` in millimeters."""
        return (self.x0, self.y0, self.x1, self.y1)

    @property
    def center(self) -> tuple[float, float]:
        """Center point ``(cx, cy)`` in layer-local millimeters."""
        return ((self.x + 0.5) * self.width_mm, (self.y + 0.5) * self.height_mm)


@dataclass(frozen=True, slots=True)
class FillParams:
    """Pure-Python embroidery digitization parameters (duck-types EmbroideryParameters).

    Attributes:
        pull_compensation_mm: Half-width expansion per pixel edge in mm.
        max_stitch_length_mm: Maximum stitch step length in mm.
        fill_method: Fill algorithm identifier.
        odd_pixel_angle_degrees: Scanline angle for odd checkerboard pixels.
        even_pixel_angle_degrees: Scanline angle for even checkerboard pixels.
        min_jump_stitch_length_mm: Jump length threshold below which trims are
            skipped, or ``0.0`` to use the planner default.
        fill_underlay: Whether perpendicular underlay runs under scanline fills.
        row_spacing_mm: Row or ring spacing in mm.
        cross_stitch_passes: Diagonal pass count in ``cross_stitch`` mode.
    """

    pull_compensation_mm: float = 0.0
    max_stitch_length_mm: float = 1000.0
    fill_method: str = "contour_fill"
    odd_pixel_angle_degrees: int = 0
    even_pixel_angle_degrees: int = 90
    min_jump_stitch_length_mm: float = 0.0
    fill_underlay: bool = True
    row_spacing_mm: float = 0.35
    cross_stitch_passes: int = 1

    @classmethod
    def from_obj(cls, params: FillParamsLike | object | None) -> Self:
        """Normalizes a ``FillParams`` or duck-typed ``EmbroideryParameters`` object.

        Duck-typing decouples the pure-Python ``embroidery`` package from Qt-heavy
        ``layer.py`` objects and worker-thread snapshot structures.

        Args:
            params: Source parameter object, or None to use defaults.

        Returns:
            Immutable ``FillParams`` instance.
        """
        if isinstance(params, cls):
            return params
        defaults = DEFAULT_FILL_PARAMS if cls is FillParams else cls()
        if params is None:
            return defaults
        return cls(
            pull_compensation_mm=float(
                getattr(params, "pull_compensation_mm", defaults.pull_compensation_mm)
            ),
            max_stitch_length_mm=float(
                getattr(params, "max_stitch_length_mm", defaults.max_stitch_length_mm)
            ),
            fill_method=str(getattr(params, "fill_method", defaults.fill_method)),
            odd_pixel_angle_degrees=int(
                getattr(params, "odd_pixel_angle_degrees", defaults.odd_pixel_angle_degrees)
            ),
            even_pixel_angle_degrees=int(
                getattr(params, "even_pixel_angle_degrees", defaults.even_pixel_angle_degrees)
            ),
            min_jump_stitch_length_mm=float(
                getattr(params, "min_jump_stitch_length_mm", defaults.min_jump_stitch_length_mm)
            ),
            fill_underlay=bool(getattr(params, "fill_underlay", defaults.fill_underlay)),
            row_spacing_mm=float(getattr(params, "row_spacing_mm", defaults.row_spacing_mm)),
            cross_stitch_passes=int(
                getattr(params, "cross_stitch_passes", defaults.cross_stitch_passes)
            ),
        )


DEFAULT_FILL_PARAMS: FillParams = FillParams()


@dataclass(slots=True)
class StitchRun:
    """Contiguous thread path within one partition sewn without a thread cut.

    Attributes:
        stitches: Ordered stitches in this run.
        trim_before: Whether the machine executes a trim before starting this run.
        is_underlay: Whether this run is structural underlay stitches.
        partition_uuid: Owning partition UUID, or None if unassigned.
    """

    stitches: list[Stitch]
    trim_before: bool = False
    is_underlay: bool = False
    partition_uuid: str | None = None


@dataclass(slots=True)
class LocalStitchRun:
    """Layer-local stitch path cached in Tier 1 prior to LayerTransform projection.

    Attributes:
        stitches: Ordered layer-local stitches in millimeters.
        is_underlay: Whether this run is structural underlay stitches.
        partition_uuid: Owning partition UUID, or None if unassigned.
        color_hex: Partition hex color string, or None if unset.
        rect_size_mm: Pixel cell size ``(width_mm, height_mm)``, or None.
    """

    stitches: list[Stitch]
    is_underlay: bool = False
    partition_uuid: str | None = None
    color_hex: str | None = None
    rect_size_mm: tuple[float, float] | None = None
    stop_after: bool = False


@dataclass(slots=True)
class ColorBlock:
    """Consecutive StitchRuns within one layer sharing a physical thread color.

    Attributes:
        color_hex: Hex color string for this thread block.
        thread: Resolved ``ThreadSpec`` metadata.
        runs: Ordered ``StitchRun`` items in this color stop.
        layer_uuid: Owning layer UUID, or None if merged across layers.
        partition_uuids: Ordered tuple of contributing partition UUIDs.
        jump_threshold_mm: Band 2 / Band 3 trim threshold in millimeters.
    """

    color_hex: str
    thread: ThreadSpec
    runs: list[StitchRun]
    layer_uuid: str | None = None
    partition_uuids: tuple[str, ...] = ()
    jump_threshold_mm: float = 3.0
    is_basting: bool = False
    stop_after: bool = False
    _cache_sig: tuple[int, int, int] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _cached_needle_stitch_count: int | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _cached_endpoints: tuple[tuple[float, float] | None, tuple[float, float] | None] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _cached_bounds_mm: tuple[float, float, float, float] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _cached_bounds_valid: bool = field(default=False, init=False, repr=False, compare=False)

    def _sync_cache(self) -> None:
        sig = (
            (len(self.runs), len(self.runs[0].stitches), len(self.runs[-1].stitches))
            if self.runs
            else (0, 0, 0)
        )
        prev_sig = self._cache_sig
        if sig != prev_sig:
            self._cache_sig = sig
            if prev_sig is not None:
                self._cached_needle_stitch_count = None
                self._cached_endpoints = None
                self._cached_bounds_mm = None
                self._cached_bounds_valid = False

    @property
    def needle_stitch_count(self) -> int:
        """Total needle penetrations (``StitchCommand.STITCH``) in this block."""
        self._sync_cache()
        cached = self._cached_needle_stitch_count
        if cached is not None:
            return cached
        count = 0
        for run in self.runs:
            for stitch in run.stitches:
                if stitch.command == StitchCommand.STITCH:
                    count += 1
        self._cached_needle_stitch_count = count
        return count

    @property
    def endpoints(self) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
        """First stitch coordinate and final needle-penetration coordinate in mm."""
        self._sync_cache()
        cached = self._cached_endpoints
        if cached is not None:
            return cached
        first_pt: tuple[float, float] | None = None
        for run in self.runs:
            if run.stitches:
                first_stitch = run.stitches[0]
                first_pt = (first_stitch.x_mm, first_stitch.y_mm)
                break

        last_pt: tuple[float, float] | None = None
        for run in reversed(self.runs):
            for stitch in reversed(run.stitches):
                if stitch.command == StitchCommand.STITCH:
                    last_pt = (stitch.x_mm, stitch.y_mm)
                    break
            if last_pt is not None:
                break

        result = (first_pt, last_pt)
        self._cached_endpoints = result
        return result

    @property
    def bounds_mm(self) -> tuple[float, float, float, float] | None:
        """Axis-aligned bounds ``(min_x, min_y, max_x, max_y)`` across all stitches, or None."""
        self._sync_cache()
        if self._cached_bounds_valid:
            return self._cached_bounds_mm
        min_x = math.inf
        min_y = math.inf
        max_x = -math.inf
        max_y = -math.inf
        has_any = False
        for run in self.runs:
            for stitch in run.stitches:
                has_any = True
                x = stitch.x_mm
                y = stitch.y_mm
                min_x = min(min_x, x)
                min_y = min(min_y, y)
                max_x = max(max_x, x)
                max_y = max(max_y, y)
        bounds = (min_x, min_y, max_x, max_y) if has_any else None
        self._cached_bounds_mm = bounds
        self._cached_bounds_valid = True
        return bounds


class EmbroideryExportError(RuntimeError):
    """Typed error surfaced cleanly to MainWindow and MCP on export failures."""


class EmptyStitchPlanError(EmbroideryExportError):
    """Stitch plan contains zero needle stitches."""


class TooManyColorChangesError(EmbroideryExportError):
    """Coalesced color stops exceed the target machine format capacity."""


@dataclass(frozen=True, slots=True)
class ColorBlockStats:
    """Summary metrics for one coalesced ``ColorBlock``.

    Attributes:
        needle_stitches: Count of ``StitchCommand.STITCH`` penetrations.
        trims: Effective thread trim operations. Includes explicit ``TRIM``
            commands and ``run.trim_before`` on runs after the first non-empty
            run.
        jumps: Count of ``StitchCommand.JUMP`` commands.
        thread_length_mm: Sewn needle-to-needle path length in millimeters.
            Excludes jumps and trims.
        bounds_mm: Block bounding box ``(min_x, min_y, max_x, max_y)`` in mm,
            or ``None`` when ``needle_stitches == 0``.
    """

    needle_stitches: int
    trims: int
    jumps: int
    thread_length_mm: float
    bounds_mm: tuple[float, float, float, float] | None


def compute_block_stats(block: ColorBlock) -> ColorBlockStats:
    """Compute stitch, trim, jump, thread-length, and bounds metrics for ``block``.

    Args:
        block: Target ``ColorBlock`` read without mutation.

    Returns:
        Immutable ``ColorBlockStats`` metrics for ``block``.
    """
    needle_stitches = 0
    trims = 0
    jumps = 0
    thread_length_mm = 0.0
    min_x = math.inf
    min_y = math.inf
    max_x = -math.inf
    max_y = -math.inf

    prev_pos: tuple[float, float] | None = None
    non_empty_idx = 0
    for run in block.runs:
        if not run.stitches:
            continue
        if run.trim_before:
            # Ignore trim_before on the first non-empty run because block entry handles transitions.
            if non_empty_idx > 0:
                trims += 1
            # Reset thread-length anchor across trims so jump distance is excluded.
            prev_pos = None
        non_empty_idx += 1

        for stitch in run.stitches:
            if stitch.command == StitchCommand.STITCH:
                needle_stitches += 1
                if prev_pos is not None:
                    thread_length_mm += math.hypot(
                        stitch.x_mm - prev_pos[0], stitch.y_mm - prev_pos[1]
                    )
                prev_pos = (stitch.x_mm, stitch.y_mm)
                min_x = min(min_x, stitch.x_mm)
                min_y = min(min_y, stitch.y_mm)
                max_x = max(max_x, stitch.x_mm)
                max_y = max(max_y, stitch.y_mm)
                continue

            if stitch.command == StitchCommand.JUMP:
                jumps += 1
            elif stitch.command == StitchCommand.TRIM:
                trims += 1
            prev_pos = None

    bounds_mm = (min_x, min_y, max_x, max_y) if needle_stitches > 0 else None
    return ColorBlockStats(
        needle_stitches=needle_stitches,
        trims=trims,
        jumps=jumps,
        thread_length_mm=thread_length_mm,
        bounds_mm=bounds_mm,
    )


@dataclass(frozen=True, slots=True)
class StitchStats:
    """Summary metrics surfaced in MainWindow status bar and StitchPlayerWidget.

    Attributes:
        total_stitches: Total needle penetrations.
        total_trims: Total thread trim commands.
        total_jumps: Total jump movements.
        color_changes: Number of thread color transitions.
        total_thread_length_mm: Total sewn thread path length in millimeters.
        estimated_duration_sec: Estimated machine run time in seconds.
        bounds_mm: Design bounding box ``(min_x, min_y, max_x, max_y)`` in mm,
            or None when ``total_stitches == 0``.
        exceeds_hoop: Whether design bounds fall outside ``[0, hoop_w] x [0, hoop_h]``.
    """

    total_stitches: int
    total_trims: int
    total_jumps: int
    color_changes: int
    total_thread_length_mm: float
    estimated_duration_sec: float
    bounds_mm: tuple[float, float, float, float] | None
    exceeds_hoop: bool


type _StatsCacheKey = tuple[
    tuple[float, float],
    int,
    int,
    tuple[tuple[int, int, str, bool, bool], ...],
]


@dataclass(slots=True)
class StitchPlan:
    """Complete multi-layer, multi-color digitized plan ready for preview or export.

    Attributes:
        hoop_size_mm: Hoop dimensions ``(width_mm, height_mm)``.
        blocks: Ordered per-layer ``ColorBlock`` sequence.
        warnings: Non-fatal planning and capacity warnings.
        default_spm: Baseline machine stitching speed in stitches per minute.
    """

    hoop_size_mm: tuple[float, float]
    blocks: list[ColorBlock] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    default_spm: int = 400
    _cached_stats: StitchStats | None = field(default=None, init=False, repr=False, compare=False)
    _cached_stats_key: _StatsCacheKey | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _cached_coalesced_entries: tuple[tuple[ColorBlock, ColorBlockStats], ...] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _spatial_index: object | None = field(default=None, init=False, repr=False, compare=False)
    _spatial_index_sig: tuple[int, int] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def coalesced_export_blocks(self) -> Sequence[ColorBlock]:
        """Concatenates adjacent equal-color blocks without mutating ``self.blocks``.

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

            if (
                coalesced
                and not block.is_basting
                and not coalesced[-1].is_basting
                and not coalesced[-1].stop_after
                and coalesced[-1].color_hex.lower() == block.color_hex.lower()
            ):
                prev = coalesced[-1]
                prev.runs.extend(non_empty_runs)
                prev.partition_uuids = tuple(
                    dict.fromkeys((*prev.partition_uuids, *block.partition_uuids))
                )
                prev.jump_threshold_mm = min(prev.jump_threshold_mm, block.jump_threshold_mm)
                prev.stop_after = prev.stop_after or block.stop_after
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
                    is_basting=block.is_basting,
                    stop_after=block.stop_after,
                )
            )
        return coalesced

    @property
    def design_bounds_mm(self) -> tuple[float, float, float, float] | None:
        """Axis-aligned bounds across non-basting blocks in millimeters, or None."""
        min_x = math.inf
        min_y = math.inf
        max_x = -math.inf
        max_y = -math.inf
        has_any = False
        for block in self.blocks:
            if block.is_basting:
                continue
            blk_bounds = block.bounds_mm
            if blk_bounds is None:
                continue
            has_any = True
            min_x = min(min_x, blk_bounds[0])
            min_y = min(min_y, blk_bounds[1])
            max_x = max(max_x, blk_bounds[2])
            max_y = max(max_y, blk_bounds[3])
        return (min_x, min_y, max_x, max_y) if has_any else None

    def _stats_cache_key(self) -> _StatsCacheKey:
        return (
            self.hoop_size_mm,
            self.default_spm,
            len(self.blocks),
            tuple(
                (id(block), len(block.runs), block.color_hex, block.is_basting, block.stop_after)
                for block in self.blocks
            ),
        )

    def _accumulate_block_stats(self, coalesced: Sequence[ColorBlock]) -> tuple[
        int,
        int,
        int,
        float,
        tuple[float, float, float, float] | None,
        tuple[tuple[ColorBlock, ColorBlockStats], ...],
    ]:
        """Accumulates stitch/trim/jump counts, thread length, bounds, and per-block stats.

        Returns:
            Tuple ``(stitches, trims, jumps, thread_length_mm, bounds_mm, entries)``
            where ``bounds_mm`` is None if no block contains stitch coordinates
            and ``entries`` pairs each coalesced block with its ``ColorBlockStats``.
        """
        total_stitches = 0
        total_trims = 0
        total_jumps = 0
        total_thread_length_mm = 0.0
        min_x = math.inf
        min_y = math.inf
        max_x = -math.inf
        max_y = -math.inf
        entries: list[tuple[ColorBlock, ColorBlockStats]] = []

        for block in coalesced:
            b_stats = compute_block_stats(block)
            entries.append((block, b_stats))
            total_stitches += b_stats.needle_stitches
            total_trims += b_stats.trims
            total_jumps += b_stats.jumps
            total_thread_length_mm += b_stats.thread_length_mm
            if b_stats.bounds_mm is not None:
                b_min_x, b_min_y, b_max_x, b_max_y = b_stats.bounds_mm
                min_x = min(min_x, b_min_x)
                min_y = min(min_y, b_min_y)
                max_x = max(max_x, b_max_x)
                max_y = max(max_y, b_max_y)

        bounds_mm = (min_x, min_y, max_x, max_y) if total_stitches > 0 else None
        return (
            total_stitches,
            total_trims,
            total_jumps,
            total_thread_length_mm,
            bounds_mm,
            tuple(entries),
        )

    def coalesced_export_blocks_with_stats(
        self,
    ) -> tuple[tuple[ColorBlock, ColorBlockStats], ...]:
        """Returns cached ``(ColorBlock, ColorBlockStats)`` pairs for read-only callers."""
        cache_key = self._stats_cache_key()
        cached_entries = self._cached_coalesced_entries
        if cached_entries is not None and self._cached_stats_key == cache_key:
            return cached_entries
        self.compute_stats()
        return self._cached_coalesced_entries or ()

    def compute_stats(self) -> StitchStats:
        """Computes aggregate stitch, trim, jump, thread-length, and bounds metrics.

        Operates on ``coalesced_export_blocks()`` so status telemetry matches
        actual machine output 1:1.

        Returns:
            Immutable ``StitchStats`` summary for the plan.
        """
        cache_key = self._stats_cache_key()
        cached_stats = self._cached_stats
        if cached_stats is not None and self._cached_stats_key == cache_key:
            return cached_stats

        coalesced = self.coalesced_export_blocks()
        (
            total_stitches,
            total_trims,
            total_jumps,
            total_thread_length_mm,
            bounds_mm,
            entries,
        ) = self._accumulate_block_stats(coalesced)

        color_changes = max(0, len(coalesced) - 1)
        if total_stitches == 0 or bounds_mm is None:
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
        else:
            spm = max(1, self.default_spm)
            # Estimate machine time: needle run at default_spm + 2s/trim + 10s/color change.
            estimated_duration_sec = (
                (total_stitches / spm) * 60.0 + total_trims * 2.0 + color_changes * 10.0
            )
            stats = StitchStats(
                total_stitches=total_stitches,
                total_trims=total_trims,
                total_jumps=total_jumps,
                color_changes=color_changes,
                total_thread_length_mm=total_thread_length_mm,
                estimated_duration_sec=estimated_duration_sec,
                bounds_mm=bounds_mm,
                exceeds_hoop=_exceeds_hoop_bounds(bounds_mm, self.hoop_size_mm),
            )

        self._cached_coalesced_entries = entries
        self._cached_stats = stats
        self._cached_stats_key = cache_key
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
) -> Sequence[str]:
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
