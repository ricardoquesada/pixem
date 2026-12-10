# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [v0.5.1] - 2026-12-10

### Added
- Show unique color counts, opaque pixel counts, and a large-image warning in `Import Image Options`.
- Update the color count, pixel count, and warning live when you toggle `Crop to content`.
- Show a cancellable progress dialog with live color progress during long image imports.

### Fixed
- Fix macOS app launch failures on signed and notarized releases under Hardened Runtime.
- Prevent empty project tabs when you cancel an image import from `File -> Open`.

### Documentation
- State in `README.md` and the User Guide that the MCP server is optional and experimental.

## [v0.5.0] - 2026-12-10

### Added
- Bundle 11 built-in manufacturer thread palettes and support custom `.gpl` palette import across dialogs, reports, and MCP tools.
- Add an `Import Image Options` preview dialog and a `Crop to Content` (`Layer -> Crop to Content`) action to trim outer margins.
- Add an optional `crop_to_content` argument to the `pixem_add_layer` MCP tool.
- Add a centered Welcome Screen with quick buttons and up to eight disambiguated recent projects when no tab is open.
- Add a searchable `Keyboard Shortcuts...` dialog (`F1`) under the `Help` menu.
- Add an `Export Embroidery...` button and vector icons for all toolbar and dock-toolbar actions across platforms.
- Add `Layers` and `Partitions` dock toolbars, partition pixel and path counts, and `Optimize All Partitions` (`Ctrl+Shift+O`).
- Add `Partition -> Change Color...` to recolor a partition while preserving its custom stitch route.
- Add `Flood Fill` (`G`), `Replace Color` (`R`), `Reset Zoom` (`0` / `Ctrl+0`), and `Zoom to Fit` (`Ctrl+9`) to the Pixel Editor.
- Add a live coordinate and zoom status bar, `Reset Zoom`, `Zoom to Fit`, and route optimization summaries to the Partition Editor.
- Add editable physical `Size (mm):` width and height spinboxes to the `Layer Properties` dock.
- Show a live numeric HUD readout near the pointer when you move, scale, or rotate a layer on the canvas.
- Support `Delete` and `Backspace` shortcuts to remove the selected layer or partition.
- Show confirmation messages when you save report defaults, export a PDF report, or export a PNG image.

### Changed
- Center the workspace viewport and allow free-camera panning with `Space` + drag, middle-drag, or scroll gestures in both editors and the main canvas.
- Lock aspect ratio by default during corner-handle scaling on `Square`, `VGA / NTSC`, and `PAL-N` layers, and hold `Shift` to toggle it.
- Name imported image layers from their filename and text layers from their text content instead of generic numbers.
- Place dropped images under the pointer on the panned canvas and remember the last directory for project and image file dialogs.
- Disambiguate duplicate filenames in `Recent Files` and show full paths as tooltips.
- Enable the pixel grid by default in both editors and prompt to regenerate partitions only when custom routing exists.
- Use a checkerboard backdrop in the `Font Selection` preview so light thread colors stay legible.
- Remove `networkx` and `pillow` from runtime dependencies.
- Update Spanish UI translations across all dialogs, menus, panels, and shortcut entries.

### Fixed
- Escape ampersands in `Rendering & Thread Palette` and `Grid & Snapping` group titles so Qt shows literal `&` characters.
- Fix `Contour Fill` entry geometry, running-stitch pull compensation, duplicate layer identifiers, and stitch hover inspection edge cases.
- Reject corrupt project, layer, partition, and image data on load, clamp saved preferences, and write SVG and PNG exports atomically.
- Restore deleted layers to their original stack order on undo and preserve existing project palettes on legacy files.
- Prevent hung MCP server shutdowns, validate MCP inputs, keep cached plans valid across renames, and guard report exports.

### Performance
- Accelerate image loading, opaque-pixel route graph construction, and color replacement in both editors.
- Speed up `Stitch Simulator` playback and `Technical Stitch View` rendering via incremental updates and batched needle dots.
- Index stitch segments spatially for fast hover lookup and cache unchanged color-block metrics.

### Documentation
- Refresh all eight User Guide screenshots and update docs and `README.md` for `v0.5.0` features, shortcuts, and controls.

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
