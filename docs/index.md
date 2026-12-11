---
icon: material/home
description: Cross-platform pixel-art to machine-embroidery desktop application with five fill modes, interactive stitch simulation, 1:1 scale printing, and nine machine formats.
hide:
  - navigation
---

# Pixem

![Pixem Logo](assets/logo.png){ width="240" }

/// caption
Transform pixel art and 8-bit bitmap text into production-ready machine embroidery patterns.
///

[:material-download: Install & Quick Start](install.md){ .md-button .md-button--primary }
[:material-compass-outline: Guided Tutorial](tutorial.md){ .md-button }
[:material-keyboard-outline: Keyboard Shortcuts](keyboard_shortcuts.md){ .md-button }

Pixem turns pixel art into machine embroidery patterns. Import or draw sprite artwork, tune layer fill settings, and optimize color partition routes. Preview thread shading and needle drops, then export machine files and `1:1` placement sheets.

---

## Workspace Views

Inspect pixels, shaded thread textures, vector needle penetrations, live stitch playback, and dedicated editors in one workspace:

=== "Pixel View"

    Arrange layers inside your active embroidery hoop with physical `mm` / `in` rulers, snapping, and interactive scale/rotation handles.

    ![Pixem Pixel View](assets/screenshot_pixel_view.png)

    /// caption
    Main window in Pixel View (`Ctrl+1`) showing a `7x5 in` hoop, physical rulers, dock toolbars, and layer/embroidery panels.
    ///

=== "Realistic Stitch View"

    Preview shaded thread paths approximating physical thread thickness and surface sheen before sewing on fabric.

    ![Pixem Realistic Stitch View](assets/screenshot_realistic_view.png){ loading=lazy }

    /// caption
    Realistic Stitch View (`Ctrl+2`) rendered from the asynchronous `StitchPlanCache`.
    ///

=== "Technical Stitch View"

    Inspect exact needle penetration dots, block start/end markers, dashed jump stitches, and per-stitch hover telemetry.

    ![Pixem Technical Stitch View](assets/screenshot_technical_view.png){ loading=lazy }

    /// caption
    Technical Stitch View (`Ctrl+3`) zoomed in to inspect needle drops, start/end markers, and jump lines.
    ///

=== "Stitch Simulator"

    Step forward and backward stitch-by-stitch or color-by-color with a color-segmented timeline scrubber and needle crosshair.

    ![Pixem Stitch Simulator](assets/screenshot_stitch_simulator.png){ loading=lazy }

    /// caption
    Interactive Stitch Simulator (`Ctrl+Shift+P`) scrubbed mid-design with live color stop readout.
    ///

=== "Partition Editor"

    Paint pixel membership, inspect execution order, and add or auto-optimize connecting travel paths to eliminate unnecessary jump stitches.

    ![Pixem Partition Editor](assets/screenshot_partition_editor.png){ loading=lazy }

    /// caption
    Partition Editor (`Ctrl+Alt+P`) inspecting pixel `Rect` order and connecting `Path` routes.
    ///

=== "Pixel Editor"

    Touch up individual pixels, sample colors, and expand the layer palette without leaving Pixem.

    ![Pixem Pixel Editor](assets/screenshot_pixel_editor.png){ loading=lazy }

    /// caption
    Pixel Editor (`Layer -> Edit Layer Pixels`) with `Flood Fill`, `Replace Color`, grid overlay, and layer color palette.
    ///

---

## Features

| Capability | Details |
| :--- | :--- |
| :material-layers-outline: **Pixel & Text Layers** | Import raster sprites (`ImageLayer`) with optional `Crop to content` or generate 8-bit `PETSCII` and `ATASCII` bitmap text (`TextLayer`), with non-destructive `PAR`, rotation, flip, alignment, and `Fit to Hoop`. |
| :material-texture: **Five Embroidery Fill Modes** | Digitize pixels with `Contour Fill`, `Auto Fill`, `Legacy Fill`, `Circular Fill`, or `Cross Stitch (X)`, with pull compensation, underlay, row spacing, and custom jump thresholds. |
| :material-eye-outline: **Three Canvas View Modes + Quick-Peek** | Switch between `Pixel View`, `Realistic Stitch View`, and `Technical Stitch View`, toggle jump lines and pixel underlay, or hold ++grave++ to quick-peek pixels. |
| :material-play-circle-outline: **Interactive Stitch Simulator** | Scrub along proportional color-stop bands, step by `1` or `10` stitches, jump between color stops, and adjust playback speed (`0.25x`–`16x`). |
| :material-vector-polyline-edit: **Partition & Pixel Editors** | Edit layer pixels with `Pencil`, `Eraser`, `Eyedropper`, `Flood Fill`, and `Replace Color`, recolor partitions while keeping routes, and optimize routes (`Optimize All Partitions`) to hide travel under later-stitched colors. |
| :material-export-variant: **9 Machine Export Formats & 11 Thread Palettes** | Export directly to `.pes`, `.dst`, `.exp`, `.jef`, `.vp3`, `.pec`, `.xxx`, `.u01`, and `.csv` with `Design Center` / `Hoop Center` alignment, `11` built-in manufacturer thread palettes (plus `.gpl` import), and optional `CIEDE2000` palette snapping. |
| :material-printer: **1:1 Scale Report & PDF** | Preview, print, and export `300 DPI` PDF operator sheets with Job Overview, Color Sequence swatches, tiled `1:1` placement templates, crop marks, and `50 mm` / `2 in` calibration rulers. |
| :material-undo-variant: **Undo / Redo & `.pixemproj`** | Full command-based undo/redo history and self-contained `.pixemproj` TOML project files preserving embedded artwork, partitions, routes, and embroidery settings. |
| :material-robot-outline: **Optional MCP Server (Experimental)** | Disabled by default and totally optional—Pixem works completely without any AI agent. Start with `--mcp` to try the experimental localhost Streamable HTTP `MCP` server with an AI agent. |

---

## Quick Start

1. **Install** Pixem from [Pre-compiled Binaries](install.md#installation) or run it from source with Python 3.12+.
2. **Open a project or sprite** using `File -> Open Image or Project` (++ctrl+o++), drag-and-drop, or the bundled `examples/pacman.pixemproj`.
3. **Preview, optimize, and export**:

    - Press ++ctrl+alt+p++ to inspect and optimize a partition's stitch route with ++o++.
    - Press ++ctrl+2++ or ++ctrl+3++ to preview stitches, and ++ctrl+shift+p++ to run the Stitch Simulator.
    - Press ++ctrl+e++ to export a machine file (`.pes`, `.dst`, etc.) and ++ctrl+p++ to print a `1:1` placement sheet.

---

## Typical Workflow

```mermaid
flowchart LR
    Import["`**1. Import / Draw**
    ImageLayer · TextLayer
    Pixel Editor`"] --> Arrange["`**2. Arrange & Route**
    Hoop Fit · Fill Mode
    Partition Editor (O)`"]
    Arrange --> Preview["`**3. Preview & Simulate**
    Realistic · Technical
    Stitch Simulator`"]
    Preview --> Export["`**4. Export & Print**
    9 Formats · 11 Palettes
    1:1 Scale PDF`"]
```

Follow the [Guided Tutorial](tutorial.md) for a step-by-step walkthrough.

---

## Support

- **Discord:** Join the `#pixem` channel under **Misc Projects** on [Discord](https://discord.gg/r5aMn6Cw5q) for questions, showcase, and discussion.
- **GitHub Issues:** Report bugs or request features on [GitHub Issues](https://github.com/ricardoquesada/pixem/issues).
