---
icon: material/compass-outline
description: Step-by-step tutorial walking through opening a project or PNG sprite, arranging pixels in the hoop, optimizing partition stitch routes, simulating stitches, and exporting machine files and 1:1 templates.
---

# Guided Tutorial

This guide walks through an end-to-end workflow with `examples/pacman.pixemproj`. It also shows what differs when you open a raw image such as `examples/guali_adidas.png`.

---

## 1. Open a Project & Configure the Hoop

=== "Existing Project (`pacman.pixemproj`)"

    1. Start Pixem and choose `File -> Open Image or Project` (++ctrl+o++).
    2. Open `examples/pacman.pixemproj`.
    3. Notice the project defaults saved inside `.pixemproj`:
        - **Hoop Size:** `7x5 in (180x130 mm)`
        - **Pixel Size:** `2.8 × 2.8 mm` (`Square` `PAR`)
        - **Fill Method:** `Auto Fill` with `0.25 mm` pull compensation across `20` parsed color partitions.

=== "Raw Raster Image (`guali_adidas.png`)"

    1. Drag `examples/guali_adidas.png` onto the Welcome Screen or Pixem window (or open it via ++ctrl+o++).
    2. In **Import Image Options**, review the preview and toggle `Crop to content` if you want to trim outer borders, then click **Import**.
    3. Pixem creates a fresh project using your global preference defaults:
        - **Hoop Size:** `4x4 in (100x100 mm)`
        - **Pixel Size:** `2.5 × 2.5 mm` (`Square` `PAR`)
        - **Fill Method:** `Contour Fill` with `0.0 mm` pull compensation.

Next, configure the workspace for the active document:

1. Press ++ctrl+shift+d++ (`Edit -> Document Properties`) to check or change the active hoop preset. Changes apply only to the current document, not global defaults.
2. Toggle **Show Rulers** (++ctrl+r++) and **Show Grid** (++ctrl+g++). Click the top-left corner unit button to switch between `mm` and `in`.

---

## 2. Position & Size Pixels

Select the layer in the **Layers** dock (or click it directly on the canvas):

1. In the **Layer Properties** dock, inspect `Position X (mm):`, `Position Y (mm):`, `Pixel Aspect Ratio:`, `Pixel Width (mm):`, and `Pixel Height (mm):`.
    - With `Pixel Aspect Ratio:` set to `Square`, changing `Pixel Width (mm):` automatically keeps `Pixel Height (mm):` equal (`1:1`).
    - Switch `Pixel Aspect Ratio:` to `Freeform` to unlock `Pixel Height (mm):` and stretch pixels. Pick `VGA / NTSC` or `PAL-N` for retro CRT aspect ratios.
2. Use `Layer -> Fit to Hoop` (++ctrl+shift+h++) to fit and center the layer inside the hoop. Or use `Layer -> Align Horizontal Center` and `Layer -> Align Vertical Center` to center without resizing.
3. For fine adjustments on the canvas, press arrow keys to nudge by `0.5 mm` or ++shift++ + arrow keys to nudge by `5.0 mm`.

---

## 3. Inspect & Optimize Stitch Routes

Pixem parses each contiguous color in a layer into one or more **Partitions** in the **Partitions** dock. By default, Pixem stitches partitions from top to bottom in that list.

1. Double-click a partition in the **Partitions** dock (or select it and press ++ctrl+alt+p++ / `Partition -> Edit Partition`) to open the **Partition Editor**. (To optimize every partition in the active layer in one step instead, press ++ctrl+shift+o++ / `Partition -> Optimize All Partitions`.)

    ![Partition Editor](assets/screenshot_partition_editor.png)

    /// caption
    Partition Editor inspecting ordered pixel `Rect` cells and route optimization telemetry for a single color partition.
    ///

2. Notice that the right-hand list shows every `Rect(x, y)` pixel and `Path(...)` segment in sewing order.
3. Click **Optimize Route** (or press ++o++) to run `Optimize Stitch Route`.
    - When later partitions exist in the same layer, Pixem can hide travel stitches under those fills instead of emitting visible jump stitches.
4. To add a bridge by hand:
    - Press ++a++ (**Add Auto Path**), then click a start pixel and an end pixel of the same color. Pixem computes a weighted shortest path.
    - Or press ++m++ (**Add Manual Path**) and click vertices snapped to the selected corner anchor. Right-click to undo the last vertex, and press ++enter++ (or double-click) to finish.
5. Click **OK** to save the updated route back to the project (fully undoable with ++ctrl+z++).

---

## 4. Preview & Simulate Stitches

Before exporting to an embroidery machine, inspect the generated stitch plan directly on the canvas:

1. Press ++ctrl+2++ to switch to **Realistic Stitch View**, or ++ctrl+3++ to switch to **Technical Stitch View**.
2. Hold ++grave++ (backtick) in either stitch view to **Quick-Peek** the pixel art underneath. Release it to return to stitches.
3. Toggle **Show Jump Stitches** (++ctrl+j++) to show or hide dashed jump lines between distant runs. Toggle **Show Faint Pixel Underlay** (++ctrl+u++) to check stitch alignment against pixel edges.
4. Press ++ctrl+shift+p++ (`View -> Show Stitch Simulator`) to open the **Stitch Simulator** bar below the canvas.

    ![Stitch Simulator](assets/screenshot_stitch_simulator.png)

    /// caption
    Stitch Simulator playing back a digitized design across proportional color-stop bands on the timeline scrubber.
    ///

5. Use the simulator shuttle keys while the simulator stays visible:
    - ++k++ to play or pause (`Play / Pause Stitch Simulation`).
    - ++j++ to decrease speed, or ++l++ to increase speed.
    - ++comma++ / ++period++ to step `-1` / `+1` stitch, and ++less++ / ++greater++ for `-10` / `+10` stitches.
    - ++bracket-left++ / ++bracket-right++ to jump to the previous or next color stop.

---

## 5. Export & Print a 1:1 Placement Sheet

1. Press ++ctrl+e++ (`File -> Export Embroidery...`) to open **Embroidery Export Options**.
    - Check `Total Stitches:`, `Color Stops:`, `Trims / Jumps:`, `Dimensions:`, and `Estimated Time:`.
    - Keep `Origin Alignment:` on `Design Center (Recommended)` for most home machines. Or choose `Hoop / Canvas Center` to pin `(0, 0)` to the hoop center.
    - Choose a **Thread Palette:** (`Brother PEC`, `Isacord Polyester`, `Floriani Polyester`, `Madeira Polyneon`, `DMC Cotton`, or import a custom `.gpl` palette). Leave `Snap thread colors to selected palette` unchecked to keep exact project RGB colors with matched catalog metadata, or check it to quantize threads via `CIEDE2000`.
    - Click **Export...** and save as `.pes`, `.dst`, `.exp`, `.jef`, `.vp3`, `.pec`, `.xxx`, `.u01`, or `.csv`.
2. Press ++ctrl+p++ (`File -> Print / Report...`) to open **Embroidery Report & 1:1 Scale Print**.
    - Check that `Job Overview`, `Color Sequence`, and `1:1 Placement Template` have checkmarks. Then inspect the preview pages on the right.
    - Click `Print...` or `Export PDF...` (`300 DPI`) and print at **100% / Actual Size**. Check the printed `0–50 mm` and `0–2 in` rulers with a physical ruler before hooping fabric.

Next, dive deeper into [Workspace, Layers & Editors](workspace.md) or [Embroidery Fills, Views & Simulator](embroidery.md).
