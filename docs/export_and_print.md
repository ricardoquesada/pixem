---
icon: material/export-variant
description: Export machine-embroidery files across nine formats, match or snap colors to 11 built-in manufacturer thread palettes or custom .gpl palettes with CIEDE2000, inspect warnings and PES limits, and print 1:1 scale placement sheets.
---

# Export & 1:1 Scale Printing

## Machine Embroidery Formats (`Ctrl+E` / `Ctrl+Shift+E`)

Use `File -> Export Embroidery...` (++ctrl+e++) to export immediately using the last destination (or prompt if unset), or `File -> Export Embroidery As...` (++ctrl+shift+e++) to pick a new path and format.

| Extension | Format Name | Notes |
| :--- | :--- | :--- |
| `.pes` | Brother PES | Encoded as `PES v6` so custom RGB thread colors and chart metadata survive round-trips. Subject to Brother `PEC`/`PES` color-stop limits. |
| `.dst` | Tajima DST | Industrial stitch format storing coordinate moves, jumps, trims, and color-change stops without an RGB thread palette. |
| `.exp` | Melco EXP | Melco / Bernina industrial stitch format. |
| `.jef` | Janome JEF | Janome home/commercial embroidery format. |
| `.vp3` | Husqvarna Viking VP3 | Husqvarna Viking / Pfaff embroidery format. |
| `.pec` | Brother PEC | Brother stitch block format with fixed 64-color thread table. Subject to `PEC` color-stop limits and `12.7 mm` jump lock handling. |
| `.xxx` | Singer XXX | Singer embroidery machine format. |
| `.u01` | Barudan U01 | Barudan industrial embroidery format. |
| `.csv` | Embroidery CSV | Raw stitch coordinate/command table written verbatim for spreadsheets and external inspection. |

---

## Embroidery Export Options Dialog

Before writing any machine file, Pixem flushes pending background digitization and opens **Embroidery Export Options**:

![Embroidery Export Options Dialog](assets/screenshot_export_dialog.png)

/// caption
Embroidery Export Options dialog showing stitch telemetry, origin alignment, thread palette selection, and color snapping.
///

- **Stitch Summary:** Live readouts for `Total Stitches:`, `Color Stops:` (plus color change count), `Trims / Jumps:`, `Dimensions:` alongside the active hoop dimensions, and `Estimated Time:`.
- **Origin Alignment:**
    - `Design Center (Recommended)` shifts `(0, 0)` in machine coordinates to the center of the design's bounding box—ideal for most home machines.
    - `Hoop / Canvas Center` pins machine `(0, 0)` to the physical center of the active hoop so off-center placements keep their exact hoop offsets.
- **Thread Palette & Color Snapping (`Thread Palette:` / `Color Snapping:`):**
    - Choose from 11 built-in manufacturer palettes (`Brother PEC`, `Brother Embroidery`, `Isacord Polyester`, `Floriani Polyester`, `Madeira Polyneon`, `Madeira Classic Rayon`, `Sulky Rayon`, `Robison-Anton Polyester`, `Robison-Anton Rayon`, `Janome`, and `DMC Cotton`) or click `Import .gpl...` to load any GIMP / Inkscape / Ink/Stitch `.gpl` thread palette.
    - Leave `Snap thread colors to selected palette` unchecked to preserve exact partition RGB colors while tagging each color stop with its nearest manufacturer thread name and catalog number.
    - Check `Snap thread colors to selected palette` to quantize every block's color to the nearest catalog thread in the selected palette using `CIEDE2000` perceptual color distance and coalesce adjacent blocks that snap to the same thread.
    - You can also set the default project or application palette in `Preferences` / `Document Properties` (`Ctrl+Shift+D`).

### Warnings vs. Hard Format Limits

| Condition | Behavior | Resolution |
| :--- | :--- | :--- |
| **Design extends outside active hoop** | **Non-blocking warning** banner inside dialog. Pixem preserves all stitches without clipping. | Switch to a larger hoop in `Document Properties` (++ctrl+shift+d++), run `Fit to Hoop` (++ctrl+shift+h++), or center the design. |
| **`128–256` color stops** | **Non-blocking warning** noting `.pes`/`.pec` header thread metadata may truncate above `127` stops. | Reduce color changes or export to a non-PEC format such as `.dst` to keep all thread metadata intact. |
| **`≥ 257` color stops (`> 255` color changes)** | **Hard export failure** (`TooManyColorChangesError`) when exporting `.pes` or `.pec`. | Merge/reorder partitions, reduce colors, enable palette color snapping, or export to `.dst` / `.exp` / `.jef` / `.vp3`. |

---

## Image & Legacy SVG Export

- **`File -> Export to PNG As...`:** Renders the current canvas view to a PNG file.
- **`File -> Export Legacy Ink/Stitch SVG (Temporary)...`:** Exports partition geometry (`Rect` and `Path` shapes) to an Ink/Stitch-compatible `.svg` file.

---

## Embroidery Report & 1:1 Scale Printing (`Ctrl+P`)

Open `File -> Print / Report...` (++ctrl+p++ or the toolbar print icon) to generate an operator sheet and `1:1` physical placement template.

![Embroidery Report Dialog](assets/screenshot_report_dialog.png)

/// caption
Embroidery Report & `1:1` Scale Print dialog showing live page preview alongside report, rendering, and estimation controls.
///

### Report Controls & Defaults

| Group | Control Label | Options / Range & Default |
| :--- | :--- | :--- |
| **Page Setup** | `Paper Size:` | `Letter (8.5 × 11 in)` (default) or `A4 (210 × 297 mm)` |
| | `Orientation:` | `Portrait` (default) or `Landscape` |
| **Report Sections** | `Job Overview` | Checked by default — summary stats, dimensions, stitch/trim/jump counts, estimated time, and thread usage. |
| | `Color Sequence` | Checked by default — ordered color stops with thread names/catalog codes and isolated block thumbnails. |
| | `1:1 Placement Template` | Checked by default — true-scale stitching diagram with origin crosshairs, dimension callouts, and multi-page corner crop marks. |
| | `Include Hoop Outline` | Checked by default — draws the active hoop frame on `1:1` template pages. |
| | `Auto-Rotate to Fit` | Checked by default — rotates the `1:1` template `90°` clockwise whenever doing so reduces total tiled page count. |
| | `Tile Overlap:` | `0.0 – 30.0 mm` (default `10.0 mm`) — overlap margin between adjacent tiled pages. |
| **Rendering & Thread Palette** | `Render Style:` | `Realistic Thread` (default) or `Technical Vectors` |
| | `Show Jump Stitches` | Unchecked by default |
| | `Show Design Silhouette in Swatch Previews` | Checked by default — draws a faint ghost silhouette behind each isolated stop thumbnail in `Color Sequence`. |
| | `Thread Palette:` | Selects any of the 11 built-in manufacturer palettes or imported custom `.gpl` palettes (defaults to the project's `embroidery_thread_palette`). |
| | `Snap Colors to Selected Palette` | Follows the project's `embroidery_snap_to_pec` setting (`False` by default). |
| | `Origin Alignment:` | `Design Center` or `Hoop Center` (follows the project's `embroidery_origin_mode`). |
| **Estimation Settings** | `Machine Speed:` | `100 – 2000 SPM` (default `700 SPM`) |
| | `Trim Time:` | `0.0 – 120.0 s` (default `10.0 s`) |
| | `Color Change:` | `0.0 – 300.0 s` (default `10.0 s`) |
| | `Setup Overhead:` | `0.0 – 3600.0 s` (default `0.0 s`) |
| | `Upper Thread Multiplier:` | `1.00× – 10.00×` (default `2.00×`) |
| | `Bobbin Thread Multiplier:` | `0.50× – 10.00×` (default `1.00×`) |

### Scale Calibration & Output Actions

- **Save as Defaults:** Saves the current report configuration into global preferences for future projects.
- **Export PDF...:** Writes an atomic vector `300 DPI` PDF report (suggested name `<project>_report.pdf`).
- **Print...:** Opens the system print dialog for direct physical printing.

!!! tip "Check `1:1` Scale Before Hooping Fabric"

    Always print your PDF or report at **100% / Actual Size** (disable "Fit to Page" or "Shrink to Printable Area" in your printer dialog). Then measure the stacked `0–50 mm` and `0–2 in` calibration rulers in the report footer with a physical ruler before aligning fabric in your hoop.
