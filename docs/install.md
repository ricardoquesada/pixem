---
icon: material/download
description: Install Pixem from pre-compiled binaries or Python source, review input formats, and view CLI options.
---

# Installation and Usage

## Installation

=== "Pre-compiled Binaries"

    Download the archive for your OS from the [latest GitHub Release](https://github.com/ricardoquesada/pixem/releases/latest):

    | Platform | Release Asset | Notes |
    | :--- | :--- | :--- |
    | **macOS** | `pixem-macos.zip` | Unzip and move `pixem.app` to `/Applications` (code-signed and notarized). |
    | **Windows** | `pixem-windows.exe` | Standalone executable. Run directly or add it to your `PATH`. |
    | **Linux** | `pixem-linux.AppImage` | Make executable before running: `chmod +x pixem-linux.AppImage && ./pixem-linux.AppImage`. |

=== "From Source"

    Pixem requires **Python 3.12 or newer** and **PySide6**.

    1. Clone the repository and open the folder:

        ```bash
        git clone https://github.com/ricardoquesada/pixem.git
        cd pixem
        ```

    2. Create and activate a virtual environment:

        ```bash
        make venv
        source venv/bin/activate
        ```

        On Windows (PowerShell):

        ```powershell
        python -m venv venv
        .\venv\Scripts\Activate.ps1
        ```

    3. Install dependencies (`requirements.txt` to run, or `requirements-dev.txt` for tests and linters):

        ```bash
        pip install -r requirements.txt
        ```

    4. Compile Qt resources on a fresh checkout, then start Pixem:

        ```bash
        make resources
        make run
        ```

        Or run Python directly:

        ```bash
        python src/main.py
        ```

---

## Supported Input Formats

| Format | Behavior on Open |
| :--- | :--- |
| `.pixemproj` | Native TOML project file storing hoop size, layers, transforms, embroidery parameters, and custom routes. |
| `.png`, `.jpg`, `.jpeg`, `.bmp`, `.webp`, `.gif` | Opens **Import Image Options** via `File -> Open Image or Project`, `Layer -> Add Image Layer`, drag-and-drop, or CLI. |

!!! note "Import Image Options & Drag-and-Drop"

    Opening or dropping a raster image opens **Import Image Options**. You can crop borders, downscale sprites, reduce colors, remove specks, and knock out a fabric background.

    Dropping images onto an open tab adds them as new layers. Multiple dropped images stagger by `5.0 mm`. Dropping a `.pixemproj` file opens a new project tab.

---

## Command-Line Options

```bash
pixem [OPTIONS] [file]
```

`file`
: Optional `.pixemproj` file or raster image to open at startup.

`--mcp`
: Start the optional localhost Streamable HTTP `MCP` server on `127.0.0.1` (off by default).

`--mcp-port <PORT>`
: Set the `MCP` server port when `--mcp` is active (default `8123`).

`--debug`
: Enable `DEBUG`-level logging to stdout and stderr.

`--version`
: Print `Pixem <version>` and exit.

```bash
# Open a bundled example project at startup
python src/main.py examples/pacman.pixemproj

# Start Pixem with the MCP server on port 9000
python src/main.py --mcp --mcp-port 9000
```

!!! note "Optional Experimental MCP Server"

    The `MCP` server is experimental, off by default, and optional. Pixem runs without any AI agent. You can also start, stop, or copy endpoint commands from the **MCP** status-bar badge.

---

## Localization

Pixem detects your system locale (`QLocale.system()`) and loads UI translations for **English (`en`)** and **Spanish (`es`)**. Other locales fall back to English.
