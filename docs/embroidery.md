---
icon: material/draw
description: Use Pixem's canvas view modes, density map, pre-flight checks, fabric presets, five fill algorithms, basting box, overlap removal, and Stitch Simulator.
---

# Embroidery Fills, Views & Simulator

## Canvas View Modes

Switch views from the **View** menu or main toolbar:

| View Mode | Shortcut | What It Shows |
| :--- | :--- | :--- |
| **Pixel View** | ++ctrl+1++ | Pixel artwork, hoop outline, and scale/rotation handles. |
| **Realistic Stitch View** | ++ctrl+2++ | Shaded thread passes (`0.38 mm` width) showing stitch direction, overlap, and sheen. |
| **Technical Stitch View** | ++ctrl+3++ | Vector stitch lines, needle dots, green start markers, and red end squares. |

=== "Realistic Stitch View"

    ![Realistic Stitch View](assets/screenshot_realistic_view.png)

    /// caption
    Realistic Stitch View (`Ctrl+2`) previewing shaded `Auto Fill` stitches inside a `7x5 in` hoop.
    ///

=== "Technical Stitch View"

    ![Technical Stitch View](assets/screenshot_technical_view.png)

    /// caption
    Technical Stitch View (`Ctrl+3`) showing needle dots, start and end markers, and dashed jump lines.
    ///

### Stitch Overlays, Density Map & Quick-Peek

- **Show Jump Stitches (`Ctrl+J`):** On by default. Draws dashed lines between non-contiguous stitch runs.
- **Show Faint Pixel Underlay (`Ctrl+U`):** Off by default. Shows pixel art at `15%` opacity behind stitches to check registration and pull compensation.
- **Show Density Map (`Ctrl+Shift+M`):** Overlays a color-coded stitch-density heatmap (`mm` of thread per `mm²`) so you can spot thread pile-ups before sewing.
- **Quick-Peek Pixel View (`` ` ``):** Hold ++grave++ in either stitch view to view the pixel art. Release to return to stitches.
- **Hover Telemetry:** Hover over any stitch to highlight the segment and read exact coordinates and color block details in the status bar.

---

## Pre-Flight Checks

Pixem runs live **Pre-Flight Checks** on the active stitch plan and reports status in the status bar (`✓ Ready` or `N issues`). Click the status-bar badge to open the **Pre-Flight Checks** popover:

- **Checked Conditions:** Design outside hoop, tight hoop margin (`< 3.0 mm`), `.pes`/`.pec` color-stop limits, very short stitches (`< 0.3 mm`), long stitches (`> 12.1 mm`), short trim segments, and high thread density pile-ups.
- **Spotlight & One-Click Fix:** Click **Show on Canvas** to step through exact problem spots (press ++esc++ to close the spotlight). Many issues also offer a one-click undoable **Fix** button (such as `Fit to Hoop`, `Center in Hoop`, capping max stitch length, or enabling the Density Map).

---

## Fabric Presets

Select a **Fabric Preset:** at the top of the **Layer Embroidery Properties** dock to apply proven `Row Spacing`, `Pull Compensation`, and `Fill Underlay` values in one click. Click **All** next to the dropdown to apply that preset to every unlocked layer and set it as the document default.

| Fabric Preset | Row Spacing | Pull Comp. | Underlay | Best For |
| :--- | :--- | :--- | :--- | :--- |
| **Standard** | `0.35 mm` | `0.15 mm` | On | Twill, denim, and patches |
| **Light Woven** | `0.38 mm` | `0.12 mm` | On | Shirts and quilting cotton |
| **Thin Cotton Cap** | `0.40 mm` | `0.20 mm` | On | Unstructured soft caps |
| **Structured Cap** | `0.38 mm` | `0.15 mm` | On | Buckram-stiffened cap fronts |
| **Knit** | `0.36 mm` | `0.30 mm` | On | T-shirts, jersey, hoodies, beanies |
| **Performance Knit** | `0.42 mm` | `0.25 mm` | On | Thin synthetic polos and athletic wear |
| **Towel & High Pile** | `0.32 mm` | `0.35 mm` | On | Terry cloth and sherpa |
| **Leather & Vinyl** | `0.45 mm` | `0.05 mm` | Off | Leather and vinyl (prevents perforation) |

Editing any parameter manually switches the dropdown back to `Custom`.

---

## Five Fill Methods

Choose `Fill Method:` in the **Layer Embroidery Properties** dock:

| Fill Method | Internal Key | Geometry & Texture | Active Controls |
| :--- | :--- | :--- | :--- |
| **Contour Fill** *(default)* | `contour_fill` | Concentric inset rectangular rings spiraling outward. | `Pull Compensation`, `Max Stitch Length`, `Min Jump Stitch Length`, `Row Spacing` |
| **Auto Fill** | `auto_fill` | Alternating Tatami-staggered scanlines with optional perpendicular underlay. | `Pull Compensation`, `Max Stitch Length`, `Min Jump Stitch Length`, `Row Spacing`, `Odd/Even-Pixel Angle`, `Fill Underlay` |
| **Legacy Fill** | `legacy_fill` | Parallel pixel scanlines without Tatami stagger, with checkerboard angles and optional underlay. | `Pull Compensation`, `Max Stitch Length`, `Min Jump Stitch Length`, `Row Spacing`, `Odd/Even-Pixel Angle`, `Fill Underlay` |
| **Circular Fill** | `circular_fill` | Clipped Archimedean spiral radiating from each pixel center. | `Pull Compensation`, `Max Stitch Length`, `Min Jump Stitch Length`, `Row Spacing` |
| **Cross Stitch (X)** | `cross_stitch` | Diagonal `X` stitches along `BL ↔ TR` and `TL ↔ BR` pixel diagonals. | `Max Stitch Length`, `Min Jump Stitch Length`, `Cross-Stitch Passes` |

---

## Layer Embroidery Properties Reference

| UI Label | Default | Range | Meaning |
| :--- | :--- | :--- | :--- |
| `Fabric Preset:` | `Custom` | `Custom` + 8 presets | Applies preset density, pull compensation, and underlay. |
| `Pull Compensation (mm):` | `0.0` | `0.0 – 5.0` | Expands pixel edges outward to counter fabric pull-in. |
| `Max Stitch Length (mm):` | `1000.0` | `0.2 – 2000.0` | Subdivides segments longer than this length. |
| `Min Jump Stitch Length (mm):` | `0.0` (`Auto (3.0 mm)`) | `0.0 – 2000.0` | Threshold between trimless jumps and lock-and-trim jumps. |
| `Fill Method:` | `Contour Fill` | 5 fill modes | Pixel digitization algorithm. |
| `Row Spacing (mm):` | `0.35` | `0.15 – 2.0` | Distance between adjacent scanlines, rings, or spiral turns. |
| `Cross-Stitch Passes:` | `1` | `1 – 2` | Thread passes per diagonal in `Cross Stitch (X)` mode. |
| `Odd-Pixel Angle (degrees):` | `0` | `0 – 360` | Scanline angle where `(x + y)` is odd (`Auto` / `Legacy`). |
| `Even-Pixel Angle (degrees):` | `90` | `0 – 360` | Scanline angle where `(x + y)` is even (`Auto` / `Legacy`). |
| `Fill Underlay:` | Checked (`True`) | Checked / Unchecked | Sews a sparser perpendicular inset underlay (`3 × Row Spacing`). |

### Basting Box & Remove Hidden Overlaps

- **Basting Box (`Layer -> Basting Box`):** Adds a removable loose running-stitch rectangle (`5 mm` outside the design bounds) as the first sewing stop to tack floating fabric to stabilizer.
- **Remove Hidden Overlaps (`Layer -> Remove Hidden Overlaps`):** Trims underlying stitches that upper layers completely cover, reducing stiffness and thread breaks without changing the visible design.

### 3-Band Seam Router

Between consecutive runs of the same thread color, Pixem applies three gap rules:

1. **Direct Stitch (`≤ 0.35 mm`):** Connects shapes directly with no jump or trim.
2. **Trimless Jump (`> 0.35 mm` and `≤ Min Jump Stitch Length`):** Emits a jump without cutting thread.
3. **Lock-and-Trim (`> Min Jump Stitch Length`):** Adds tie-off locks, emits a `TRIM`, moves, and adds tie-in locks.

---

## Interactive Stitch Simulator & Find Stitch

Open **Stitch Simulator** via `View -> Show Stitch Simulator` (++ctrl+shift+p++) or press ++k++ to start playback. From `Pixel View`, Pixem switches to `Realistic Stitch View` automatically.

![Stitch Simulator](assets/screenshot_stitch_simulator.png)

/// caption
Stitch Simulator with proportional color-stop bands, active thread swatch, needle crosshair, and stitch counter.
///

- **Color-Segmented Scrubber:** Shows proportional bands for each color stop. Played bands stay bright while remaining bands stay dimmed.
- **Speed Presets:** Choose `0.25x (100 spm)`, `1x (400 spm)`, `4x (1,600 spm)`, `16x (6,400 spm)`, `32x (12,800 spm)`, `64x (25,600 spm)`, or `128x (51,200 spm)`.
- **Follow Needle:** Keeps the active needle crosshair centered while zoomed in.
- **Find Stitch (`Ctrl+Shift+F`):** Opens `View -> Find Stitch...` to jump directly to any stitch number and show its color stop and coordinates.
- **Shuttle Keys:** ++k++ (Play/Pause), ++j++ / ++l++ (Slower/Faster), ++comma++ / ++period++ (`-1` / `+1` stitch), ++less++ / ++greater++ (`-10` / `+10` stitches), and ++bracket-left++ / ++bracket-right++ (Previous/Next color stop).
