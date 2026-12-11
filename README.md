# Pixem

[![discord](https://img.shields.io/discord/775177861665521725.svg)](https://discord.gg/r5aMn6Cw5q)

**Pixem** is a pixel-art to machine-embroidery application. It allows you to transform pixel-based designs into embroidery patterns, bridging the gap between digital art and physical textiles.

📖 **User Guide & Documentation:** [https://retro.moe/pixem/](https://retro.moe/pixem/) (Installation, Guided Tutorial, Embroidery Fills, `1:1` Scale Printing, and Keyboard Shortcuts)

![Pixem Logo](src/res/logo512.png)

## Screenshot

![Pixem Realistic Stitch View](docs/assets/screenshot_realistic_view.png)

*Realistic Stitch View showing a pixel-art design digitized into machine-embroidery stitches with hoop bounds, layer/partition panels, and live stitch telemetry. See more views in the [User Guide](https://retro.moe/pixem/#workspace-views).*

## Features

- **Pixel-Art Digitizing**: Convert pixel-art layers and text into machine-embroidery stitches with five fill modes (`auto_fill`, `legacy_fill`, `contour_fill`, `circular_fill`, `cross_stitch`), pull compensation, underlay, `Crop to Content`, and custom stitch routing.
- **Interactive Canvas & Editors**: Scale (aspect-locked by default), rotate, and mirror layers on the canvas with snapping and live numeric feedback, edit pixels with `Pencil`, `Eraser`, `Eyedropper`, `Flood Fill`, and `Replace Color`, and switch between Pixel View, Realistic Thread View, Technical Stitch View, and the interactive Stitch Player simulator.
- **Layer & Partition Management**: Organize your design across multiple layers, jump right in from the Welcome Screen, recolor partitions without losing routes, and run `Optimize All Partitions` (`Ctrl+Shift+O`).
- **Undo/Redo Support**: Full command-based undo/redo system for all actions.
- **Direct Machine Embroidery & Image Export**: Export directly to `.pes`, `.dst`, `.exp`, `.jef`, `.vp3`, `.pec`, `.xxx`, `.u01`, and `.csv` with `11` built-in manufacturer thread palettes, custom `.gpl` palette import, and optional `CIEDE2000` palette color snapping, as well as PNG and legacy Ink/Stitch SVG.
- **Embroidery Report & 1:1 Scale Printing**: Preview, print, and export 300 DPI PDF operator sheets with Job Overview, ordered Color Sequence, and multi-page `1:1` placement templates with origin crosshairs, crop marks, and calibration rulers.
- **Machine Embroidery Focused**: Features like "Fit to Hoop" and live stitch telemetry ensure your designs are ready for production.
- **Cross-Platform**: Built with Python and PySide6, designed to run on macOS, Windows, and Linux.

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

### Running the Application

To start Pixem, run:
```shell
make run
```

Or directly via python:
```shell
python src/main.py
```

### Command Line Options

You can pass arguments to the startup script to open files or enable developer features:

```shell
# Open a specific project or image on startup
python src/main.py path/to/file.pixemproj

# Start the application with the experimental Model Context Protocol (MCP) Server enabled (default port 8123)
python src/main.py --mcp

# Start the experimental MCP Server on a custom port
python src/main.py --mcp --mcp-port 9000
```

> **Note:** The MCP server is experimental, disabled by default, and totally optional. Pixem works completely without any AI agent.

## Development

### Pre-commit Hooks

We use `pre-commit` to ensure code quality. Install it with:
```shell
pre-commit install
```

To update hooks:
```shell
pre-commit autoupdate
```

### Running Tests

```shell
make tests
```

## Support and Documentation

- [Documentation](https://retro.moe/pixem/): Installation, Guided Tutorial, Embroidery Fills, `1:1` Scale Printing, and Keyboard Shortcuts.
- [Support in Discord][discord]: Join the `#pixem` channel under **"Misc Projects"**.

[discord]: https://discord.gg/r5aMn6Cw5q

## License

Pixem is licensed under the Apache License, Version 2.0. See the [LICENSE](LICENSE) file for more details.

## Authors

See the [AUTHORS](AUTHORS) file for a list of contributors.

---
Copyright (c) 2025-2026 Ricardo Quesada - [retro.moe](https://retro.moe)
