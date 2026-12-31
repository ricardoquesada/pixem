---
icon: material/view-dashboard-outline
description: Navigate Pixem's workspace, rulers, grid, snapping, hoop presets, image import prep, layers, Sequence dock, and editors.
---

# Workspace, Layers & Editors

## Welcome Screen, Tabs & Auto-Recovery

When no tab is open, Pixem shows the **Welcome Screen** with `New Project` (++ctrl+n++), `Open Image or Project...` (++ctrl+o++), up to `8` recent files, and drag-and-drop support.

Each project opens in its own tab with an independent undo stack, stitch cache, and unsaved indicator (`*`). Pixem also saves crash-recovery snapshots automatically and prompts to restore unsaved work after an unexpected exit.

![Workspace in Pixel View](assets/screenshot_pixel_view.png)

/// caption
Pixem workspace with the tabbed canvas, rulers, dock toolbars, right-side docks, and status bar.
///

- **Zoom:** Zoom from `10%` to `1200%` via `View -> Zoom In` / `Zoom Out`, ++plus++ / ++equal++ / ++minus++, scroll-wheel or pinch zoom, `Reset Zoom (1:1)` (++ctrl+0++), `Zoom to Fit` (++ctrl+9++), or the status-bar zoom menu.
- **Pan:** Hold ++space++ and left-drag, middle-drag, or scroll with two fingers on a touchpad.
- **Contextual Task Bar:** A compact floating bar on the canvas offers quick access to fill mode, `Pixels`, `Optimize`, `Fit Hoop`, `Flip H`, `Flip V`, `Dup`, and `Lock`. Drag its grip to move it, or toggle it in `View -> Show Contextual Task Bar`.
- **Reset Layout:** Use `View -> Reset Layout` to restore the default dock positions.
- **Status-Bar Badges:** The status bar shows stitch counts, hover telemetry, and the **Pre-Flight Checks** badge. Click the **MCP** badge to start, stop, or copy the endpoint.

---

## Rulers, Grid & Snapping

- **Rulers (`Ctrl+R`):** Toggle via `View -> Show Rulers`. Click the top-left corner unit button to switch between `mm` and `in`.
- **Grid (`Ctrl+G`):** Toggle via `View -> Show Grid`. Set `Grid Size (mm)` (`1.0–100.0 mm`, default `10.0 mm`) in `Edit -> Preferences`.
- **Snapping (`View -> Snapping`):** Toggle `Snap to Grid`, `Snap to Hoop`, and `Snap to Layers`. Pixem enables all three by default.

---

## Hoop & Document Properties (`Ctrl+Shift+D`)

- `Edit -> Document Properties` (++ctrl+shift+d++) updates the **active project only** (hoop size, hoop visibility and color, canvas background, partition colors, and `Embroidery Thread Palette`). All edits support undo/redo.
- `Edit -> Preferences` sets **global defaults** for new projects, including `14` built-in palettes, custom `.gpl` palettes, `Handle color`, `Enable Deleting Points`, `Grid & Snapping`, and `Open the latest file on startup`.

### Hoop Size Presets

| UI Preset Label | Internal Size (in) | Internal Size (mm) | Notes |
| :--- | :--- | :--- | :--- |
| `1x2.5 in (25x64 mm)` | `1.0 × 2.5 in` | `25.4 × 63.5 mm` | Compact monogram or sleeve hoop |
| `2.5x1 in (64x25 mm)` | `2.5 × 1.0 in` | `63.5 × 25.4 mm` | Rotated compact hoop |
| `4x4 in (100x100 mm)` | `4.0 × 4.0 in` | `101.6 × 101.6 mm` | Default hoop for new projects |
| `5x7 in (130x180 mm)` | `5.0 × 7.0 in` | `127.0 × 177.8 mm` | Medium portrait hoop |
| `7x5 in (180x130 mm)` | `7.0 × 5.0 in` | `177.8 × 127.0 mm` | Medium landscape hoop |
| `6x10 in (160x260 mm)` | `6.0 × 10.0 in` | `152.4 × 254.0 mm` | Large portrait hoop |
| `10x6 in (260x160 mm)` | `10.0 × 6.0 in` | `254.0 × 152.4 mm` | Large landscape hoop |
| `Custom:` | `0.1–100.0 in` | `1.0–2540.0 mm` | Custom width and height in `in` or `mm` |

!!! note "Preset Labels vs. Exact Conversion"

    Retail labels such as `6x10 in (160x260 mm)` match machine names. Pixem stores inch sizes and converts with `1 in = 25.4 mm`.

---

## Layers & Image Import Prep

Manage stacked layers in the **Layers** dock. Drag rows to reorder, toggle visibility checkboxes, or use the dock toolbar (`Add Image Layer`, `Add Text Layer`, `Duplicate Layer`, `Delete Layer`).

- **`ImageLayer` (`Ctrl+I`):** Opens **Import Image Options** with live pixel and color counts, large-image warnings, and prep tools:
    - **`Crop to content`:** Trims transparent margins or solid outer borders. Run `Layer -> Crop to Content` later without losing custom routes.
    - **`Pixel Downscale:`** Reduces upscaled pixel art by an integer factor (`Use Detected Nx` appears when Pixem detects a clean grid).
    - **`Color Reduction:`** Limits colors (`2–64`) and optionally snaps colors to any built-in or `.gpl` thread palette.
    - **`Ignore Specks:`** Absorbs isolated islands (`1–25 px`) into surrounding colors to prevent micro-trims.
    - **`Fabric Knock-Out:`** Leaves a chosen background color unsewn so the real fabric shows through. Click `None` to choose a color, click `Pick` to sample from the preview, click `Clear` to disable, and tune `Tolerance:` (`0–120`).
- **`TextLayer` (`Ctrl+T`):** Generates `8×8` bitmap text using `PETSCII (Commodore 8-bit)` or `ATASCII (Atari 8-bit)` fonts. Double-click or right-click a `TextLayer` and choose `Edit Text...` to edit it later.

### Layer Properties & Locking

| Field Label | Behavior & Range |
| :--- | :--- |
| `Name:` | Layer name in the **Layers** dock. |
| `Position X / Y (mm):` | Top-left origin in millimeters (`-5000.0` to `5000.0`). |
| `Pixel Aspect Ratio:` | `Square` (`1.0×`), `VGA / NTSC` (`1.2×` height), `PAL-N` (`0.83×` height), or `Freeform`. |
| `Pixel Width / Height (mm):` | Physical cell size (`0.1–100.0 mm`, default `2.5 mm`). `Pixel Height` unlocks in `Freeform`. |
| `Size (mm):` | Total physical width and height (`1.0–9999.9 mm`), linked to pixel size and `PAR`. |
| `Rotation:` | Clockwise rotation around layer center (`0–360°`). |
| `Visible:` | Includes or excludes the layer on canvas, stitch plan, and export. |
| `Opacity:` | Canvas preview opacity (`0–100%`). |

- **Locking (`Ctrl+L`):** Use `Layer -> Lock / Unlock Selected Layer` (++ctrl+l++) to protect a layer from accidental moves, edits, or bulk operations. Use `Layer -> Unlock All Layers` to unlock every layer.

### Canvas Transforms, Alignment & Production Tools

- **Scale & Rotate Handles:** Drag corners to scale with aspect lock on by default. Hold ++shift++ to unlock aspect ratio. Drag the top handle to rotate (hold ++shift++ for `15°` steps). Press ++esc++ to cancel a drag.
- **Nudge, Flip & Align:** Press arrow keys to nudge `0.5 mm` (++shift++ + arrows for `5.0 mm`), ++h++ to flip horizontally, ++v++ to flip vertically, or use `Layer -> Align ...` and `Layer -> Fit to Hoop` (++ctrl+shift+h++).
- **Recolor / Palette Swap (`Ctrl+Shift+C`):** Open `Layer -> Recolor / Palette Swap...` to remap thread colors for one layer or all unlocked layers. Adjust `Hue Shift`, `Saturation`, and `Lightness`, lock white/black/grays, shuffle palettes, or snap to a thread chart while keeping custom routes.
- **Add Patch Border (`Layer -> Add Patch Border...`):** Generates a satin-like `Contour Fill` or `Auto Fill` patch border (with optional inner backing and appliqué machine stop) around the selected layer.
- **Generate Test Swatches (`Layer -> Generate Test Swatches...`):** Creates a new tab that sweeps `Row Spacing (mm)`, `Pull Compensation (mm)`, or all 5 `Fill Method` modes with optional stitched `PETSCII` labels.

---

## Pixel Editor

Open `Layer -> Edit Layer Pixels` (or right-click a layer) to edit pixels directly.

![Pixel Editor](assets/screenshot_pixel_editor.png)

/// caption
Pixel Editor with `Pencil` (`P`), `Eraser` (`E`), `Eyedropper` (`I`), `Flood Fill` (`G`), `Replace Color` (`R`), and `Color Palette`.
///

- **Tools:** `Pencil` (++p++), `Eraser` (++e++), `Eyedropper` (++i++), `Flood Fill` (++g++), and `Replace Color` (++r++). Right-click on the canvas to pick a color (transparent pixels switch to `Eraser`).
- **Palette & Undo:** Click `Add Color...` to add colors, toggle `Show Grid`, zoom (`0` / ++ctrl+0++ / ++ctrl+9++), pan, and use local undo/redo (++ctrl+z++ / ++ctrl+shift+z++).

!!! warning "Partition Regeneration Prompt"

    When you click **OK** after pixel edits, Pixem prompts only if the layer has custom stitch routing. Default routes regenerate silently.

---

## Partitions & Partition Editor (`Ctrl+Alt+P`)

Pixem parses each non-transparent RGB color in a layer into one or more `Partition` rows in the **Partitions** dock (`#ff0000_0 · 126 px`).

- **Layer-Local Order:** Drag rows in the **Partitions** dock to reorder within the layer, or run `Partition -> Reorder Partitions` to sort by `CIEDE2000` distance from the canvas background.
- **Change Color (`Partition -> Change Color...`):** Recolors one partition without losing its custom route.
- **Optimize All Partitions (`Ctrl+Shift+O`):** Optimizes every partition in the active layer in one undoable step, hiding travel paths under later colors when possible.
- **Highlight:** Click a partition to highlight it and dim other colors in stitch views. Click it again or click empty space to clear.

![Partition Editor](assets/screenshot_partition_editor.png)

/// caption
Partition Editor (`Ctrl+Alt+P`) inspecting ordered pixel `Rect` cells and route telemetry.
///

| Tool / Action | Shortcut | Purpose |
| :--- | :--- | :--- |
| `Paint` | ++p++ | Click or drag to append `Rect` pixels. Right-click deletes points when `Enable Deleting Points` is active. |
| `Add Auto Path` | ++a++ | Click start and end pixels of the partition color to insert a shortest travel `Path`. |
| `Add Manual Path` | ++m++ | Click vertices with the active corner anchor. Right-click deletes the last vertex. Press ++enter++ or double-click to finish. |
| `Select` | ++s++ | Inspect and select individual `Rect` or `Path` shapes. |
| `Optimize Route` | ++o++ | Minimizes jumps and optionally hides travel under later colors or over earlier colors. |
| **List Reordering** | ++shift+up++ / ++shift+down++ / ++shift+left++ / ++shift+right++ | Adjusts ordered selection and moves selected shapes to the route front. Right-click selects rows `0` through that row. |
| **Delete / Cancel / Zoom** | ++del++ / ++backspace++, ++esc++, ++0++ / ++ctrl+0++, ++ctrl+9++ | Deletes selected `Path` (or `Rect` if enabled), cancels or clears selection, and resets or fits zoom. |

---

## Sequence Dock (Machine Sewing Order)

The **Sequence** dock shows the unified cross-layer color stops in the exact order your embroidery machine sews them (including optional **Basting Box** stops).

- **Reorder (`Earlier` / `Later`):** Moves the selected color block earlier or later in the machine sewing order while keeping it selected.
- **`Group Colors`:** Merges matching colors across unlocked layers and aligns layer boundaries to minimize thread changes.
- **Machine Stops (`Stop`):** Inserts an explicit stop command after the selected block (useful for appliqué placement or 3D puff foam). Pixem shows a red `── MACHINE STOP (double-click to remove) ──` divider row in the list. Toggle `Stop` or double-click the red divider row to delete it.
