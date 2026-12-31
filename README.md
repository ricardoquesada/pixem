# Pixem

[![discord](https://img.shields.io/discord/775177861665521725.svg)](https://discord.gg/r5aMn6Cw5q)

**Pixem** converts pixel art and bitmap text into machine-embroidery patterns.

📖 **User Guide:** [https://retro.moe/pixem/](https://retro.moe/pixem/)

![Pixem Logo](src/res/logo512.png)

## Screenshot

![Pixem Realistic Stitch View](docs/assets/screenshot_realistic_view.png)

*Realistic Stitch View showing digitized pixel art, hoop bounds, layer panels, and live stitch telemetry. See more views in the [User Guide](https://retro.moe/pixem/#workspace-views).*

## Features

- **Image Import & Prep**: Import raster sprites with live preview, `Crop to content`, `Pixel Downscale`, `Color Reduction`, `Ignore Specks`, and `Fabric Knock-Out`.
- **Pixel-Art Digitizing**: Convert pixel and 8-bit bitmap text layers with five fill modes (`Contour`, `Auto`, `Legacy`, `Circular`, `Cross Stitch`), `8` Fabric Presets, `Basting Box`, and `Remove Hidden Overlaps`.
- **Canvas, Views & Editors**: Scale, rotate, mirror, and lock layers (`Ctrl+L`) with snapping and a Contextual Task Bar. Edit pixels (`Pencil`, `Eraser`, `Eyedropper`, `Flood Fill`, `Replace Color`), recolor palettes (`Ctrl+Shift+C`), and switch between Pixel, Realistic, Technical, and Density Map (`Ctrl+Shift+M`) views.
- **Routing, Sequence & Simulation**: Optimize partition routes (`Ctrl+Shift+O`) and reorder cross-layer stops in the **Sequence** dock with `Group Colors` and `MACHINE STOP` dividers. Run **Pre-Flight Checks**, find stitches (`Ctrl+Shift+F`), and simulate playback from `0.25x` to `128x`.
- **Patch & Test Tools**: Generate patch borders (`Add Patch Border...`), build parameter sweep sheets (`Generate Test Swatches...`), and sew cropped regions (`Export Test Area...`).
- **Machine Export & 1:1 Printing**: Export `.pes`, `.dst`, `.exp`, `.jef`, `.vp3`, `.pec`, `.xxx`, `.u01`, `.csv`, and multi-format `.zip` bundles with `14` built-in thread palettes, custom `.gpl` import, `CIEDE2000` snapping, and `300 DPI` `1:1` PDF placement sheets.
- **Cross-Platform & Reliable**: Built with Python 3.12+ and PySide6 for macOS, Windows, and Linux, with full undo/redo and session auto-recovery.

## Requirements

- Python 3.12 or newer
- PySide6

## Getting Started

### Installation

1. Clone the repository:
   ```shell
   git clone https://github.com/ricardoquesada/pixem.git
   cd pixem
   ```

2. Create and activate a virtual environment:
   ```shell
   make venv
   source venv/bin/activate
   ```

3. Install dependencies:
   ```shell
   pip install -r requirements-dev.txt
   ```

### Run the Application

Run Pixem with `make`:
```shell
make run
```

Or run Python directly:
```shell
python src/main.py
```

### Command-Line Options

```shell
# Open a project or image at startup
python src/main.py path/to/file.pixemproj

# Start the experimental MCP server on default port 8123
python src/main.py --mcp

# Start the experimental MCP server on a custom port
python src/main.py --mcp --mcp-port 9000
```

> **Note:** The MCP server is experimental, off by default, and optional. Pixem runs without any AI agent.

## Development

### Pre-commit Hooks

Install `pre-commit` hooks before committing changes:
```shell
pre-commit install
```

### Run Tests

```shell
make tests
```

## Support and Documentation

- [Documentation](https://retro.moe/pixem/): Installation, Guided Tutorial, Workspace, Embroidery Fills, Export & `1:1` Printing, and Keyboard Shortcuts.
- [Support on Discord][discord]: Join the `#pixem` channel under **"Misc Projects"**.

[discord]: https://discord.gg/r5aMn6Cw5q

## License

Pixem uses the Apache License, Version 2.0. See [LICENSE](LICENSE) for details.

## Authors

See [AUTHORS](AUTHORS) for the list of contributors.

---
Copyright (c) 2025-2026 Ricardo Quesada - [retro.moe](https://retro.moe)
