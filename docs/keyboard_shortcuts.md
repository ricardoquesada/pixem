---
icon: material/keyboard-outline
description: Complete verified keyboard and mouse shortcut reference across Pixem's main window, canvas interactions, Stitch Simulator, Partition Editor, and Pixel Editor.
---

# Keyboard Shortcuts

!!! note "macOS Modifier Mapping"

    On macOS, Qt automatically maps `Ctrl` shortcuts in menus and toolbars to ++cmd++ (e.g., `Ctrl+S` becomes ++cmd+s++).

---

## Main Window — File, Edit & View

| Shortcut | Action | Menu Path |
| :--- | :--- | :--- |
| ++ctrl+n++ | New Project | `File -> New Project` |
| ++ctrl+o++ | Open Image or Project | `File -> Open Image or Project` |
| ++ctrl+w++ | Close Project | `File -> Close Project` |
| ++ctrl+s++ | Save Project | `File -> Save Project` |
| ++ctrl+shift+s++ | Save Project As... | `File -> Save Project As...` |
| ++ctrl+e++ | Export Embroidery... | `File -> Export Embroidery...` |
| ++ctrl+shift+e++ | Export Embroidery As... | `File -> Export Embroidery As...` |
| ++ctrl+p++ | Print / Report... | `File -> Print / Report...` |
| ++ctrl+q++ | Exit | `File -> Exit` |
| ++ctrl+z++ | Undo | `Edit -> Undo` |
| ++ctrl+shift+z++ | Redo | `Edit -> Redo` |
| ++ctrl+shift+d++ | Document Properties | `Edit -> Document Properties` |
| ++f1++ | Keyboard Shortcuts... | `Help -> Keyboard Shortcuts...` |
| `Zoom In` (e.g., ++ctrl+plus++) | Zoom In | `View -> Zoom In` |
| `Zoom Out` (e.g., ++ctrl+minus++) | Zoom Out | `View -> Zoom Out` |
| ++ctrl+0++ | Reset Zoom (`1:1`) | `View -> Reset Zoom (1:1)` |
| ++ctrl+9++ | Zoom to Fit | `View -> Zoom to Fit` |
| ++ctrl+1++ | Pixel View | `View -> Pixel View` |
| ++ctrl+2++ | Realistic Stitch View | `View -> Realistic Stitch View` |
| ++ctrl+3++ | Technical Stitch View | `View -> Technical Stitch View` |
| ++ctrl+j++ | Toggle Jump Stitches | `View -> Show Jump Stitches` |
| ++ctrl+u++ | Toggle Faint Pixel Underlay | `View -> Show Faint Pixel Underlay` |
| ++ctrl+g++ | Toggle Grid | `View -> Show Grid` |
| ++ctrl+r++ | Toggle Rulers | `View -> Show Rulers` |

---

## Main Window — Layers & Partitions

| Shortcut | Action | Menu Path |
| :--- | :--- | :--- |
| ++ctrl+i++ | Add Image Layer | `Layer -> Add Image Layer` |
| ++ctrl+t++ | Add Text Layer | `Layer -> Add Text Layer` |
| ++ctrl+d++ | Duplicate Layer | `Layer -> Duplicate Layer` |
| ++del++ / ++backspace++ | Delete Selected Layer or Partition | **Layers** / **Partitions** dock |
| ++ctrl+shift+h++ | Fit to Hoop | `Layer -> Fit to Hoop` |
| ++ctrl+alt+p++ | Edit Partition | `Partition -> Edit Partition` |
| ++ctrl+shift+o++ | Optimize All Partitions | `Partition -> Optimize All Partitions` |

---

## Canvas Direct Interactions

| Input | Action |
| :--- | :--- |
| ++plus++ / ++equal++ | Zoom in on canvas |
| ++minus++ | Zoom out on canvas |
| ++space++ + Left-drag | Pan canvas |
| Middle-mouse drag | Pan canvas |
| Hold ++grave++ | **Quick-Peek Pixel View** while in Realistic or Technical Stitch View |
| ++h++ | Flip selected layer horizontally |
| ++v++ | Flip selected layer vertically |
| ++left++ / ++right++ / ++up++ / ++down++ | Nudge selected layer by `0.5 mm` |
| ++shift+left++ / ++shift+right++ / ++shift+up++ / ++shift+down++ | Nudge selected layer by `5.0 mm` |
| ++shift++ + Drag corner handle | Toggle aspect-ratio lock while scaling layer |
| ++shift++ + Drag rotation handle | Snap rotation to `15°` increments |
| ++esc++ | Cancel active move, scale, or rotation drag on canvas |

---

## Stitch Simulator Shuttle

| Shortcut | Action |
| :--- | :--- |
| ++ctrl+shift+p++ | Toggle Stitch Simulator (`View -> Show Stitch Simulator`) |
| ++k++ | Play / Pause Stitch Simulation (also opens & starts simulator from `Pixel View`) |
| ++j++ | Decrease simulation speed |
| ++l++ | Increase simulation speed |
| ++comma++ | Step backward `1` stitch |
| ++period++ | Step forward `1` stitch |
| ++less++ | Step backward `10` stitches |
| ++greater++ | Step forward `10` stitches |
| ++bracket-left++ | Jump to previous color stop |
| ++bracket-right++ | Jump to next color stop |

---

## Partition Editor (`Ctrl+Alt+P`)

| Input | Action |
| :--- | :--- |
| ++p++ | Activate **Paint** tool |
| ++a++ | Activate **Add Auto Path** tool |
| ++m++ | Activate **Add Manual Path** tool |
| ++s++ | Activate **Select** tool |
| ++o++ | Run **Optimize Route** (`Optimize Stitch Route`) |
| ++0++ / ++1++ / ++ctrl+0++ | Reset editor zoom to default scale |
| ++ctrl+9++ | Zoom to Fit |
| ++plus++ / ++equal++ / ++minus++ | Zoom in / Zoom out |
| `Zoom In` / `Zoom Out` | Toolbar zoom shortcuts (`QKeySequence.StandardKey.ZoomIn` / `ZoomOut`) |
| ++enter++ or Left double-click | Finalize in-progress **Manual Path** |
| Right-click (in Manual Path mode) | Delete last placed vertex from in-progress **Manual Path** |
| Right-click (in Shape list) | Select all shapes from row `0` through the clicked row |
| ++shift+up++ / ++shift+left++ | Deselect last item in ordered selection and reorder selected shapes to front of route list |
| ++shift+down++ / ++shift+right++ | Append next unselected shape in list order and reorder selected shapes to front of route list |
| ++del++ / ++backspace++ | Delete selected `Path` items (and `Rect` items when you turn on `Enable Deleting Points`) |
| ++esc++ | Cancel in-progress manual path, or clear current shape selection |
| ++space++ + Left-drag / Middle-mouse drag | Pan editor canvas |
| ++ctrl+z++ / ++ctrl+shift+z++ | Local Undo / Redo inside Partition Editor |

---

## Pixel Editor (`Layer -> Edit Layer Pixels`)

| Input | Action |
| :--- | :--- |
| ++p++ | Activate **Pencil** tool |
| ++e++ | Activate **Eraser** tool |
| ++i++ | Activate **Eyedropper** tool |
| ++g++ | Activate **Flood Fill** tool |
| ++r++ | Activate **Replace Color** tool |
| Right-click on canvas | Quick color pick (automatically activates **Eraser** if transparent) |
| ++0++ / ++ctrl+0++ | Reset editor zoom to default scale |
| ++ctrl+9++ | Zoom to Fit |
| ++plus++ / ++equal++ / ++minus++ | Zoom in / Zoom out |
| ++space++ + Left-drag / Middle-mouse drag | Pan editor canvas |
| `Zoom In` / `Zoom Out` | Toolbar zoom shortcuts (`QKeySequence.StandardKey.ZoomIn` / `ZoomOut`) |
| ++ctrl+z++ / ++ctrl+shift+z++ | Local Undo / Redo inside Pixel Editor |
