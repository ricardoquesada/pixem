---
icon: material/download
description: Install Pixem using pre-compiled binaries or Python source, review supported project and raster image formats, and inspect CLI options.
---

# Installation and Usage

## Installation

=== "Pre-compiled Binaries"

    Download the release archive for your operating system from the [latest GitHub Release](https://github.com/ricardoquesada/pixem/releases/latest):

    | Platform | Release Asset | Notes |
    | :--- | :--- | :--- |
    | **macOS** | `pixem-macos.zip` | Unzip and move `pixem.app` to `/Applications` (code-signed and notarized). |
    | **Windows** | `pixem-windows.exe` | Standalone executable. Run directly or add it to your `PATH`. |
    | **Linux** | `pixem-linux.AppImage` | Make executable before you start it: `chmod +x pixem-linux.AppImage && ./pixem-linux.AppImage`. |

=== "From Source"

    Pixem requires **Python 3.12 or newer** and **PySide6**.

    1. Clone the repository and enter the project directory:

        ```bash
        git clone https://github.com/ricardoquesada/pixem.git
        cd pixem
        ```

    2. Create and activate the virtual environment:

        ```bash
        make venv
        source venv/bin/activate
        ```

        On Windows (PowerShell), create and activate a virtual environment manually:

        ```powershell
        python -m venv venv
        .\venv\Scripts\Activate.ps1
        ```

    3. Install dependencies (`requirements.txt` for running the app, or `requirements-dev.txt` if you also plan to run tests and linters):

        ```bash
        pip install -r requirements.txt
        ```

    4. Compile Qt resources if running from a fresh checkout without generated resources, then start Pixem:

        ```bash
        make resources
        make run
        ```

        Or run directly with Python:

        ```bash
        python src/main.py
        ```

---

## Supported Input Formats

Pixem opens both native project files and raster pixel-art images:

| Format | Behavior on Open |
| :--- | :--- |
| `.pixemproj` | Native TOML project file storing hoop size, zoom factor, embedded Base64 layer images, layer transforms, embroidery parameters, and custom partition stitch routes. |
| `.png`, `.jpg`, `.bmp` | Supported directly in the default **Open File** (`File -> Open Image or Project`) and **Open Image** (`Layer -> Add Image Layer`) dialog filters. |
| `.jpeg`, `.webp`, `.gif` | Supported via **drag-and-drop**, **command-line file argument**, or by switching the file dialog filter dropdown to `All files (*)`. |

!!! note "File Dialog Filter vs. Drag-and-Drop"

    By default, `File -> Open Image or Project` (++ctrl+o++) filters to `*.pixemproj *.png *.jpg *.bmp`, and `Layer -> Add Image Layer` (++ctrl+i++) filters to `*.png *.jpg *.bmp`. To open a `.jpeg`, `.webp`, or `.gif` via the file dialog, select `All files (*)` in the format filter. Or drop the image onto the Pixem window.

    If you drop raster images onto an open project tab, Pixem imports them as new `ImageLayer` items at the drop point. When you drop multiple images together, Pixem staggers each layer by `5.0 mm`. Dropping a `.pixemproj` file opens it in a project tab.

---

## Command-Line Options

When running from source (`python src/main.py`) or invoking the binary directly, Pixem accepts the following options:

```bash
pixem [OPTIONS] [file]
```

`file`
: Optional path to a `.pixemproj` project file or raster image to open immediately on startup.

`--mcp`
: Start the localhost Streamable HTTP `MCP` server on `127.0.0.1` alongside the GUI.

`--mcp-port <PORT>`
: Set the `MCP` server port when `--mcp` is active (default `8123`).

`--debug`
: Enable `DEBUG`-level application logging to stdout/stderr.

`--version`
: Print `Pixem <version>` and exit.

```bash
# Open a bundled example project on startup
python src/main.py examples/pacman.pixemproj

# Start Pixem with the MCP server listening on a custom port
python src/main.py --mcp --mcp-port 9000
```

---

## Localization

Pixem detects your operating system locale automatically (`QLocale.system()`) and loads built-in UI translations for **English (`en`)** and **Spanish (`es`)**, falling back to English for other locales.

!!! info "Documentation Language"

    We write the Phase 1 User Guide in English.
