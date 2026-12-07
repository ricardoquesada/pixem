# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [v0.4.0] - 2026-12-??

## [v0.3.0] - 2026-12-06

### Added
- Standalone pure-Python embroidery digitizing engine (`src/embroidery/`) with `LayerTransform` affine mapping, five fill modes (`auto_fill`, `legacy_fill`, `contour_fill`, `circular_fill`, `cross_stitch`), running/lock stitches, and CIEDE2000 Brother PEC thread palette matching.
- Direct machine-embroidery file export (`.pes`, `.dst`, `.exp`, `.jef`, `.vp3`, `.pec`, `.xxx`, `.u01`, `.csv`) with pre-export telemetry, non-blocking hoop/color-stop warnings, origin alignment (`Design Center` / `Hoop Center`), and optional Brother PEC palette snapping (`EmbroideryExportOptionsDialog`).
- Live Realistic Thread and Technical Vector stitch canvas views (`src/stitch_rendering.py`, `src/canvas.py`) backed by an asynchronous two-tier `StitchPlanCache`, plus an interactive `StitchPlayerWidget` playback simulator (`Ctrl+Shift+P`, `K` play/pause).
- Native Embroidery Report & 1:1 Scale Printing (`File -> Print / Report...`, `Ctrl+P`, toolbar print button) with `QPrintPreviewWidget`, Job Overview, ordered Color Sequence with isolated block thumbnails over a faint silhouette, true `1:1` Placement Templates with origin crosshairs, dimension callouts, stacked `50 mm` / `2 in` calibration rulers, multi-page tiling with corner crop marks and auto-rotation, configurable estimation settings, and atomic 300 DPI PDF export.
- Four MCP embroidery tools (`pixem_set_layer_embroidery_params`, `pixem_get_stitch_plan_summary`, `pixem_export_embroidery`, `pixem_render_stitch_preview`).
- Comprehensive unit and offscreen UI test suites covering digitization, export, stitch playback, MCP, report generation, and `1:1` print scaling.

### Changed
- Reassigned `Edit Partition` keyboard shortcut from `Ctrl+P` to `Ctrl+Alt+P` so `Ctrl+P` opens `Print / Report...`.
- Split runtime (`requirements.txt`) and development/packaging (`requirements-dev.txt`) dependencies and bumped release CI to Python 3.12.
- Resolved pre-existing `ruff` lint errors (`src/image_parser.py`), `black` formatting (`src/about_dialog.py`), and `QImage.mirrored` deprecation warnings (`src/layer.py`).

## [v0.2.0] - 2026-06-30

### Added
- Model Context Protocol (MCP) server support with thread-safe bridge, enabling external AI agent interaction (exposed tools: `find_auto_path`, `set_partition_route`, `get_partition_route`, etc.).
- Interactive canvas handles for scaling, rotating, and mirroring layers.
- Canvas grid and snapping functionality.
- Tab-level unsaved change (dirty) indicators.
- Pixel Editor Dialog for editing individual layer pixels.
- Support for opening project or image files directly from the command line.
- Local undo/redo stack for the partition editor and keyboard shortcuts for actions in the edit partition view.
- Background worker thread offloading for image layer partition processing to keep the UI responsive.
- Documentation for `optimize-stitch-route` agent skill.
- Unit tests for the command-line interface, canvas snapping, Pixel Editor, and MCP server.

### Changed
- Extracted layer hit testing logic to helper methods to deduplicate mouse events.
- Renamed partition "path" property and related methods to "route".

## [v0.1.5] - 2026-02-05

Initial public release
