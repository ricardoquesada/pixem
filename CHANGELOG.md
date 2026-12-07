# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [v0.4.0] - 2026-12-07

### Added
- Add horizontal and vertical canvas rulers (`Ctrl+R`) with millimeter and inch units and a corner unit toggle.
- Support touchpad pinch zoom, cursor-anchored wheel zoom, a `10%` to `1200%` zoom range, and a status-bar zoom menu.
- Add arrow-key layer nudges (`0.5 mm`, or `5.0 mm` with `Shift`) and orientation-aware move, resize, and rotation cursors.
- Add a quick pixel-view peek key (`` ` ``) and a `Show Faint Pixel Underlay` (`Ctrl+U`) toggle in stitch views.
- Show stitch coordinates, thread color, length, layer, partition, and underlay status in the status bar on pointer hover.
- Add `Follow Needle` camera tracking and shuttle keys (`J`, `L`, `,`, `.`, `<`, `>`, `[`, `]`) to the Stitch Simulator.
- Support `Space` plus drag pan in both the Partition Editor and the Pixel Editor.
- Support continuous strokes, `+`/`-`/`0` zoom keys, and live pixel coordinates in the Pixel Editor.
- Add the `Optimize Route` dialog in the Partition Editor to route travel paths under later colors or over low-contrast colors.
- Add the `pixem_optimize_partition_route` MCP tool with undo support and path options.
- Add layer visibility checkboxes and dimmed hidden labels in the Layers dock, plus an opacity percentage spinbox.
- Add canvas, Layers dock, and Partitions dock context menus, plus drag-and-drop project open and staggered image layer import.
- Add a `Save`, `Discard`, and `Cancel` prompt when you close dirty tabs, and focus open tabs instead of duplicates.
- Add `Escape` drag cancel on the canvas and a live jump-stitch count in the status bar.

### Changed
- Set default row spacing to `0.35 mm` and unify default embroidery parameters across layers and editors.
- Stitch `Contour Fill` as a continuous outward spiral that ends on the exit corner without diagonal inner ridges.
- Route `Cross Stitch (X)` diagonal connectors through each pixel center and keep travel inside existing diagonals.
- Disable the `Pull Compensation (mm):` spinbox when a layer uses `Cross Stitch (X)`.
- Export Brother PES and PEC jumps up to `12.7 mm` as direct stitches, and wrap longer jumps with lock stitches.
- Draw trimless jumps in amber and trimmed jumps in gray, and show `Auto (3.0 mm)` when minimum jump length is `0.0`.
- Exclude zoom actions from undo history, and merge consecutive opacity or nudge edits into one undo step.
- Apply `Layer Properties` spinbox edits only after input finishes.
- Center the hoop outline on the design in `Design Center` mode and center multi-tile `1:1` templates on report pages.
- Expand image file dialog filters to `.jpeg`, `.webp`, and `.gif`, and complete Spanish UI translations.

### Fixed
- Save `.pixemproj` files atomically, report PNG, SVG, and MCP port errors, and stop the MCP server cleanly on exit.
- Fix a crash when you close modal dialogs while background digitization finishes in `Cross Stitch (X)` mode.
- Fix pencil and eraser strokes on indexed and monochrome images in the Pixel Editor, and avoid false warnings on cancel.
- Preserve fractional custom hoop sizes in Preferences, and toggle hoop visibility on the active project.
- Keep text contrast legible on color picker buttons across Preferences and `Font Selection`.
- Reject empty text in `Font Selection` and layer text edits, and skip out-of-range glyphs in truncated bitmap font files.
- Ignore resize and rotation handles on hidden layers, and count only pixel rectangles in status-bar pixel totals.
- Produce valid XML with escaped names and empty layer lists in legacy Ink/Stitch SVG exports.
- Fix Windows preference boolean reads, report header text fit, missing-screen dialog guards, and standalone dialog exits.

### Performance
- Speed up selection order updates and shape deletion on large partitions in the Partition Editor.
- Avoid extra allocations during stitch hover inspection and Pixel Editor repaints.

### Documentation
- Add an 8-page MkDocs Material User Guide under `docs/` with `mafalda.pixemproj` screenshots and a GitHub Pages workflow.
- Update `pixem-optimize-stitch-route` to use `pixem_optimize_partition_route` and review embroidery settings.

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
