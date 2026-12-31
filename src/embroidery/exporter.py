# Pixem
# Copyright 2025 - Ricardo Quesada

"""Machine-embroidery file exporter backed by ``pystitch``.

Serializes domain ``StitchPlan`` objects into standard embroidery machine
formats (``.pes``, ``.dst``, ``.exp``, ``.jef``, ``.vp3``, ``.pec``,
``.xxx``, ``.u01``, ``.csv``). Imports ``pystitch`` lazily inside export helpers
so package imports stay lightweight and decoupled from I/O codecs.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
import stat
import struct
import tempfile
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Protocol, TypedDict

from .model import (
    PES_MAX_COLOR_CHANGES,
    PES_MAX_ENCODER_COLOR_STOPS,
    ColorBlock,
    EmbroideryExportError,
    EmptyStitchPlanError,
    Stitch,
    StitchCommand,
    StitchPlan,
    ThreadSpec,
    TooManyColorChangesError,
)
from .running import generate_lock_stitches
from .threads import ThreadMatcher, get_thread_matcher, has_thread_palette

# Capture the process umask once on module import rather than mutating
# process-wide umask per export.
_STARTUP_UMASK = os.umask(0o022)
os.umask(_STARTUP_UMASK)
_DEFAULT_EXPORT_FILE_MODE = 0o666 & ~_STARTUP_UMASK

UNITS_PER_MM: float = 10.0
PEC_MAX_TRIMLESS_JUMP_MM: float = 12.7
_PEC_LOCK_LENGTH_MM: float = 0.6
_PEC_LOCK_RECT_SIZE_MM: tuple[float, float] = (1.5, 1.5)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")

SUPPORTED_MACHINE_FORMATS: tuple[tuple[str, str, str], ...] = (
    ("pes", "Brother PES", "*.pes"),
    ("dst", "Tajima DST", "*.dst"),
    ("exp", "Melco EXP", "*.exp"),
    ("jef", "Janome JEF", "*.jef"),
    ("vp3", "Husqvarna Viking VP3", "*.vp3"),
    ("pec", "Brother PEC", "*.pec"),
    ("xxx", "Singer XXX", "*.xxx"),
    ("u01", "Barudan U01", "*.u01"),
    ("csv", "Embroidery CSV", "*.csv"),
)

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(ext for ext, _, _ in SUPPORTED_MACHINE_FORMATS)
VALID_ORIGIN_MODES: frozenset[str] = frozenset(("design_center", "hoop_center"))


class _WriterSettings(TypedDict, total=False):
    full_jump: bool
    trims: bool
    encode: bool
    version: int
    max_stitch: float
    max_jump: float
    explicit_trim: bool


class _PystitchThread(Protocol):
    description: str
    catalog_number: str
    brand: str
    chart: str


class _PystitchPattern(Protocol):
    def metadata(self, key: str, value: str) -> None: ...

    def add_thread(self, thread: _PystitchThread) -> None: ...

    def add_command(self, command: int) -> None: ...

    def add_stitch_absolute(self, command: int, x: int, y: int) -> None: ...


class _PystitchExceptions(Protocol):
    TooManyColorChangesError: type[Exception]


class _PystitchModule(Protocol):
    TRIM: int
    END: int
    STOP: int
    COLOR_CHANGE: int
    JUMP: int
    NEEDLE_AT: int
    exceptions: _PystitchExceptions

    def EmbThread(self, hex_color: str) -> _PystitchThread: ...

    def EmbPattern(self) -> _PystitchPattern: ...

    def write(
        self, pattern: _PystitchPattern, filepath: str, settings: _WriterSettings
    ) -> None: ...


def _load_pystitch() -> _PystitchModule:
    """Imports ``pystitch`` lazily to keep package startup decoupled from I/O."""
    import pystitch  # pylint: disable=import-outside-toplevel

    return pystitch  # type: ignore[return-value]


def validate_output_path(
    filepath: str | os.PathLike[str],
    allowed_extensions: frozenset[str] = SUPPORTED_EXTENSIONS,
) -> tuple[Path, str]:
    """Validate export path safety and verify that the extension is allowed.

    Rejects empty paths, null bytes, missing parent directories, symbolic links,
    directories, non-regular files, and extensions outside ``allowed_extensions``.

    Args:
        filepath: Candidate output file path.
        allowed_extensions: Permitted lowercase file extensions without leading
            dots. Defaults to ``SUPPORTED_EXTENSIONS``.

    Returns:
        Tuple ``(out_path, ext)`` with resolved ``Path`` and lowercase extension.

    Raises:
        EmbroideryExportError: If path validation fails or the extension is
            unsupported.
    """
    if not isinstance(filepath, (str, os.PathLike)):
        raise EmbroideryExportError(f"Invalid export path: {filepath!r}")
    try:
        raw_path = os.fspath(filepath)
    except TypeError as exc:
        raise EmbroideryExportError(f"Invalid export path: {filepath!r}") from exc

    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise EmbroideryExportError("Export path must be a non-empty valid file path.")

    abs_path = os.path.abspath(raw_path)
    parent = Path(abs_path).parent
    if not parent.is_dir():
        raise EmbroideryExportError(f"Parent directory does not exist: '{parent}'.")
    if os.path.islink(abs_path):
        raise EmbroideryExportError(f"Refusing to export through symbolic link: '{raw_path}'.")
    if os.path.lexists(abs_path):
        try:
            st = os.lstat(abs_path)
        except OSError as exc:
            raise EmbroideryExportError(f"Cannot inspect export path '{raw_path}': {exc}") from exc
        if stat.S_ISDIR(st.st_mode):
            raise EmbroideryExportError(f"Export path points to a directory: '{raw_path}'.")
        if not stat.S_ISREG(st.st_mode):
            raise EmbroideryExportError(f"Export path must be a regular file: '{raw_path}'.")

    normalized_allowed = frozenset(item.lstrip(".").lower() for item in allowed_extensions)
    out_path = Path(raw_path)
    ext = out_path.suffix.lstrip(".").lower()
    if not ext or ext not in normalized_allowed:
        if normalized_allowed == SUPPORTED_EXTENSIONS:
            # Preserve exact machine-format error text expected by existing callers and tests.
            supported = ", ".join(f".{item}" for item, _, _ in SUPPORTED_MACHINE_FORMATS)
            raise EmbroideryExportError(
                f"Unsupported embroidery format {out_path.suffix or '<none>'!r}. "
                f"Supported formats: {supported}."
            )
        supported = ", ".join(f".{item}" for item in sorted(normalized_allowed))
        raise EmbroideryExportError(
            f"Unsupported file format {out_path.suffix or '<none>'!r}. "
            f"Supported formats: {supported}."
        )
    return out_path, ext


# Keep private alias for legacy MainWindow and test callers.
_validate_output_path = validate_output_path


@contextlib.contextmanager
def atomic_temp_output(
    out_path: Path,
    suffix: str | None = None,
) -> Iterator[str]:
    """Yield a sibling temporary file path and atomically replace ``out_path`` on exit.

    Creates the temporary file in the parent directory of ``out_path``. Preserves
    existing file permissions or applies ``_DEFAULT_EXPORT_FILE_MODE`` for new
    files. Replaces ``out_path`` via ``os.replace`` on normal exit, or deletes
    the temporary file on error.

    Args:
        out_path: Destination file path whose parent directory hosts the temp file.
        suffix: Optional temp filename suffix. Defaults to ``out_path.suffix``.

    Yields:
        Filesystem path string of the closed temporary file ready for writing.
    """
    parent_dir = str(out_path.parent) if str(out_path.parent) else "."
    try:
        target_mode = stat.S_IMODE(os.lstat(out_path).st_mode)
    except FileNotFoundError:
        target_mode = _DEFAULT_EXPORT_FILE_MODE

    effective_suffix = out_path.suffix if suffix is None else suffix
    tmp_fd, tmp_path = tempfile.mkstemp(
        prefix=f".{out_path.stem or 'pixem'}.",
        suffix=effective_suffix,
        dir=parent_dir,
    )
    os.close(tmp_fd)

    replaced = False
    try:
        yield tmp_path
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, target_mode)
        os.replace(tmp_path, out_path)
        replaced = True
    finally:
        if not replaced:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)


def resolve_origin_mm(
    plan: StitchPlan,
    origin_mode: str,
    bounds_mm: tuple[float, float, float, float],
) -> tuple[float, float]:
    """Compute the world-millimeter origin shifted to ``(0, 0)`` in machine coordinates.

    Args:
        plan: Source ``StitchPlan`` providing ``hoop_size_mm``.
        origin_mode: Origin mode (``"design_center"`` or ``"hoop_center"``).
        bounds_mm: Design bounding box ``(min_x, min_y, max_x, max_y)`` in mm.

    Returns:
        Tuple ``(origin_x_mm, origin_y_mm)`` in world millimeters.

    Raises:
        EmbroideryExportError: If ``origin_mode`` is not in ``VALID_ORIGIN_MODES``.
    """
    if origin_mode not in VALID_ORIGIN_MODES:
        raise EmbroideryExportError(
            f"Invalid origin_mode {origin_mode!r}; expected 'design_center' or 'hoop_center'."
        )
    if origin_mode == "hoop_center":
        return (0.5 * plan.hoop_size_mm[0], 0.5 * plan.hoop_size_mm[1])

    min_x, min_y, max_x, max_y = bounds_mm
    return (0.5 * (min_x + max_x), 0.5 * (min_y + max_y))


# Keep private alias for legacy callers and tests.
_resolve_origin_mm = resolve_origin_mm


def _mm_to_units(
    x_mm: float,
    y_mm: float,
    origin_mm: tuple[float, float],
) -> tuple[int, int]:
    """Convert world millimetres into 0.1 mm integer ``pystitch`` units."""
    return (
        round((x_mm - origin_mm[0]) * UNITS_PER_MM),
        round((y_mm - origin_mm[1]) * UNITS_PER_MM),
    )


def _emit_pec_lock_points(
    pystitch: _PystitchModule,
    pattern: _PystitchPattern,
    points_mm: Sequence[tuple[float, float]],
    origin_mm: tuple[float, float],
    last_needle_xy: tuple[int, int] | None,
    last_needle_mm: tuple[float, float] | None,
    prev_needle_mm: tuple[float, float] | None,
) -> tuple[tuple[int, int] | None, tuple[float, float] | None, tuple[float, float] | None]:
    """Emit deduplicated lock needle drops for PEC/PES long trimless jumps.

    Returns:
        Updated ``(last_needle_xy, last_needle_mm, prev_needle_mm)`` state
        tuple; elements remain None until a stitch is emitted.
    """
    for x_mm, y_mm in points_mm:
        lx, ly = _mm_to_units(x_mm, y_mm, origin_mm)
        if last_needle_xy is not None and (lx, ly) == last_needle_xy:
            continue
        pattern.add_stitch_absolute(pystitch.NEEDLE_AT, lx, ly)
        last_needle_xy = (lx, ly)
        prev_needle_mm = last_needle_mm
        last_needle_mm = (x_mm, y_mm)
    return last_needle_xy, last_needle_mm, prev_needle_mm


def _build_pec_tie_off_points(
    anchor_mm: tuple[float, float],
    prev_mm: tuple[float, float] | None,
) -> list[tuple[float, float]]:
    """Build trailing tie-off points after an anchor stitch before a long PEC jump."""
    ax, ay = anchor_mm
    if prev_mm is not None and math.hypot(ax - prev_mm[0], ay - prev_mm[1]) > 1e-6:
        forward_dir = (2.0 * ax - prev_mm[0], 2.0 * ay - prev_mm[1])
    else:
        forward_dir = (ax + 1.0, ay)
    lock_pts = generate_lock_stitches(
        anchor_mm,
        forward_dir,
        _PEC_LOCK_RECT_SIZE_MM,
        length_mm=_PEC_LOCK_LENGTH_MM,
        is_tie_in=False,
    )
    return list(lock_pts[1:]) if lock_pts else []


def _build_pec_tie_in_points(
    remaining_stitches: Sequence[Stitch],
) -> list[tuple[float, float]]:
    """Build leading tie-in points ahead of the next needle stitch after a long PEC jump."""
    anchor_mm: tuple[float, float] | None = None
    direction_mm: tuple[float, float] | None = None
    for stitch in remaining_stitches:
        if stitch.command != StitchCommand.STITCH:
            continue
        pt = (stitch.x_mm, stitch.y_mm)
        if anchor_mm is None:
            anchor_mm = pt
            continue
        if math.hypot(pt[0] - anchor_mm[0], pt[1] - anchor_mm[1]) > 1e-6:
            direction_mm = pt
            break
    if anchor_mm is None:
        return []
    if direction_mm is None:
        direction_mm = (anchor_mm[0] + 1.0, anchor_mm[1])
    lock_pts = generate_lock_stitches(
        anchor_mm,
        direction_mm,
        _PEC_LOCK_RECT_SIZE_MM,
        length_mm=_PEC_LOCK_LENGTH_MM,
        is_tie_in=True,
    )
    return list(lock_pts[:-1]) if lock_pts else []


def _sanitize_design_name(design_name: str, ext: str) -> str:
    """Sanitizes design name metadata against header overflow and CSV injection."""
    normalized = unicodedata.normalize("NFKD", design_name)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = _CONTROL_CHARS_RE.sub(" ", ascii_text).replace('"', "'")
    cleaned = " ".join(cleaned.split())
    if ext == "csv" and cleaned.startswith(("=", "+", "-", "@")):
        cleaned = cleaned.lstrip("=+-@").strip()
    if not cleaned:
        cleaned = "Pixem Design"
    max_len = 16 if ext == "dst" else 255
    return cleaned[:max_len].strip() or "Pixem Design"


def _build_writer_settings(ext: str) -> _WriterSettings:
    """Returns ``pystitch.write`` encoder flags tailored to ``ext``."""
    settings: _WriterSettings = {
        "full_jump": True,
        "trims": True,
        "encode": True,
    }
    if ext == "pes":
        # Write PES v6 so custom RGB values and thread chart metadata survive round-trips.
        settings["version"] = 6
    if ext == "csv":
        # Keep raw stitch coordinates verbatim in CSV without pystitch length re-splitting.
        settings["max_stitch"] = float("inf")
        settings["max_jump"] = float("inf")
        settings["explicit_trim"] = False
    return settings


class EmbroideryExporter:
    """Writes domain ``StitchPlan`` data to machine-embroidery files.

    Example:
        >>> exporter = EmbroideryExporter()
        >>> exporter.export(plan, "/tmp/design.pes", design_name="Pacman")
    """

    def __init__(self, thread_matcher: ThreadMatcher | None = None):
        """Initializes the instance.

        Args:
            thread_matcher: Optional custom ``ThreadMatcher`` used when
                ``snap_to_pec=True``, or None to use the default Brother PEC
                matcher.
        """
        self._thread_matcher = thread_matcher if thread_matcher is not None else ThreadMatcher()

    def _resolve_matcher(self, thread_palette: str | None) -> ThreadMatcher:
        """Return the ``ThreadMatcher`` for ``thread_palette`` or the default matcher."""
        if thread_palette is not None:
            return get_thread_matcher(thread_palette)
        return self._thread_matcher

    def export(
        self,
        plan: StitchPlan,
        filepath: str | os.PathLike[str],
        design_name: str = "Pixem Design",
        origin_mode: str = "design_center",
        snap_to_pec: bool = False,
        thread_palette: str | None = None,
    ) -> Path:
        """Encode and write ``plan`` to ``filepath``.

        Args:
            plan: Complete domain ``StitchPlan`` in world millimetres.
            filepath: Destination file path whose extension selects the format.
            design_name: Pattern metadata title embedded where supported.
            origin_mode: Origin reference (``"design_center"`` or ``"hoop_center"``).
            snap_to_pec: If True, quantize block thread colors to the active
                thread palette; if False, preserve exact project thread RGBs.
            thread_palette: Optional thread palette identifier overriding the
                exporter's default matcher, or None to keep existing block threads
                (when ``snap_to_pec=False``) or use the default matcher.

        Returns:
            Resolved ``Path`` written on success.

        Raises:
            EmptyStitchPlanError: If ``plan`` has zero needle stitches.
            TooManyColorChangesError: If the format rejects the block count.
            EmbroideryExportError: On unsupported formats, invalid options, or I/O errors.
        """
        out_path, ext = validate_output_path(filepath)
        if origin_mode not in VALID_ORIGIN_MODES:
            raise EmbroideryExportError(
                f"Invalid origin_mode {origin_mode!r}; expected 'design_center' or 'hoop_center'."
            )
        if thread_palette is not None and not has_thread_palette(thread_palette):
            raise EmbroideryExportError(f"Unknown thread palette {thread_palette!r}.")

        stats = plan.compute_stats()
        if stats.total_stitches == 0 or stats.bounds_mm is None:
            raise EmptyStitchPlanError("Cannot export a stitch plan with zero stitches.")

        origin_mm = resolve_origin_mm(plan, origin_mode, stats.bounds_mm)

        export_blocks = self.resolve_export_blocks(
            plan,
            snap_to_pec=snap_to_pec,
            thread_palette=thread_palette,
        )
        if not export_blocks:
            raise EmptyStitchPlanError("Cannot export a stitch plan with zero stitch runs.")
        if ext in {"pes", "pec"} and len(export_blocks) > PES_MAX_ENCODER_COLOR_STOPS:
            color_changes = len(export_blocks) - 1
            raise TooManyColorChangesError(
                f"Design has {len(export_blocks)} color stops ({color_changes} color changes), "
                f"exceeding the Brother .{ext} limit of {PES_MAX_COLOR_CHANGES} color changes "
                f"({PES_MAX_ENCODER_COLOR_STOPS} color stops)."
            )

        pystitch = _load_pystitch()
        safe_name = _sanitize_design_name(design_name, ext) if design_name else ""
        pattern = self._build_pattern(
            pystitch=pystitch,
            export_blocks=export_blocks,
            design_name=safe_name,
            origin_mm=origin_mm,
            is_pec_format=ext in {"pes", "pec"},
        )
        settings = _build_writer_settings(ext)
        self._write_pattern(
            pystitch=pystitch, pattern=pattern, out_path=out_path, settings=settings
        )
        return out_path

    def resolve_export_blocks(
        self,
        plan: StitchPlan,
        snap_to_pec: bool = False,
        thread_palette: str | None = None,
    ) -> list[ColorBlock]:
        """Resolve and coalesce contiguous export blocks after optional palette matching.

        Args:
            plan: Complete domain ``StitchPlan`` in world millimetres.
            snap_to_pec: If True, quantize block colors to the active thread
                palette and coalesce adjacent matching stops.
            thread_palette: Optional thread palette identifier overriding the
                exporter's default matcher, or ``None`` to keep existing block
                threads when ``snap_to_pec=False`` or use the default matcher
                when ``snap_to_pec=True``.

        Returns:
            Coalesced list of non-empty ``ColorBlock`` entries for export.
        """
        base_blocks = [
            block
            for block in plan.coalesced_export_blocks()
            if any(run.stitches for run in block.runs)
        ]
        if not snap_to_pec and thread_palette is None:
            return base_blocks

        matcher = self._resolve_matcher(thread_palette)
        if not snap_to_pec:
            return [
                ColorBlock(
                    color_hex=block.color_hex,
                    thread=matcher.match(block.color_hex, preserve_color=True),
                    runs=list(block.runs),
                    layer_uuid=block.layer_uuid,
                    partition_uuids=tuple(block.partition_uuids),
                    jump_threshold_mm=block.jump_threshold_mm,
                    is_basting=block.is_basting,
                    stop_after=block.stop_after,
                )
                for block in base_blocks
            ]

        merged: list[ColorBlock] = []
        for block in base_blocks:
            runs = [run for run in block.runs if run.stitches]
            if not runs:
                continue
            snapped_thread = matcher.match(block.color_hex, preserve_color=False)
            snapped_hex = snapped_thread.hex_color.lower()
            if (
                not merged
                or merged[-1].color_hex != snapped_hex
                or merged[-1].thread != snapped_thread
                or merged[-1].stop_after
                or merged[-1].is_basting
                or block.is_basting
            ):
                merged.append(
                    ColorBlock(
                        color_hex=snapped_hex,
                        thread=snapped_thread,
                        runs=runs,
                        layer_uuid=block.layer_uuid,
                        partition_uuids=tuple(block.partition_uuids),
                        jump_threshold_mm=block.jump_threshold_mm,
                        is_basting=block.is_basting,
                        stop_after=block.stop_after,
                    )
                )
                continue

            # When snapping collapses distinct colors into one stop, route the seam using the
            # same Band-1/2/3 threshold as intra-block planning.
            threshold = min(merged[-1].jump_threshold_mm, block.jump_threshold_mm)
            prev_last = merged[-1].runs[-1].stitches[-1]
            next_first = runs[0].stitches[0]
            gap_mm = math.hypot(next_first.x_mm - prev_last.x_mm, next_first.y_mm - prev_last.y_mm)
            if gap_mm > 0.35 + 1e-6:
                if (
                    gap_mm <= threshold
                    and not runs[0].trim_before
                    and next_first.command != StitchCommand.JUMP
                ):
                    runs[0] = replace(
                        runs[0],
                        stitches=[
                            Stitch(next_first.x_mm, next_first.y_mm, StitchCommand.JUMP),
                            *runs[0].stitches,
                        ],
                    )
                elif gap_mm > threshold and not runs[0].trim_before:
                    runs[0] = replace(runs[0], trim_before=True)

            merged_uuids = list(merged[-1].partition_uuids)
            for pid in block.partition_uuids:
                if not merged_uuids or merged_uuids[-1] != pid:
                    merged_uuids.append(pid)
            merged_layer = (
                merged[-1].layer_uuid if merged[-1].layer_uuid == block.layer_uuid else None
            )
            merged[-1] = ColorBlock(
                color_hex=snapped_hex,
                thread=snapped_thread,
                runs=[*merged[-1].runs, *runs],
                layer_uuid=merged_layer,
                partition_uuids=tuple(merged_uuids),
                jump_threshold_mm=threshold,
                is_basting=merged[-1].is_basting,
                stop_after=block.stop_after,
            )
        return merged

    def resolve_export_plan(
        self,
        plan: StitchPlan,
        snap_to_pec: bool = False,
        thread_palette: str | None = None,
    ) -> StitchPlan:
        """Return ``StitchPlan`` matching effective exported color stops and stitch counts.

        Args:
            plan: Complete domain ``StitchPlan`` in world millimetres.
            snap_to_pec: If True, quantize block colors to the active thread
                palette and coalesce adjacent matching stops.
            thread_palette: Optional thread palette identifier overriding the
                exporter's default matcher, or ``None`` to return ``plan``
                unchanged when ``snap_to_pec=False`` or use the default matcher
                when ``snap_to_pec=True``.

        Returns:
            Original ``plan`` when neither snapping nor a palette override is
            requested; otherwise a new ``StitchPlan`` with resolved blocks.
        """
        if not snap_to_pec and thread_palette is None:
            return plan
        return StitchPlan(
            hoop_size_mm=plan.hoop_size_mm,
            blocks=self.resolve_export_blocks(
                plan,
                snap_to_pec=snap_to_pec,
                thread_palette=thread_palette,
            ),
            warnings=list(plan.warnings),
            default_spm=plan.default_spm,
        )

    def _to_pystitch_thread(
        self, pystitch: _PystitchModule, thread_spec: ThreadSpec
    ) -> _PystitchThread:
        thread = pystitch.EmbThread(thread_spec.hex_color)
        thread.description = thread_spec.name
        if thread_spec.catalog_number is not None:
            thread.catalog_number = thread_spec.catalog_number
        if thread_spec.brand is not None:
            thread.brand = thread_spec.brand
        if thread_spec.chart is not None:
            thread.chart = thread_spec.chart
        return thread

    def _build_pattern(
        self,
        pystitch: _PystitchModule,
        export_blocks: Sequence[ColorBlock],
        design_name: str,
        origin_mm: tuple[float, float],
        is_pec_format: bool = False,
    ) -> _PystitchPattern:
        pattern = pystitch.EmbPattern()
        if design_name:
            pattern.metadata("name", design_name)

        for block_idx, block in enumerate(export_blocks):
            self._append_block_to_pattern(
                pystitch=pystitch,
                pattern=pattern,
                block=block,
                block_idx=block_idx,
                origin_mm=origin_mm,
                is_pec_format=is_pec_format,
            )

        pattern.add_command(pystitch.TRIM)
        pattern.add_command(pystitch.END)
        return pattern

    def _append_block_to_pattern(
        self,
        pystitch: _PystitchModule,
        pattern: _PystitchPattern,
        block: ColorBlock,
        block_idx: int,
        origin_mm: tuple[float, float],
        is_pec_format: bool = False,
    ) -> None:
        non_empty_runs = [run for run in block.runs if run.stitches]
        if not non_empty_runs:
            return

        pattern.add_thread(self._to_pystitch_thread(pystitch, block.thread))

        first_stitch = non_empty_runs[0].stitches[0]
        first_xy = _mm_to_units(first_stitch.x_mm, first_stitch.y_mm, origin_mm)
        if block_idx > 0:
            # Cut previous color thread before advancing to the next color stop.
            pattern.add_command(pystitch.TRIM)
            pattern.add_command(pystitch.COLOR_CHANGE)
        pattern.add_stitch_absolute(pystitch.JUMP, first_xy[0], first_xy[1])

        # Track consecutive NEEDLE_AT coordinates after quantization; cleared across
        # JUMP/TRIM/COLOR_CHANGE so the landing needle drop after a move is preserved.
        last_needle_xy: tuple[int, int] | None = None
        last_needle_mm: tuple[float, float] | None = None
        prev_needle_mm: tuple[float, float] | None = None

        for run_idx, run in enumerate(non_empty_runs):
            if run_idx > 0 and run.trim_before:
                pattern.add_command(pystitch.TRIM)
                run_first = run.stitches[0]
                run_first_xy = _mm_to_units(run_first.x_mm, run_first.y_mm, origin_mm)
                if run_first.command != StitchCommand.JUMP:
                    pattern.add_stitch_absolute(pystitch.JUMP, run_first_xy[0], run_first_xy[1])
                last_needle_xy = None
                last_needle_mm = None
                prev_needle_mm = None

            for stitch_idx, stitch in enumerate(run.stitches):
                ix, iy = _mm_to_units(stitch.x_mm, stitch.y_mm, origin_mm)
                if stitch.command == StitchCommand.JUMP:
                    # Skip duplicate JUMP if the block entry JUMP already moved to first_xy.
                    is_duplicate_block_jump = (
                        run_idx == 0 and stitch_idx == 0 and (ix, iy) == first_xy
                    )
                    if not is_duplicate_block_jump:
                        if (
                            is_pec_format
                            and last_needle_xy is not None
                            and last_needle_mm is not None
                        ):
                            jump_dist_mm = (
                                math.hypot(ix - last_needle_xy[0], iy - last_needle_xy[1])
                                / UNITS_PER_MM
                            )
                            # pystitch.PecWriter encodes every non-initial JUMP with TRIM_CODE
                            # (0x20). Sew short Band-2 jumps as direct stitches so Brother
                            # machines do not trim, and add lock stitches around long jumps.
                            if jump_dist_mm <= PEC_MAX_TRIMLESS_JUMP_MM:
                                continue
                            last_needle_xy, last_needle_mm, prev_needle_mm = _emit_pec_lock_points(
                                pystitch,
                                pattern,
                                _build_pec_tie_off_points(last_needle_mm, prev_needle_mm),
                                origin_mm,
                                last_needle_xy,
                                last_needle_mm,
                                prev_needle_mm,
                            )
                            pattern.add_stitch_absolute(pystitch.JUMP, ix, iy)
                            last_needle_xy = None
                            last_needle_mm = None
                            prev_needle_mm = None
                            tie_in_pts = _build_pec_tie_in_points(run.stitches[stitch_idx + 1 :])
                            if tie_in_pts:
                                last_needle_xy, last_needle_mm, prev_needle_mm = (
                                    _emit_pec_lock_points(
                                        pystitch,
                                        pattern,
                                        tie_in_pts,
                                        origin_mm,
                                        last_needle_xy,
                                        last_needle_mm,
                                        prev_needle_mm,
                                    )
                                )
                            continue

                        pattern.add_stitch_absolute(pystitch.JUMP, ix, iy)
                        last_needle_xy = None
                        last_needle_mm = None
                        prev_needle_mm = None
                    continue

                if stitch.command == StitchCommand.TRIM:
                    pattern.add_command(pystitch.TRIM)
                    last_needle_xy = None
                    last_needle_mm = None
                    prev_needle_mm = None
                    continue

                if last_needle_xy is not None and (ix, iy) == last_needle_xy:
                    continue

                pattern.add_stitch_absolute(pystitch.NEEDLE_AT, ix, iy)
                last_needle_xy = (ix, iy)
                prev_needle_mm = last_needle_mm
                last_needle_mm = (stitch.x_mm, stitch.y_mm)

        if block.stop_after:
            pattern.add_command(pystitch.STOP)

    def _write_pattern(
        self,
        pystitch: _PystitchModule,
        pattern: _PystitchPattern,
        out_path: Path,
        settings: _WriterSettings,
    ) -> None:
        too_many_exc = pystitch.exceptions.TooManyColorChangesError
        try:
            # Keep out_path.suffix on the temp file so pystitch infers the same encoder.
            with atomic_temp_output(out_path) as tmp_path:
                pystitch.write(pattern, tmp_path, settings)
        except too_many_exc as exc:
            raise TooManyColorChangesError(
                f"Format rejected color change count (Brother PES/PEC supports at most "
                f"{PES_MAX_COLOR_CHANGES} color changes / {PES_MAX_ENCODER_COLOR_STOPS} "
                f"color stops): {exc}"
            ) from exc
        except (AssertionError, KeyError, OSError, ValueError, struct.error) as exc:
            raise EmbroideryExportError(
                f"Failed to export embroidery file '{out_path}': {exc}"
            ) from exc
