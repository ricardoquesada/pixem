---
icon: material/home
description: Cross-platform pixel-art to machine-embroidery desktop app with five fill modes, fabric presets, stitch simulation, 1:1 printing, and nine machine formats.
hide:
  - navigation
---

# Pixem

![Pixem Logo](assets/logo.png){ width="240" }

/// caption
Convert pixel art and 8-bit bitmap text into machine-embroidery patterns.
///

[:material-download: Install & Quick Start](install.md){ .md-button .md-button--primary }
[:material-compass-outline: Guided Tutorial](tutorial.md){ .md-button }
[:material-keyboard-outline: Keyboard Shortcuts](keyboard_shortcuts.md){ .md-button }

Pixem converts pixel art into machine-embroidery files. Import or draw sprites, pick a fabric preset, and optimize stitch routes. Check stitch density, simulate playback, and export machine files or `1:1` placement sheets.

---

## Workspace Views

Inspect pixels, shaded threads, needle drops, stitch playback, and dedicated editors in one workspace:

=== "Pixel View"

    Arrange layers inside your hoop with `mm` / `in` rulers, snapping, and interactive scale and rotation handles.

    ![Pixem Pixel View](assets/screenshot_pixel_view.png)

    /// caption
    Main window in Pixel View (`Ctrl+1`) showing a `7x5 in` hoop, rulers, and layer panels.
    ///

=== "Realistic Stitch View"

    Preview shaded thread paths that show stitch direction, overlap density, and thread sheen.

    ![Pixem Realistic Stitch View](assets/screenshot_realistic_view.png){ loading=lazy }

    /// caption
    Realistic Stitch View (`Ctrl+2`) rendered from the background stitch cache.
    ///

=== "Technical Stitch View"

    Inspect needle drops, block start and end markers, dashed jump stitches, and hover telemetry.

    ![Pixem Technical Stitch View](assets/screenshot_technical_view.png){ loading=lazy }

    /// caption
    Technical Stitch View (`Ctrl+3`) showing needle penetrations, start and end markers, and jump lines.
    ///

=== "Stitch Simulator"

    Step forward or backward stitch-by-stitch or color-by-color with a color-segmented timeline scrubber.

    ![Pixem Stitch Simulator](assets/screenshot_stitch_simulator.png){ loading=lazy }

    /// caption
    Stitch Simulator (`Ctrl+Shift+P`) scrubbed mid-design with live color stop readout.
    ///

=== "Partition Editor"

    Paint pixel membership, inspect sewing order, and optimize travel paths to remove visible jump stitches.

    ![Pixem Partition Editor](assets/screenshot_partition_editor.png){ loading=lazy }

    /// caption
    Partition Editor (`Ctrl+Alt+P`) showing pixel `Rect` order and connecting `Path` routes.
    ///

=== "Pixel Editor"

    Edit pixels, sample colors, and update the layer palette inside Pixem.

    ![Pixem Pixel Editor](assets/screenshot_pixel_editor.png){ loading=lazy }

    /// caption
    Pixel Editor (`Layer -> Edit Layer Pixels`) with `Flood Fill`, `Replace Color`, grid overlay, and palette.
    ///

---

## Features

| Capability | Details |
| :--- | :--- |
| :material-layers-outline: **Image Prep, Layers & Tools** | Import images with `Crop to content`, `Pixel Downscale`, `Color Reduction`, `Ignore Specks`, and `Fabric Knock-Out`. Add `PETSCII` / `ATASCII` text, lock layers (`Ctrl+L`), recolor palettes (`Ctrl+Shift+C`), add patch borders, and generate test swatches. |
| :material-texture: **5 Fill Modes & 8 Fabric Presets** | Digitize with `Contour`, `Auto`, `Legacy`, `Circular`, or `Cross Stitch (X)`. Apply `8` Fabric Presets, `Basting Box`, and `Remove Hidden Overlaps`. |
| :material-eye-outline: **Views, Density & Pre-Flight** | Switch between Pixel, Realistic, and Technical views. Toggle `Show Density Map` (`Ctrl+Shift+M`), `Show Jump Stitches`, `Show Faint Pixel Underlay`, Quick-Peek (++grave++), and live **Pre-Flight Checks**. |
| :material-play-circle-outline: **Sequence & Stitch Simulator** | Reorder cross-layer blocks in the **Sequence** dock with `Group Colors` and `MACHINE STOP` dividers. Find stitches (`Ctrl+Shift+F`) and simulate playback from `0.25x` to `128x`. |
| :material-vector-polyline-edit: **Partition & Pixel Editors** | Edit pixels with `Pencil`, `Eraser`, `Eyedropper`, `Flood Fill`, and `Replace Color`. Optimize routes (`Ctrl+Shift+O`) to hide travel under later colors. |
| :material-export-variant: **9 Formats, `.zip` Bundle & 14 Palettes** | Export `.pes`, `.dst`, `.exp`, `.jef`, `.vp3`, `.pec`, `.xxx`, `.u01`, `.csv`, cropped test areas, or all-format `.zip` bundles. Match `14` built-in palettes or `.gpl` charts via `CIEDE2000`. |
| :material-printer: **1:1 Scale Report & PDF** | Print or export `300 DPI` PDF sheets with Job Overview, Color Sequence, tiled `1:1` templates, crop marks, and calibration rulers. |
| :material-undo-variant: **Undo / Redo & Auto-Recovery** | Every edit supports undo/redo. Projects save to self-contained `.pixemproj` files with automatic crash recovery. |
| :material-robot-outline: **Optional MCP Server** | Off by default and optional. Start with `--mcp` or click the status-bar MCP badge to toggle the localhost server. |

---

## Quick Start

1. **Install** Pixem from [Pre-compiled Binaries](install.md#installation) or run from source with Python 3.12+.
2. **Open a project or sprite** via `File -> Open Image or Project` (++ctrl+o++), drag-and-drop, or `examples/pacman.pixemproj`.
3. **Inspect and export**:
    - Press ++ctrl+shift+o++ to optimize all partition routes in the active layer.
    - Press ++ctrl+2++ or ++ctrl+3++ to preview stitches, and ++ctrl+shift+m++ to check density.
    - Press ++ctrl+e++ to export a machine file, and ++ctrl+p++ to print a `1:1` sheet.

---

## Typical Workflow

```mermaid
flowchart LR
    Import["`**1. Import & Prep**
    Crop · Downscale · Quantize
    Knock-Out · Pixel Editor`"] --> Tune["`**2. Tune & Sequence**
    Fabric Preset · Fill Mode
    Optimize (Ctrl+Shift+O) · Sequence`"]
    Tune --> Inspect["`**3. Inspect & Simulate**
    Density Map · Pre-Flight
    Stitch Simulator (128x)`"]
    Inspect --> Export["`**4. Export & Print**
    9 Formats · Test Area · .zip
    1:1 Scale PDF`"]
```

Read the [Guided Tutorial](tutorial.md) for a step-by-step walkthrough.

---

## Support

- **Discord:** Join `#pixem` under **Misc Projects** on [Discord](https://discord.gg/r5aMn6Cw5q).
- **GitHub Issues:** Report bugs or request features on [GitHub Issues](https://github.com/ricardoquesada/pixem/issues).
