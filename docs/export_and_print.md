---
icon: material/export-variant
description: Export embroidery files across nine formats, cropped test areas, and .zip bundles, match 14 built-in thread palettes or custom .gpl charts, and print 1:1 templates.
---

# Export & 1:1 Scale Printing

## Machine Embroidery Formats (`Ctrl+E` / `Ctrl+Shift+E`)

Use `File -> Export Embroidery...` (++ctrl+e++) to export to the last path, or `File -> Export Embroidery As...` (++ctrl+shift+e++) to pick a new path and format.

| Extension | Format Name | Notes |
| :--- | :--- | :--- |
| `.pes` | Brother PES | Encoded as `PES v6` to keep custom RGB colors and catalog metadata. Subject to `PEC`/`PES` color-stop limits. |
| `.dst` | Tajima DST | Industrial stitch format storing moves, jumps, trims, and color stops without RGB colors. |
| `.exp` | Melco EXP | Melco / Bernina industrial stitch format. |
| `.jef` | Janome JEF | Janome home and commercial format. |
| `.vp3` | Husqvarna Viking VP3 | Husqvarna Viking / Pfaff format. |
| `.pec` | Brother PEC | Compact Brother format with fixed 64-color table and `12.7 mm` jump limits. |
| `.xxx` | Singer XXX | Singer home embroidery format. |
| `.u01` | Barudan U01 | Barudan industrial format. |
| `.csv` | Embroidery CSV | Raw stitch coordinate and command table for spreadsheets and scripts. |

---

## Embroidery Export Options Dialog

Before writing a machine file, Pixem flushes background digitization and opens **Embroidery Export Options**:

![Embroidery Export Options Dialog](assets/screenshot_export_dialog.png)

/// caption
Embroidery Export Options showing stitch summary, origin alignment, thread palette, and color snapping.
///

- **Stitch Summary:** Shows `Total Stitches:`, `Color Stops:`, `Trims / Jumps:`, `Dimensions:`, and `Estimated Time:`.
- **Origin Alignment:**
    - `Design Center (Recommended)` places machine `(0, 0)` at the design bounding-box center.
    - `Hoop / Canvas Center` pins machine `(0, 0)` to the active hoop center to preserve off-center placement.
- **Thread Palette & Color Snapping:**
    - Choose from `14` built-in palettes (`Brother PEC`, `Brother Embroidery`, `Brother 12-Color Kit`, `Brother 22-Color Kit`, `Brother 40-Color Kit`, `Isacord Polyester`, `Floriani Polyester`, `Madeira Polyneon`, `Madeira Classic Rayon`, `Sulky Rayon`, `Robison-Anton Polyester`, `Robison-Anton Rayon`, `Janome`, and `DMC Cotton`) or click `Import .gpl...` to load custom palettes.
    - Leave `Snap thread colors to selected palette` unchecked to keep exact project RGB colors while tagging each stop with its nearest catalog thread.
    - Check `Snap thread colors to selected palette` to snap each block to the nearest catalog thread via `CIEDE2000` and merge adjacent matching stops.
    - Set the default palette per document in `Document Properties` (++ctrl+shift+d++) or globally in `Edit -> Preferences`.

### Warnings vs. Hard Format Limits

| Condition | Behavior | Resolution |
| :--- | :--- | :--- |
| **Design extends outside hoop** | Non-blocking warning banner. Pixem keeps all stitches. | Select a larger hoop (++ctrl+shift+d++), run `Fit to Hoop` (++ctrl+shift+h++), or center the design. |
| **`128–256` color stops** | Non-blocking warning that `.pes`/`.pec` header metadata may truncate above `127` stops. | Reduce color changes (`Group Colors` in **Sequence**) or export `.dst`. |
| **`≥ 257` color stops (`> 255` changes)** | Hard export error (`TooManyColorChangesError`) for `.pes` and `.pec`. | Merge or snap colors, run `Group Colors`, or export `.dst` / `.exp` / `.jef` / `.vp3`. |

---

## Test Area, All-Formats `.zip` & Image Export

- **`File -> Export Test Area...`:** Draw a box over any region to export a cropped sew-out with inward tie-off locks. Sew it on scrap fabric to check density or pull compensation.
- **`File -> Export All Formats (.zip)...`:** Exports a `.zip` archive with all `9` machine formats, `README.txt`, a Realistic preview PNG, and the `300 DPI` PDF report. Pixem skips formats that hit a hard limit and lists them in `README.txt`.
- **`File -> Export to PNG As...`:** Saves the current canvas view as a PNG image.
- **`File -> Export Legacy Ink/Stitch SVG (Temporary)...`:** Exports partition geometry (`Rect` and `Path`) to an Ink/Stitch-compatible `.svg`.

---

## Embroidery Report & 1:1 Scale Printing (`Ctrl+P`)

Open `File -> Print / Report...` (++ctrl+p++) to print or export an operator sheet and `1:1` physical placement template.

![Embroidery Report Dialog](assets/screenshot_report_dialog.png)

/// caption
Embroidery Report & `1:1` Scale Print dialog with live page preview and estimation controls.
///

### Report Controls & Defaults

| Group | Control Label | Options / Range & Default |
| :--- | :--- | :--- |
| **Page Setup** | `Paper Size:` | `Letter (8.5 × 11 in)` (default) or `A4 (210 × 297 mm)` |
| | `Orientation:` | `Portrait` (default) or `Landscape` |
| **Report Sections** | `Job Overview` | On by default — dimensions, stitch/trim/jump counts, time, and thread usage. |
| | `Color Sequence` | On by default — ordered color stops with catalog codes and block thumbnails. |
| | `1:1 Placement Template` | On by default — true-scale stitching diagram with origin crosshairs and crop marks. |
| | `Include Hoop Outline` | On by default — draws the active hoop frame on `1:1` pages. |
| | `Auto-Rotate to Fit` | On by default — rotates the `1:1` template `90°` clockwise if it saves pages. |
| | `Tile Overlap:` | `0.0 – 30.0 mm` (default `10.0 mm`) — overlap between tiled pages. |
| **Rendering & Palette** | `Render Style:` | `Realistic Thread` (default) or `Technical Vectors` |
| | `Show Jump Stitches` | Off by default |
| | `Show Design Silhouette in Swatch Previews` | On by default — draws a faint silhouette behind each stop thumbnail. |
| | `Thread Palette:` | Any of the `14` built-in palettes or imported `.gpl` palettes. |
| | `Snap Colors to Selected Palette` | Follows the project snap setting (`False` by default). |
| | `Origin Alignment:` | `Design Center` or `Hoop Center`. |
| **Estimation Settings** | `Machine Speed:` | `100 – 2000 SPM` (default `700 SPM`) |
| | `Trim Time:` | `0.0 – 120.0 s` (default `10.0 s`) |
| | `Color Change:` | `0.0 – 300.0 s` (default `10.0 s`) |
| | `Setup Overhead:` | `0.0 – 3600.0 s` (default `0.0 s`) |
| | `Upper / Bobbin Thread Multiplier:` | Upper `1.00×–10.00×` (`2.00×`), Bobbin `0.50×–10.00×` (`1.00×`) |

### Calibration & Output Actions

- **Save as Defaults:** Stores the current report settings as global preferences.
- **Export PDF...:** Writes a `300 DPI` vector PDF (`<project>_report.pdf`).
- **Print...:** Opens the system print dialog.

!!! tip "Check `1:1` Scale Before Hooping"

    Print at **100% / Actual Size** (disable "Fit to Page"). Measure the `0–50 mm` and `0–2 in` calibration rulers in the footer with a physical ruler before hooping fabric.
