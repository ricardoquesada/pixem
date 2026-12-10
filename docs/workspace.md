---
icon: material/view-dashboard-outline
description: Navigate Pixem's multi-tab workspace, rulers, grid and snapping, hoop presets, ImageLayer and TextLayer properties, Pixel Editor, and Partition Editor.
---

# Workspace, Layers & Editors

## Welcome Screen & Multi-Tab Workspace

When no project tab is open, Pixem displays a centered **Welcome Screen** with quick buttons for `New Project` (++ctrl+n++), `Open Image or Project...` (++ctrl+o++), a list of up to `8` recent files (disambiguating duplicate filenames by parent folder), and drag-and-drop support.

Each `.pixemproj` or imported image opens in its own tab inside the central workspace, complete with an independent `QUndoStack`, `StitchPlanCache`, and unsaved-changes (`*`) indicator on the tab title.

![Workspace in Pixel View](assets/screenshot_pixel_view.png)

/// caption
Pixem workspace showing the tabbed canvas, physical rulers, dock toolbars, four right-side docks, and status bar telemetry.
///

- **Zooming:** Zoom from `10%` to `1200%` using `View -> Zoom In` / `Zoom Out`, ++plus++ / ++equal++ / ++minus++ on the canvas, pinch/scroll-wheel zoom, `Reset Zoom (1:1)` (++ctrl+0++), `Zoom to Fit` (++ctrl+9++), or the status-bar zoom menu (`25%`, `50%`, `100%`, `200%`, `400%`, `800%`, `1200%`).
- **Panning:** Hold ++space++ and drag with the left mouse button, drag directly with the middle mouse button, or pan freely at any zoom level with a two-finger touchpad scroll gesture.

---

## Rulers, Grid & Snapping

- **Physical Rulers (`Ctrl+R`):** Toggle horizontal and vertical rulers via `View -> Show Rulers` (++ctrl+r++). Rulers show live cursor ticks in `mm` or `in`. Click the top-left corner unit button to toggle units.
- **Grid (`Ctrl+G`):** Toggle the millimeter grid overlay with `View -> Show Grid` (++ctrl+g++). Configure `Grid Size (mm)` (`1.0–100.0 mm`, default `10.0 mm`) in `Edit -> Preferences`.
- **Snapping (`View -> Snapping`):** Independently toggle `Snap to Grid`, `Snap to Hoop`, and `Snap to Layers` (`Snap to Other Layers` in `Preferences`). Pixem enables all three by default.

---

## Hoop & Document Properties (`Ctrl+Shift+D`)

Pixem separates **per-document** settings from **global application** defaults:

- `Edit -> Document Properties` (++ctrl+shift+d++) edits the **active project only** (hoop size, hoop visibility/color, canvas background color, partition overlay colors, and default `Embroidery Thread Palette`). Changes push onto the project's undo stack.
- `Edit -> Preferences` sets **global defaults** for new projects (including selecting from `11` built-in manufacturer thread palettes or importing/removing custom `.gpl` palettes), plus `Handle color`, `Enable Deleting Points`, `Grid & Snapping`, and `Open the latest file on startup`.

### Hoop Size Presets

| UI Preset Label | Internal Hoop Size (in) | Internal Hoop Size (mm) | Notes |
| :--- | :--- | :--- | :--- |
| `1x2.5 in (25x64 mm)` | `1.0 × 2.5 in` | `25.4 × 63.5 mm` | Compact monogram / sleeve hoop |
| `2.5x1 in (64x25 mm)` | `2.5 × 1.0 in` | `63.5 × 25.4 mm` | Rotated compact hoop |
| `4x4 in (100x100 mm)` | `4.0 × 4.0 in` | `101.6 × 101.6 mm` | Default hoop for new projects |
| `5x7 in (130x180 mm)` | `5.0 × 7.0 in` | `127.0 × 177.8 mm` | Standard medium portrait hoop |
| `7x5 in (180x130 mm)` | `7.0 × 5.0 in` | `177.8 × 127.0 mm` | Standard medium landscape hoop |
| `6x10 in (160x260 mm)` | `6.0 × 10.0 in` | `152.4 × 254.0 mm` | Large portrait hoop |
| `10x6 in (260x160 mm)` | `10.0 × 6.0 in` | `254.0 × 152.4 mm` | Large landscape hoop |
| `Custom:` | `0.1–100.0 in` | `1.0–2540.0 mm` | Enter exact width and height in `inches` or `mm` |

!!! note "Preset Labels vs. Exact Inch Conversion"

    Manufacturer labels such as `6x10 in (160x260 mm)` follow standard retail names. Internally, Pixem stores inch sizes and converts with `1 in = 25.4 mm` (`6 × 25.4 = 152.4 mm` by `10 × 25.4 = 254.0 mm`).

---

## Layers (`ImageLayer` & `TextLayer`)

Projects stack ordered layers in the **Layers** dock (drag rows to reorder, toggle the layer visibility checkbox to show or hide a layer, or use the dock action toolbar for `Add Image Layer`, `Add Text Layer`, `Duplicate Layer`, and `Delete Layer`):

- **`ImageLayer` (`Ctrl+I`):** Imports raster images (`Layer -> Add Image Layer`) through **Import Image Options**, which offers a live checkerboard preview and a `Crop to content` toggle to trim transparent margins or matching solid outer borders. Non-transparent pixels are parsed asynchronously by RGB color into embroidery partitions. Use `Layer -> Crop to Content` anytime to crop an existing `ImageLayer` while shifting its position and preserving custom routes.
- **`TextLayer` (`Ctrl+T`):** Generates crisp `8×8` bitmap text (`Layer -> Add Text Layer`) using built-in `PETSCII (Commodore 8-bit)` or `ATASCII (Atari 8-bit)` character sets and a chosen thread color. Double-click or right-click a `TextLayer` and choose `Edit Text...` to update its text, font, or color later.

### Layer Properties Dock

Selecting any layer enables the **Layer Properties** dock with these exact controls:

| Field Label | Behavior & Range |
| :--- | :--- |
| `Name:` | Layer name in the **Layers** dock (defaults to the imported filename stem for images, or a text snippet for `TextLayer`). |
| `Position X (mm):` | Top-left horizontal origin in world millimeters (`-5000.0` to `5000.0`). |
| `Position Y (mm):` | Top-left vertical origin in world millimeters (`-5000.0` to `5000.0`). |
| `Pixel Aspect Ratio:` | `Square` (`1.0×`), `VGA / NTSC` (`1.2×` height), `PAL-N` (`0.83×` height), or `Freeform`. |
| `Pixel Width (mm):` | Physical width of one pixel cell in millimeters (`0.1–100.0 mm`, default `2.5 mm`). |
| `Pixel Height (mm):` | Physical height of one pixel cell in millimeters (`0.1–100.0 mm`). Editable only when `Pixel Aspect Ratio:` is `Freeform`. |
| `Size (mm):` | Total physical layer width × height in millimeters (`1.0–9999.9 mm`), coupled automatically with `Pixel Width` / `Pixel Height` and `Pixel Aspect Ratio:`. |
| `Rotation:` | Clockwise rotation around the layer center (`0–360°` slider and spinbox). |
| `Visible:` | Shows or hides the layer on the canvas and includes/excludes it from stitch planning and export. |
| `Opacity:` | Canvas preview opacity (`0–100%` spinbox and slider). |

### Direct Canvas Transforms, Alignment & Flipping

- **Scale Handles:** Drag any corner handle on the selected layer to resize pixels. Aspect ratio is **locked by default** for non-`Freeform` `PAR` modes (`Square`, `VGA / NTSC`, `PAL-N`). Hold ++shift++ while dragging to toggle aspect-ratio lock (unlocking a locked layer switches `Pixel Aspect Ratio:` to `Freeform` if proportions change).
- **Rotation Handle:** Drag the top stem handle to rotate freely. Hold ++shift++ to snap rotation to `15°` increments.
- **Live Numeric HUD & Cancel:** Moving, scaling, or rotating on the canvas displays a live numeric HUD near the pointer (`X/Y mm`, `W × H mm` + `mm/px`, or degrees). Press ++esc++ during a drag to cancel and restore the layer.
- **Keyboard Nudge, Flip & Delete:** Press arrow keys to nudge by `0.5 mm` (++shift++ + arrow keys for `5.0 mm`), ++h++ to flip horizontally, ++v++ to flip vertically, and ++del++ / ++backspace++ to delete the selected layer or partition.
- **Alignment & Fit:** Use `Layer -> Align Horizontal Left / Center / Right`, `Align Vertical Top / Center / Bottom`, or `Layer -> Fit to Hoop` (++ctrl+shift+h++) to fit and center the selected layer inside the hoop.

---

## Pixel Editor

Open `Layer -> Edit Layer Pixels` (or right-click a layer in the **Layers** dock) to edit the backing bitmap pixel-by-pixel with centered viewport framing, free-camera panning, and a live coordinate/zoom status bar.

![Pixel Editor](assets/screenshot_pixel_editor.png)

/// caption
Pixel Editor with `Pencil` (`P`), `Eraser` (`E`), `Eyedropper` (`I`), `Flood Fill` (`G`), `Replace Color` (`R`), zoom/grid controls, and layer `Color Palette`.
///

- **Tools:** `Pencil` (++p++), `Eraser` (++e++), `Eyedropper` (++i++), `Flood Fill` (++g++) for contiguous 4-connected fills, and `Replace Color` (++r++) for global layer-wide color swaps. Right-clicking anywhere on the image also acts as a quick color picker (eyedropping a transparent pixel switches automatically to `Eraser`).
- **Color Palette:** Lists all non-transparent colors in the layer. Click `Add Color...` to add a new color via the system color picker.
- **Navigation & Local Undo:** Toggle `Show Grid`, zoom (`Zoom In` / `Zoom Out`, `Reset Zoom` via ++0++ or ++ctrl+0++, `Zoom to Fit` via ++ctrl+9++), pan (`Space` + drag, Middle-mouse drag, or two-finger touchpad scroll), and undo/redo strokes locally (++ctrl+z++ / ++ctrl+shift+z++).

!!! warning "Smart Partition Regeneration Prompt"

    If you change pixels and click **OK**, Pixem prompts to confirm only when the layer has custom stitch routing; layers with default routing regenerate partitions silently. Canceling with unsaved strokes prompts to discard changes.

---

## Partitions & Partition Editor (`Ctrl+Alt+P`)

When Pixem parses a layer, each non-transparent RGB color becomes one or more `Partition` entries in the **Partitions** dock, showing pixel and connecting path counts (`#ff0000_0 · 126 px`) alongside a dock toolbar (`Edit Partition`, `Change Color...`, `Optimize All Partitions`, `Reorder Partitions`, and `Delete Partition`).

- **Execution Order:** Partitions sew in the order shown in the **Partitions** dock. Drag rows manually to reorder, or choose `Partition -> Reorder Partitions` to sort partitions automatically from furthest to closest to the canvas background color using `CIEDE2000`.
- **Change Color (`Partition -> Change Color...`):** Recolor a selected partition while preserving all custom pixel order and travel `Path` segments.
- **Optimize All Partitions (`Ctrl+Shift+O`):** Run `Partition -> Optimize All Partitions` to optimize every partition in the active layer in one undoable step, hiding travel paths under later-stitched partitions where possible.
- **Selecting a Partition:** Clicking a partition in the **Partitions** dock highlights it and dims sibling colors in stitch views. Click empty list space, or click the item again, to show all colors at full brightness.

![Partition Editor](assets/screenshot_partition_editor.png)

/// caption
Partition Editor (`Ctrl+Alt+P`) inspecting a partition's ordered pixel `Rect` sequence with live zoom and optimization telemetry in the status bar.
///

### Partition Editor Tools & Controls

| Tool / Action | Shortcut | Purpose |
| :--- | :--- | :--- |
| `Paint` | ++p++ | Click or drag left mouse button to append `Rect` pixels to the route. Right-click deletes points when you turn on `Enable Deleting Points`. |
| `Add Auto Path` | ++a++ | Click a start pixel and an end pixel of the partition color to insert a simplified shortest travel `Path`. |
| `Add Manual Path` | ++m++ | Click vertices with the active corner anchor (`Top-Left`, `Top-Right`, `Bottom-Left`, `Bottom-Right`). Right-click deletes the last vertex. Press ++enter++ or double-click to finish. |
| `Select` | ++s++ | Inspect and select individual `Rect` or `Path` shapes. |
| `Optimize Route` | ++o++ | Opens **Optimize Stitch Route** to minimize jumps and reports before/after shape, bridge, and jump counts in the status bar. Optionally select `Create automatic paths underneath later-stitched colors` or `Create automatic paths over already-stitched colors (least-contrasting first)`. |
| **List Selection & Ordering** | ++shift+up++ / ++shift+down++ / ++shift+left++ / ++shift+right++ | Adjust ordered selection and move selected shapes to the front (`Reorder Shapes`). Right-click a row to select items `0` through that row, or drag rows to reorder. |
| **Delete / Cancel / Zoom** | ++del++ / ++backspace++, ++esc++, ++0++ / ++ctrl+0++, ++ctrl+9++ | Delete selected `Path` items (or `Rect` items when you turn on `Enable Deleting Points`). Press ++esc++ to cancel or clear selection, ++0++ / ++ctrl+0++ to reset zoom, and ++ctrl+9++ for `Zoom to Fit`. |
