# AGENTS.md

This file provides an overview of the Pixem codebase for AI agents and developers.

## Project Overview

**Pixem** is a pixel-art to machine-embroidery application tailored for transforming pixel-based designs into embroidery patterns. It is a cross-platform desktop application built with **Python 3.12+** and **PySide6** (Qt for Python).

## Tech Stack

- **Language**: Python 3.12+
- **GUI Framework**: PySide6 (Qt)
- **Core Libraries**:
  - `pillow`: Image processing
  - `pystitch`: Machine embroidery format encoding/export
  - `networkx`: Graph algorithms (stitching pathfinding)
  - `coloraide`: Color manipulation and CIEDE2000 thread matching
  - `toml`: Project file serialization
  - `mcp`: Model Context Protocol server support
- **Build System**: Makefile, `pip`
- **Packaging**: `pyinstaller`
- **Testing**: standard `unittest` (in `tests/` directory)
- **Linting/Formatting**:
  - `black`: Code formatting
  - `isort`: Import sorting
  - `ruff`: Fast Python linter
  - Configured via `.pre-commit-config.yaml`

## Directory Structure

```
pixem/
├── src/                # Main source code
│   ├── main.py         # Application entry point
│   ├── main_window.py  # Main application window and UI coordination
│   ├── state.py        # Central state management (Data & Undo Stack)
│   ├── layer.py        # Layer data models (ImageLayer, TextLayer)
│   ├── canvas.py       # Custom widget for rendering the workspace
│   ├── undo_commands.py # Command implementations for Undo/Redo
│   ├── mcp_server.py   # MCP Server and Thread-safe Bridge
│   ├── ...             # Other modules (dialogs, utilities, parsers)
│   └── res/            # Resources (compiled Qt resources, icons)
├── tests/              # Unit tests
├── .github/            # GitHub Actions workflows
├── resources/          # Raw non-compiled resources (icons, translations)
├── requirements.txt    # Python dependencies
├── Makefile            # Convenience commands
└── README.md           # User facing documentation
```

## Architecture

Pixem follows a structure that separates **State** (Data), **Logic**, and **UI**.

### 1. State Management (`src/state.py`)
- The `State` class acts as the single source of truth for the open project.
- It manages:
  - **Layers**: A collection of `Layer` objects loaded from files or created.
  - **Properties**: Global project settings (Hoop size, colors, zoom).
  - **Undo Stack**: A `QUndoStack` that records all modification commands.
- It uses **PySide6 Signals** (e.g., `layer_added`, `property_changed`) to notify the UI of any state mutations.

### 2. Layers System (`src/layer.py`)
- The core data unit is the `Layer`.
- Layers can be:
  - `ImageLayer`: Based on a bitmap image.
  - `TextLayer`: Generated from text input.
- Layers contain **Partitions** (logic for pixel-to-stitch conversion regions) and **Properties** (position, rotation, etc.).
- `EmbeddingParameters` class handles machine-embroidery specific info.

### 3. Undo/Redo System (`src/undo_commands.py`)
- All state-modifying actions are encapsulated in `QUndoCommand` subclasses.
- The `State` class methods (like `add_layer`, `update_layer_properties`) push these commands onto the global `undo_stack`.

### 4. UI Layer
- `MainWindow` (`src/main_window.py`) orchestrates the application views and connects Signal/Slots.
- `Canvas` (`src/canvas.py`) is the custom painting widget responsible for rendering layers and handling direct mouse interactions.

### 5. Model Context Protocol (MCP) Server (`src/mcp_server.py`)
- Pixem exposes its state-modifying and query operations to AI agents via an MCP Server.
- **`McpServerThread`** (`QThread`): Runs the `FastMCP` server on a background event loop using the **Streamable HTTP** transport on port `8123` (by default).
- **`McpBridge`** (`QObject`): Dispatches tool calls from the background thread to the main GUI thread thread-safely using Qt's queued connections and `concurrent.futures.Future`.
- **Exposed Tools**: Includes tools for querying project/layer details, fetching layer images (Base64 PNG), setting layer/project properties, setting/getting/optimizing partition routes (`pixem_set_partition_route` / `pixem_get_partition_route` / `pixem_optimize_partition_route`), pathfinding (`pixem_find_auto_path`), querying stitch plan summaries (`pixem_get_stitch_plan_summary`), rendering stitch previews (`pixem_render_stitch_preview`), and triggering undo/redo. All state mutations from the MCP server are fully undoable and push to the main undo stack.

## Coding Conventions & Python Readability

All Python changes under `src/` and `tests/` follow Google Python Style / Readability standards adapted to Pixem's project conventions (4-space indentation, 100-character line limit, PySide6, and standard-library `unittest`, `logging`, and `argparse`). If your environment has access to the `/readability` skill, apply it to every Python edit while honoring these project conventions; otherwise, follow the self-contained rules below.

### Formatting, Imports & Project Rules
- **Formatting**: 4-space indentation (never tabs) and max **100 characters** per line, enforced via `isort --profile=black`, `black`, and `ruff` (`make format` and `make lint`).
- **Imports**: Order as `__future__` -> standard library -> third party -> local application imports (blank line between groups). Never use `import *` or circular imports, and prefer dedicated single-line module imports (except `typing` and `collections.abc` symbols).
- **Generated & Translated Assets**: Never hand-edit auto-generated `src/res/rc_resources.py`, and preserve existing Qt `self.tr(...)` translation keys when refactoring UI code.

### Type Annotations
- **Public Signatures**: Annotate all public function and method parameters and return values (omit `self`, `cls`, and `__init__` return type).
- **Modern Built-in Generics**: Use Python 3.12+ built-in generics (`list`, `dict`, `tuple`, `set`) and `X | None` / `A | B` unions rather than deprecated `typing` aliases (`List`, `Dict`, `Optional`, `Union`).
- **Abstract Collection Types**: Prefer `collections.abc` types (`Sequence`, `Mapping`, `Collection`, `Iterable`) in public parameters and return types unless callers intentionally mutate the container.
- **Structured Data**: Prefer `@dataclass(frozen=True)` or `TypedDict` over untyped `dict[str, Any]` for fixed-schema records.

### Docstrings (Google Style)
- **Modules**: Every non-test `.py` file must start with a module docstring summarizing its purpose.
- **Functions, Classes & `__init__`**: Write Google-style docstrings (`Args:`, `Returns:`, `Yields:`, `Raises:`, `Attributes:`) for public classes, `@dataclass` types, functions, methods, and `__init__` (`"""Initializes the instance."""`).
- **Nullable Contracts**: Whenever an argument or return type includes `None`, document what passing `None` does or when `None` is returned.
- **Overrides & Properties**: Mark overridden methods with `@override` (`from typing import override`) and omit redundant docstrings unless the contract changes. Use attribute-style docstrings for `@property` (describe the value, not `"Returns..."`). Omit trivial boilerplate docstrings on `test_*` methods.

### Constants, Defaults & Idioms
- **Immutable Constants & Regexes**: Use immutable containers (`tuple`, `frozenset`, `types.MappingProxyType`) for module/class `CAPS_WITH_UNDER` constants, and precompile static library regexes at module scope.
- **Default Arguments**: Never use mutable default values (`[]`, `{}`, `set()`); use a `None` sentinel instead.
- **Class & Function Structure**: Place `__init__` and factory `@classmethod` constructors at the top of classes before private helpers. Prefer module-level helpers or `@classmethod` over `@staticmethod`, keep functions focused (~40 lines max), and avoid nested functions unless closing over local variables.
- **Clean Control Flow**: Keep comprehensions to at most one `for` clause and ternaries unnested (≤ 3 lines). Prefer direct iteration, `enumerate()`, `dict.items()`, `dict.get()` / `setdefault()`, `zip(..., strict=True)`, implicit container truthiness (`if not items:`), and explicit `is None` / `is not None` checks.
- **Type Safety & Context Managers**: Avoid `getattr`/`hasattr`/`__dict__` reflection on known types and cross-class private attribute access; use `isinstance` and typed public properties. Always use `with` for files, sockets, and `tempfile.TemporaryDirectory()`.

### Logging & Exceptions
- **Logging**: Use the standard `logging` module with lazy `%s` placeholders—never f-strings in logging calls, and never pass the exception instance as an argument to `logging.exception()`.
- **Exceptions**: Catch specific exception types (never bare `except:`), never swallow exceptions silently without a justifying comment, chain re-raises with `raise ... from exc`, and avoid `assert` for runtime validation in `src/`.

### Unit Testing (`tests/`)
- **Autospecced Mocks**: Use `patch.object(..., autospec=True)` or `create_autospec(...)` instead of bare `MagicMock`/`Mock`.
- **Assertions & Logging**: Use `assertRaisesRegex` when checking error messages, and `self.assertLogs(...)` instead of mocking `logging`.
- **Hermetic Isolation**: Use `tempfile.TemporaryDirectory()` and isolated preferences doubles so tests never mutate host `QSettings` or hardcoded `/tmp` paths, and keep test loops explicit.

## Common Tasks

### Adding a new feature
1.  **Define Data**: If it requires new data, update `Layer`, `LayerProperties`, or `State`.
2.  **Define Command**: Create a new `QUndoCommand` in `src/undo_commands.py` to handle the mutation.
3.  **Update State**: Add a method in `State` to push this command.
4.  **Update UI**: Implement the trigger in `MainWindow` or a Dialog, calling the method on `State`.

### Running Tests
Use the Makefile:
```bash
make tests
```

### Formatting & Linting
Run the project formatters and linter before committing:
```bash
make format
make lint
```

### Running the App
```bash
make run
# or
python src/main.py

# To start the application with the MCP Server enabled (default port 8123)
python src/main.py --mcp

# To start the application with the MCP Server on a custom port
python src/main.py --mcp --mcp-port 9000
```

### Resource Management
- **Compile Resources** (`.qrc` -> `.py`):
  ```bash
  make resources
  ```
- **Update Translations**:
  ```bash
  make lupdate   # Extract strings
  make lrelease  # Compile translations
  ```
- **Build Distributable** (via PyInstaller):
  ```bash
  make dist
  ```
