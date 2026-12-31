---
icon: material/compass-outline
description: Step-by-step tutorial for opening a sprite or project, configuring fabric and fill settings, optimizing stitch routes, checking density, simulating stitches, and exporting machine files.
---

# Guided Tutorial

This guide walks through `examples/pacman.pixemproj` and shows what changes when you open a raw image such as `examples/guali_adidas.png`.

---

## 1. Open a Project & Set the Hoop

=== "Existing Project (`pacman.pixemproj`)"

    1. Start Pixem and click `File -> Open Image or Project` (++ctrl+o++).
    2. Open `examples/pacman.pixemproj`.
    3. Review the saved project settings:
        - **Hoop Size:** `7x5 in (180x130 mm)`
        - **Pixel Size:** `2.8 × 2.8 mm` (`Square` `PAR`)
        - **Fill Method:** `Auto Fill` with `0.25 mm` pull compensation across `20` partitions.

=== "Raw Image (`guali_adidas.png`)"

    1. Drag `examples/guali_adidas.png` onto Pixem (or press ++ctrl+o++).
    2. In **Import Image Options**, review pixel and color counts. Toggle `Crop to content`, `Pixel Downscale`, `Color Reduction`, `Ignore Specks`, or `Fabric Knock-Out` as needed.
    3. Click **Import** to create a project using your default hoop (`4x4 in`) and pixel size (`2.5 mm`).

Configure the active workspace:

1. Press ++ctrl+shift+d++ (`Edit -> Document Properties`) to check or change the hoop preset for this document.
2. Toggle **Show Rulers** (++ctrl+r++) and **Show Grid** (++ctrl+g++). Click the top-left corner button to switch between `mm` and `in`.

---

## 2. Size, Position & Pick a Fabric Preset

Select the layer in the **Layers** dock or on the canvas:

1. Adjust `Pixel Width (mm):` or `Size (mm):` in **Layer Properties**. Keep `Pixel Aspect Ratio:` on `Square`, or choose `VGA / NTSC`, `PAL-N`, or `Freeform`.
2. Press ++ctrl+shift+h++ (`Layer -> Fit to Hoop`) to fit and center the layer inside the hoop.
3. Nudge fine offsets with arrow keys (`0.5 mm`) or ++shift++ + arrow keys (`5.0 mm`).
4. In **Layer Embroidery Properties**, select a **Fabric Preset:** (such as `Standard` for twill or `Knit` for T-shirts) to set balanced row spacing, pull compensation, and underlay automatically. Click **All** to apply it to every unlocked layer.

---

## 3. Optimize Routes & Sewing Sequence

Pixem splits each color into **Partitions** in the **Partitions** dock and lists the final machine order in the **Sequence** dock:

1. Press ++ctrl+shift+o++ (`Partition -> Optimize All Partitions`) to optimize every partition in the active layer in one undoable step.
2. To inspect or edit one route by hand, double-click a partition (or press ++ctrl+alt+p++) to open the **Partition Editor**.

    ![Partition Editor](assets/screenshot_partition_editor.png)

    /// caption
    Partition Editor inspecting ordered pixel `Rect` cells and route optimization telemetry.
    ///

3. Press ++o++ (**Optimize Route**) to minimize jumps, or press ++a++ (**Add Auto Path**) to connect two pixels. Press ++m++ (**Add Manual Path**) to place vertices manually, then click **OK**.
4. Open the **Sequence** dock to review cross-layer sewing order. Click `Group Colors` to minimize thread changes across layers, use `Earlier` / `Later` to reorder stops, or click `Stop` to insert a `MACHINE STOP` divider.

---

## 4. Check Density, Pre-Flight Issues & Simulate

Inspect the stitch plan before exporting:

1. Press ++ctrl+2++ (**Realistic Stitch View**) or ++ctrl+3++ (**Technical Stitch View**). Hold ++grave++ to quick-peek the pixels underneath.
2. Press ++ctrl+shift+m++ (**Show Density Map**) to spot thread pile-ups. If upper layers cover lower layers, enable `Layer -> Remove Hidden Overlaps`.
3. Check the **Pre-Flight Checks** badge in the status bar (`✓ Ready` or `N issues`). Click it to inspect any warnings, highlight spots on canvas, or apply one-click fixes.
4. Press ++ctrl+shift+p++ (`View -> Show Stitch Simulator`) to open the **Stitch Simulator**.

    ![Stitch Simulator](assets/screenshot_stitch_simulator.png)

    /// caption
    Stitch Simulator playing back stitches across proportional color-stop bands.
    ///

5. Use shuttle shortcuts to scrub:
    - ++k++ to play or pause.
    - ++j++ / ++l++ to adjust speed (`0.25x` to `128x`).
    - ++comma++ / ++period++ (`-1` / `+1` stitch) and ++less++ / ++greater++ (`-10` / `+10` stitches).
    - ++bracket-left++ / ++bracket-right++ to jump between color stops, or ++ctrl+shift+f++ (`Find Stitch...`) to jump to a stitch number.

---

## 5. Export & Print a 1:1 Placement Sheet

1. Press ++ctrl+e++ (`File -> Export Embroidery...`) to open **Embroidery Export Options**.
    - Check stitch counts, color stops, dimensions, and estimated sew time.
    - Keep `Origin Alignment:` on `Design Center (Recommended)` for most home machines.
    - Pick one of the `14` built-in thread palettes (or import a `.gpl` file). Check `Snap thread colors to selected palette` to quantize colors via `CIEDE2000`.
    - Click **Export...** to save `.pes`, `.dst`, `.exp`, `.jef`, `.vp3`, `.pec`, `.xxx`, `.u01`, or `.csv`. (Use `File -> Export Test Area...` for a cropped scrap-fabric test, or `File -> Export All Formats (.zip)...` for a full bundle.)
2. Press ++ctrl+p++ (`File -> Print / Report...`) to print or export a `300 DPI` PDF with Job Overview, Color Sequence, and `1:1` placement templates. Print at **100% / Actual Size** and check the footer calibration rulers before hooping fabric.

Next, read [Workspace, Layers & Editors](workspace.md) or [Embroidery Fills, Views & Simulator](embroidery.md).
