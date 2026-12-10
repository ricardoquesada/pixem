---
icon: material/draw
description: Understand Pixem's three canvas view modes, quick-peek shortcut, five fill algorithms, layer embroidery parameters, jump routing, and interactive Stitch Simulator.
---

# Embroidery Fills, Views & Simulator

## Canvas View Modes

Switch between pixel editing and live digitized stitch previews from the **View** menu or main toolbar:

| View Mode | Shortcut | What It Shows |
| :--- | :--- | :--- |
| **Pixel View** | ++ctrl+1++ | Crisp pixel-art artwork, hoop boundary, and interactive layer scale/rotation handles. |
| **Realistic Stitch View** | ++ctrl+2++ | Shaded thread passes (`0.38 mm` thread width approximation) that show stitch direction, overlap density, and sheen. |
| **Technical Stitch View** | ++ctrl+3++ | Vector stitch lines, needle penetration points, green start markers, red end squares, and high-contrast geometry. |

=== "Realistic Stitch View"

    ![Realistic Stitch View](assets/screenshot_realistic_view.png)

    /// caption
    Realistic Stitch View (`Ctrl+2`) previewing shaded `Auto Fill` thread passes inside the `7x5 in` hoop.
    ///

=== "Technical Stitch View"

    ![Technical Stitch View](assets/screenshot_technical_view.png)

    /// caption
    Technical Stitch View (`Ctrl+3`) zoomed in to show vector needle penetrations, green start dots, red end squares, and dashed jump lines.
    ///

### Stitch Overlays, Quick-Peek & Hover Inspection

- **Show Jump Stitches (`Ctrl+J`):** Checked (`True`) by default. Draws dashed jump-stitch lines between non-contiguous runs in stitch views.
- **Show Faint Pixel Underlay (`Ctrl+U`):** Unchecked (`False`) by default. Renders the underlying pixel art at `15%` opacity behind stitches so you can check pull compensation and registration.
- **Quick-Peek Pixel View (`` ` ``):** Hold ++grave++ in `Realistic Stitch View` or `Technical Stitch View` to reveal the pixel art. Release to return to stitches.
- **Stitch Hover Telemetry:** Moving the pointer over stitches in either stitch view highlights the hit needle segment and reports exact coordinates and color block details in the status bar.

---

## Five Fill Methods

Configure each layer's fill algorithm in the **Layer Embroidery Properties** dock (`Fill Method:`). Pixem digitizes each pixel cell analytically in layer-local millimeters (`Tier 1`) before projecting into hoop coordinates (`Tier 2`):

| Fill Method | Internal Key | Geometry & Texture | Enabled Controls |
| :--- | :--- | :--- | :--- |
| **Contour Fill** *(default)* | `contour_fill` | Concentric inset rectangular rings spiraling outward to each pixel edge. | `Pull Compensation`, `Max Stitch Length`, `Min Jump Stitch Length`, `Row Spacing` |
| **Auto Fill** | `auto_fill` | Alternating Tatami-staggered scanlines (`Odd-Pixel Angle` / `Even-Pixel Angle`) with optional perpendicular underlay. | `Pull Compensation`, `Max Stitch Length`, `Min Jump Stitch Length`, `Row Spacing`, `Odd-Pixel Angle`, `Even-Pixel Angle`, `Fill Underlay` |
| **Legacy Fill** | `legacy_fill` | Classic parallel pixel scanlines without Tatami row stagger, using checkerboard angles and optional underlay. | `Pull Compensation`, `Max Stitch Length`, `Min Jump Stitch Length`, `Row Spacing`, `Odd-Pixel Angle`, `Even-Pixel Angle`, `Fill Underlay` |
| **Circular Fill** | `circular_fill` | Liang-Barsky-clipped Archimedean spiral radiating around each pixel center with perimeter corner connectors. | `Pull Compensation`, `Max Stitch Length`, `Min Jump Stitch Length`, `Row Spacing` |
| **Cross Stitch (X)** | `cross_stitch` | Classic diagonal `X` stitches routed strictly along `BL ↔ TR` and `TL ↔ BR` diagonals through each pixel center. | `Max Stitch Length`, `Min Jump Stitch Length`, `Cross-Stitch Passes` |

!!! note "Automatic Control Coupling"

    The **Layer Embroidery Properties** dock automatically enables only parameters relevant to the selected `Fill Method:`:

    - Pixem enables `Odd-Pixel Angle (degrees):`, `Even-Pixel Angle (degrees):`, and `Fill Underlay:` only for `Auto Fill` and `Legacy Fill`.
    - Pixem disables `Pull Compensation (mm):` and `Row Spacing (mm):` in `Cross Stitch (X)`.
    - Pixem enables `Cross-Stitch Passes:` only in `Cross Stitch (X)`.

---

## Layer Embroidery Properties Reference

| UI Label | Default | Valid Range | Meaning |
| :--- | :--- | :--- | :--- |
| `Pull Compensation (mm):` | `0.0` | `0.0 – 5.0` | Half-width expansion added to pixel edges in millimeters to counter fabric pull-in. |
| `Max Stitch Length (mm):` | `1000.0` | `0.2 – 2000.0` | Maximum distance between consecutive needle drops before subdividing a segment. |
| `Min Jump Stitch Length (mm):` | `0.0` (`Auto (3.0 mm)`) | `0.0 – 2000.0` | Gap threshold separating trimless jumps from lock-and-trim jumps. `0.0` uses the planner default of `3.0 mm`. |
| `Fill Method:` | `Contour Fill` | 5 fill modes | Pixel digitization algorithm (`Contour Fill`, `Auto Fill`, `Legacy Fill`, `Circular Fill`, `Cross Stitch (X)`). |
| `Row Spacing (mm):` | `0.35` | `0.15 – 2.0` | Distance between adjacent scanlines, concentric contour rings, or spiral turns. |
| `Cross-Stitch Passes:` | `1` | `1 – 2` | Number of thread passes sewn along each diagonal in `Cross Stitch (X)` mode. |
| `Odd-Pixel Angle (degrees):` | `0` | `0 – 360` | Scanline angle for checkerboard pixels where `(x + y)` is odd (`Auto Fill` / `Legacy Fill`). |
| `Even-Pixel Angle (degrees):` | `90` | `0 – 360` | Scanline angle for checkerboard pixels where `(x + y)` is even (`Auto Fill` / `Legacy Fill`). |
| `Fill Underlay:` | Checked (`True`) | Checked / Unchecked | Sews a sparser perpendicular inset underlay (`3 × Row Spacing`) beneath `Auto Fill` and `Legacy Fill`. |

### How Pixem Routes Gaps (3-Band Seam Router)

Between consecutive runs or neighboring partitions of the same thread color, Pixem applies a 3-band gap rule:

1. **Direct Stitch (`≤ 0.35 mm`):** Adjacent shapes stitch directly together without a jump or trim.
2. **Trimless Jump (`> 0.35 mm` and `≤ Min Jump Stitch Length`):** Emits a direct jump without cutting thread.
3. **Lock-and-Trim (`> Min Jump Stitch Length`):** Inserts tie-off lock stitches, executes a thread `TRIM`, moves to the next entry point, and places tie-in lock stitches.

---

## Interactive Stitch Simulator (`Ctrl+Shift+P`)

Open the **Stitch Simulator** bar below the canvas via `View -> Show Stitch Simulator` (++ctrl+shift+p++), or press ++k++ directly to start playback. If you are currently in `Pixel View`, Pixem switches automatically to `Realistic Stitch View`.

![Stitch Simulator](assets/screenshot_stitch_simulator.png)

/// caption
Stitch Simulator showing proportional color-stop bands, active thread swatch (`Pumpkin`), needle crosshair, and stitch counter (`11,208 / 18,079`).
///

- **Color-Segmented Scrubber:** The timeline groove paints proportional bands for every coalesced color stop—played bands stay saturated while upcoming bands remain dimmed.
- **Speed Presets:** Choose `0.25x (100 spm)`, `1x (400 spm)`, `4x (1,600 spm)`, or `16x (6,400 spm)` relative to the `400 SPM` base rate.
- **Follow Needle:** Check `Follow Needle` to keep the active needle crosshair centered in the viewport while zoomed in.
- **Shuttle Shortcuts:** Use ++k++ (Play/Pause), ++j++ / ++l++ (Slower/Faster), ++comma++ / ++period++ (`-1` / `+1` stitch), ++less++ / ++greater++ (`-10` / `+10` stitches), and ++bracket-left++ / ++bracket-right++ (Previous/Next color stop).
