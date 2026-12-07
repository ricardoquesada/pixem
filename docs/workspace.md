---
icon: material/view-dashboard-outline
description: Navigate Pixem's multi-tab workspace, rulers, grid and snapping, hoop presets, ImageLayer and TextLayer properties, Pixel Editor, and Partition Editor.
---

# Workspace, Layers & Editors

## Multi-Tab Workspace, Zoom & Pan

Each `.pixemproj` or imported image opens in its own tab inside the central workspace, complete with an independent `QUndoStack`, `StitchPlanCache`, and unsaved-changes (`*`) indicator on the tab title.

![Workspace in Pixel View](assets/screenshot_pixel_view.png)

/// caption
Pixem workspace showing the tabbed canvas, physical rulers, four right-side docks, and status bar telemetry.
///

- **Zooming:** Zoom from `10%` to `1200%` using `View -> Zoom In` / `Zoom Out`, ++plus++ / ++equal++ / ++minus++ on the canvas, pinch/scroll-wheel zoom, `Reset Zoom (1:1)` (++ctrl+0++), `Zoom to Fit` (++ctrl+9++), or the status-bar zoom menu (`25%`, `50%`, `100%`, `200%`, `400%`, `800%`, `1200%`).
- **Panning:** Hold ++space++ and drag with the left mouse button, or drag directly with the middle mouse button.

---

## Rulers, Grid & Snapping

- **Physical Rulers (`Ctrl+R`):** Toggle horizontal and vertical rulers via `View -> Show Rulers` (++ctrl+r++). Rulers show live cursor ticks in `mm` or `in`. Click the top-left corner unit button to toggle units.
- **Grid (`Ctrl+G`):** Toggle the millimeter grid overlay with `View -> Show Grid` (++ctrl+g++). Configure `Grid Size (mm)` (`1.0–100.0 mm`, default `10.0 mm`) in `Edit -> Preferences`.
- **Snapping (`View -> Snapping`):** Independently toggle `Snap to Grid`, `Snap to Hoop`, and `Snap to Layers` (`Snap to Other Layers` in `Preferences`). Pixem enables all three by default.

---

## Hoop & Document Properties (`Ctrl+Shift+D`)

Pixem separates **per-document** settings from **global application** defaults:

- `Edit -> Document Properties` (++ctrl+shift+d++) edits the **active project only** (hoop size, hoop visibility/color, canvas background color, and partition overlay colors). Changes push onto the project's undo stack.
- `Edit -> Preferences` sets **global defaults** for new projects, plus `Handle color`, `Enable Deleting Points`, `Grid & Snapping`, and `Open the latest file on startup`.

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

Projects stack ordered layers in the **Layers** dock (drag rows to reorder):

- **`ImageLayer` (`Ctrl+I`):** Imports raster images (`Layer -> Add Image Layer`) and parses non-transparent pixels asynchronously by RGB color into embroidery partitions.
- **`TextLayer` (`Ctrl+T`):** Generates crisp `8×8` bitmap text (`Layer -> Add Text Layer`) using built-in `PETSCII (Commodore 8-bit)` or `ATASCII (Atari 8-bit)` character sets and a chosen thread color. Double-click or right-click a `TextLayer` and choose `Edit Text...` to update its text, font, or color later.

### Layer Properties Dock

Selecting any layer enables the **Layer Properties** dock with these exact controls:

| Field Label | Behavior & Range |
| :--- | :--- |
| `Name:` | Layer name in the **Layers** dock (defaults to `ImageLayer N` or `TextLayer N`). |
| `Position X (mm):` | Top-left horizontal origin in world millimeters (`-1000.0` to `1000.0`). |
| `Position Y (mm):` | Top-left vertical origin in world millimeters (`-1000.0` to `1000.0`). |
| `Pixel Aspect Ratio:` | `Square` (`1.0×`), `VGA / NTSC` (`1.2×` height), `PAL-N` (`0.83×` height), or `Freeform`. |
| `Pixel Width (mm):` | Physical width of one pixel cell in millimeters. Minimum `1.0 mm`, default `2.5 mm`. |
| `Pixel Height (mm):` | Physical height of one pixel cell in millimeters. Minimum `1.0 mm`. Editable only when `Pixel Aspect Ratio:` is `Freeform`. |
| `Rotation:` | Clockwise rotation around the layer center (`0–360°` slider and spinbox). |
| `Visible:` | Shows or hides the layer on the canvas and includes/excludes it from stitch planning and export. |
| `Opacity:` | Canvas preview opacity (`0–100%`). |

### Direct Canvas Transforms, Alignment & Flipping

- **Scale Handles:** Drag any corner handle on the selected layer to resize pixels. Hold ++shift++ while dragging to lock the layer aspect ratio.
- **Rotation Handle:** Drag the top stem handle to rotate freely. Hold ++shift++ to snap rotation to `15°` increments.
- **Keyboard Nudge & Flip:** Press arrow keys to nudge by `0.5 mm` (++shift++ + arrow keys for `5.0 mm`), ++h++ to flip horizontally, and ++v++ to flip vertically.
- **Alignment & Fit:** Use `Layer -> Align Horizontal Left / Center / Right`, `Align Vertical Top / Center / Bottom`, or `Layer -> Fit to Hoop` (++ctrl+shift+h++) to fit and center the selected layer inside the hoop.

---

## Pixel Editor

Open `Layer -> Edit Layer Pixels` (or right-click a layer in the **Layers** dock) to edit the backing bitmap pixel-by-pixel before or after digitizing.

![Pixel Editor](assets/screenshot_pixel_editor.png)

/// caption
Pixel Editor with `Pencil` (`P`), `Eraser` (`E`), `Eyedropper` (`I`), grid toggle, and layer `Color Palette`.
///

- **Tools:** `Pencil` (++p++), `Eraser` (++e++), and `Eyedropper` (++i++). Right-clicking anywhere on the image also acts as a quick color picker (eyedropping a transparent pixel switches automatically to `Eraser`).
- **Color Palette:** Lists all non-transparent colors in the layer. Click `Add Color...` to add a new color via the system color picker.
- **Navigation & Local Undo:** Toggle `Show Grid`, zoom (`Zoom In` / `Zoom Out`), pan (`Space` + drag or Middle-mouse drag), and undo/redo strokes locally (++ctrl+z++ / ++ctrl+shift+z++).

!!! warning "Partition Regeneration on Accept"

    If you change pixels and click **OK**, Pixem asks you to confirm. Regenerating partitions from the edited bitmap discards custom stitch routes on that layer.

---

## Partitions & Partition Editor (`Ctrl+Alt+P`)

When Pixem parses a layer, each non-transparent RGB color becomes one or more `Partition` entries containing ordered pixel `Rect` cells and connecting `Path` segments.

- **Execution Order:** Partitions sew in the order shown in the **Partitions** dock. Drag rows manually to reorder, or choose `Partition -> Reorder Partitions` to sort partitions automatically from furthest to closest to the canvas background color using `CIEDE2000`.
- **Selecting a Partition:** Clicking a partition in the **Partitions** dock highlights it and dims sibling colors in stitch views. Click empty list space, or click the item again, to show all colors at full brightness.

![Partition Editor](assets/screenshot_partition_editor.png)

/// caption
Partition Editor (`Ctrl+Alt+P`) showing pixel order and connecting `Path` routes (`8 - Path(...)` selected in the right-hand shape list).
///

### Partition Editor Tools & Controls

| Tool / Action | Shortcut | Purpose |
| :--- | :--- | :--- |
| `Paint` | ++p++ | Click or drag left mouse button to append `Rect` pixels to the route. Right-click deletes points when you turn on `Enable Deleting Points`. |
| `Add Auto Path` | ++a++ | Click a start pixel and an end pixel of the partition color to insert a simplified shortest travel `Path`. |
| `Add Manual Path` | ++m++ | Click vertices with the active corner anchor (`Top-Left`, `Top-Right`, `Bottom-Left`, `Bottom-Right`). Right-click deletes the last vertex. Press ++enter++ or double-click to finish. |
| `Select` | ++s++ | Inspect and select individual `Rect` or `Path` shapes. |
| `Optimize Route` | ++o++ | Opens **Optimize Stitch Route** to minimize jumps. Optionally select `Create automatic paths underneath later-stitched colors` or `Create automatic paths over already-stitched colors (least-contrasting first)`. |
| **List Selection & Ordering** | ++shift+up++ / ++shift+down++ / ++shift+left++ / ++shift+right++ | Adjust ordered selection and move selected shapes to the front (`Reorder Shapes`). Right-click a row to select items `0` through that row, or drag rows to reorder. |
| **Delete / Cancel / Zoom** | ++del++ / ++backspace++, ++esc++, ++0++ / ++1++ | Delete selected `Path` items (or `Rect` items when you turn on `Enable Deleting Points`). Press ++esc++ to cancel or clear selection, and ++0++ or ++1++ to reset zoom. |
