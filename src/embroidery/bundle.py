# Pixem
# Copyright 2026 - Ricardo Quesada

"""Multi-format ``Export All Formats (.zip)`` embroidery bundle generator."""

from __future__ import annotations

import os
import re
import tempfile
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .exporter import SUPPORTED_MACHINE_FORMATS, EmbroideryExporter, atomic_temp_output
from .model import EmbroideryExportError, EmptyStitchPlanError, StitchPlan, compute_block_stats
from .report import format_duration_hms
from .threads import format_thread_catalog

__all__ = [
    "DEFAULT_BUNDLE_FORMATS",
    "BundleExportResult",
    "build_bundle_readme",
    "export_all_formats_bundle",
]

DEFAULT_BUNDLE_FORMATS: tuple[str, ...] = tuple(
    ext for ext, _label, _pat in SUPPORTED_MACHINE_FORMATS
)

_FORMAT_MACHINE_NOTES: dict[str, str] = {
    "pes": "Brother / Baby Lock / Bernina Deco home machines",
    "dst": "Tajima & universal commercial multi-needle machines",
    "exp": "Melco / Bernina commercial & home machines",
    "jef": "Janome / Elna home embroidery machines",
    "vp3": "Husqvarna Viking / Pfaff embroidery machines",
    "pec": "Brother PEC compact stitch format",
    "xxx": "Singer / Compucon home embroidery machines",
    "u01": "Barudan industrial embroidery machines",
    "csv": "Human-readable stitch coordinate table",
}

_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True, slots=True)
class BundleExportResult:
    """Summary of an ``Export All Formats`` archive or folder export."""

    output_path: Path
    written_files: tuple[str, ...]
    written_formats: tuple[str, ...]
    skipped_formats: tuple[tuple[str, str], ...]


def _sanitize_stem(name: str) -> str:
    cleaned = _SAFE_STEM_RE.sub("_", name.strip()).strip("._-")
    return cleaned or "pixem_design"


def build_bundle_readme(
    design_name: str,
    plan: StitchPlan,
    written_formats: Sequence[str],
    skipped_formats: Sequence[tuple[str, str]] = (),
) -> str:
    """Builds a concise shop-ready ``README.txt`` describing the exported bundle."""
    stats = plan.compute_stats()
    blocks = plan.coalesced_export_blocks()
    if stats.bounds_mm is not None:
        w_mm = stats.bounds_mm[2] - stats.bounds_mm[0]
        h_mm = stats.bounds_mm[3] - stats.bounds_mm[1]
    else:
        w_mm, h_mm = 0.0, 0.0

    lines: list[str] = [
        f"Pixem Embroidery Bundle — {design_name}",
        "=" * 56,
        "",
        "Design Summary",
        "--------------",
        f"  Dimensions:    {w_mm:.1f} x {h_mm:.1f} mm ({w_mm / 25.4:.2f} x {h_mm / 25.4:.2f} in)",
        f"  Stitches:      {stats.total_stitches:,}",
        f"  Color Stops:   {len(blocks)}",
        f"  Trims:         {stats.total_trims}",
        f"  Est. Sew Time: {format_duration_hms(stats.estimated_duration_sec)}",
        "",
        "Included Machine Formats",
        "------------------------",
    ]
    for ext in written_formats:
        note = _FORMAT_MACHINE_NOTES.get(ext, ext.upper())
        lines.append(f"  .{ext:<4}  {note}")

    if skipped_formats:
        lines.extend(["", "Skipped Formats", "---------------"])
        for ext, reason in skipped_formats:
            lines.append(f"  .{ext:<4}  {reason}")

    lines.extend(["", "Color Sewing Sequence", "---------------------"])
    for idx, block in enumerate(blocks, start=1):
        b_stats = compute_block_stats(block)
        catalog = format_thread_catalog(block.thread)
        suffix = f" ({catalog})" if catalog else ""
        stop_note = " [MACHINE STOP]" if block.stop_after else ""
        basting_note = " [BASTING]" if block.is_basting else ""
        lines.append(
            f"  #{idx:02d}  {block.thread.name}{suffix}  {block.color_hex.upper()}"
            f"  —  {b_stats.needle_stitches:,} stitches{basting_note}{stop_note}"
        )

    lines.append("")
    return "\n".join(lines)


def export_all_formats_bundle(
    plan: StitchPlan,
    output_path: str | os.PathLike[str],
    *,
    design_name: str = "Pixem Design",
    origin_mode: str = "design_center",
    snap_to_pec: bool = False,
    thread_palette: str | None = None,
    formats: Sequence[str] = DEFAULT_BUNDLE_FORMATS,
    preview_png_bytes: bytes | None = None,
    report_pdf_bytes: bytes | None = None,
) -> BundleExportResult:
    """Exports ``plan`` into all supported machine formats plus README, PNG, and PDF.

    When ``output_path`` ends with ``.zip``, writes a single atomic zip archive
    with all files nested cleanly under ``<stem>/``. Otherwise creates/populates
    ``output_path`` as an output directory.

    Args:
        plan: Complete digitized ``StitchPlan``.
        output_path: Destination ``.zip`` path or target directory path.
        design_name: Metadata title and archive root folder stem.
        origin_mode: Machine coordinate origin (``"design_center"`` or ``"hoop_center"``).
        snap_to_pec: Whether to snap colors to ``thread_palette``.
        thread_palette: Optional thread palette identifier.
        formats: Machine format extensions to include.
        preview_png_bytes: Optional pre-rendered realistic PNG preview payload.
        report_pdf_bytes: Optional pre-rendered 300 DPI PDF operator report payload.

    Returns:
        ``BundleExportResult`` listing written files and any skipped formats.

    Raises:
        EmptyStitchPlanError: If ``plan`` has zero needle stitches.
        EmbroideryExportError: If zero machine formats could be written or I/O fails.
    """
    stats = plan.compute_stats()
    if stats.total_stitches == 0 or stats.bounds_mm is None:
        raise EmptyStitchPlanError("Cannot export a bundle from a stitch plan with zero stitches.")

    dest = Path(output_path)
    is_zip = dest.suffix.lower() == ".zip"
    stem = _sanitize_stem(dest.stem if is_zip else (design_name or dest.name))
    exporter = EmbroideryExporter()

    written_formats: list[str] = []
    skipped_formats: list[tuple[str, str]] = []
    staged_files: list[tuple[str, bytes]] = []

    with tempfile.TemporaryDirectory(prefix="pixem_bundle_") as tmpdir:
        for raw_ext in formats:
            ext = raw_ext.lstrip(".").lower()
            out_file = Path(tmpdir) / f"{stem}.{ext}"
            try:
                exporter.export(
                    plan=plan,
                    filepath=out_file,
                    design_name=design_name,
                    origin_mode=origin_mode,
                    snap_to_pec=snap_to_pec,
                    thread_palette=thread_palette,
                )
                staged_files.append((out_file.name, out_file.read_bytes()))
                written_formats.append(ext)
            except EmbroideryExportError as exc:
                skipped_formats.append((ext, str(exc)))

    if not written_formats:
        reasons = "; ".join(f".{ext}: {msg}" for ext, msg in skipped_formats)
        raise EmbroideryExportError(f"Failed to export any machine format ({reasons}).")

    if preview_png_bytes:
        staged_files.append((f"{stem}_preview.png", preview_png_bytes))
    if report_pdf_bytes:
        staged_files.append((f"{stem}_report.pdf", report_pdf_bytes))

    readme_text = build_bundle_readme(design_name, plan, written_formats, skipped_formats)
    staged_files.append(("README.txt", readme_text.encode("utf-8")))

    try:
        if is_zip:
            dest.parent.mkdir(parents=True, exist_ok=True)
            with (
                atomic_temp_output(dest, suffix=".zip") as tmp_zip,
                zipfile.ZipFile(tmp_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf,
            ):
                for filename, payload in staged_files:
                    zf.writestr(f"{stem}/{filename}", payload)
            written_names = tuple(f"{stem}/{name}" for name, _ in staged_files)
        else:
            dest.mkdir(parents=True, exist_ok=True)
            for filename, payload in staged_files:
                (dest / filename).write_bytes(payload)
            written_names = tuple(name for name, _ in staged_files)
    except OSError as exc:
        raise EmbroideryExportError(f"Failed to write bundle '{dest}': {exc}") from exc

    return BundleExportResult(
        output_path=dest.resolve(),
        written_files=written_names,
        written_formats=tuple(written_formats),
        skipped_formats=tuple(skipped_formats),
    )
