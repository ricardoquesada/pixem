# Pixem
# Copyright 2025 - Ricardo Quesada

"""Persistent application preferences backed by Qt ``QSettings``."""

import contextlib
import logging
import math
import os.path
import re
import shutil
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

from PySide6.QtCore import QByteArray, QObject, QSettings, QStandardPaths, Signal

from embroidery.threads import (
    DEFAULT_THREAD_PALETTE_ID,
    ThreadPalette,
    get_thread_palette,
    has_thread_palette,
    load_gpl_palette,
    register_custom_palette,
    resolve_thread_palette_id,
    unregister_custom_palette,
)

logger = logging.getLogger(__name__)
_CUSTOM_FILENAME_SLUG_RE = re.compile(r"[^a-z0-9_-]+")

_REPORT_PAPER_SIZES: frozenset[str] = frozenset(("letter", "a4"))
_REPORT_ORIENTATIONS: frozenset[str] = frozenset(("portrait", "landscape"))
_REPORT_RENDER_STYLES: frozenset[str] = frozenset(("realistic", "technical"))

_REPORT_ENUM_SPECS: Mapping[str, tuple[frozenset[str], str]] = MappingProxyType(
    {
        "paper_size": (_REPORT_PAPER_SIZES, "letter"),
        "orientation": (_REPORT_ORIENTATIONS, "portrait"),
        "render_style": (_REPORT_RENDER_STYLES, "realistic"),
    }
)

_REPORT_BOOL_SPECS: Mapping[str, bool] = MappingProxyType(
    {
        "include_overview": True,
        "include_color_sequence": True,
        "include_scale_template": True,
        "show_jump_stitches": False,
        "show_ghost_silhouette": True,
        "include_hoop_in_template": True,
        "auto_rotate_template": True,
    }
)

_REPORT_INT_SPECS: Mapping[str, tuple[int, int, int]] = MappingProxyType(
    {
        "machine_spm": (700, 100, 2000),
    }
)

_REPORT_FLOAT_SPECS: Mapping[str, tuple[float, float, float]] = MappingProxyType(
    {
        "tile_overlap_mm": (10.0, 0.0, 30.0),
        "trim_seconds": (10.0, 0.0, 120.0),
        "color_change_seconds": (10.0, 0.0, 300.0),
        "setup_seconds": (0.0, 0.0, 3600.0),
        "upper_thread_factor": (2.0, 1.0, 10.0),
        "bobbin_thread_factor": (1.0, 0.5, 10.0),
    }
)


def _sanitize_enum(value: Any, allowed: frozenset[str], default: str) -> str:
    """Return lowercase ``value`` if present in ``allowed``, otherwise ``default``."""
    if isinstance(value, str):
        candidate = value.strip().lower()
        if candidate in allowed:
            return candidate
    return default


def _sanitize_bool(value: Any, default: bool) -> bool:
    """Coerce a raw ``QSettings`` boolean without treating ``"false"`` as True."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        # QSettings INI storage can return strings such as "false", where bool("false") is True.
        lowered = value.strip().lower()
        if lowered in {"false", "0", "no", "off", ""}:
            return False
        if lowered in {"true", "1", "yes", "on"}:
            return True
        return default
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return default
        return bool(value)
    return default


def _sanitize_int(value: Any, default: int, lo: int, hi: int) -> int:
    """Parse an integer and clamp to ``[lo, hi]``, rejecting bools and non-finite floats."""
    # Reject bools explicitly because bool is a subclass of int in Python.
    if isinstance(value, bool):
        return default
    if isinstance(value, float) and not math.isfinite(value):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(hi, parsed))


def _sanitize_float(value: Any, default: float, lo: float, hi: float) -> float:
    """Parse a finite float and clamp to ``[lo, hi]``, rejecting bools and NaN/Inf."""
    if isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    # Guard NaN and Inf before clamping because max/min do not sanitize non-finite floats.
    if not math.isfinite(parsed):
        return default
    return max(lo, min(hi, parsed))


class Preferences(QObject):
    """Singleton-managed wrapper around ``QSettings`` for user preferences.

    Signals notify open canvases and dialogs whenever shared visual settings
    (colors, grid visibility/spacing, snapping modes, or default hoop size)
    change.
    """

    STATE_VERSION = 1
    MAX_RECENT_FILES = 20

    partition_background_color_changed = Signal(str)
    canvas_background_color_changed = Signal(str)
    canvas_hoop_color_changed = Signal(str)
    canvas_handle_color_changed = Signal(str)
    grid_visible_changed = Signal(bool)
    grid_size_changed = Signal(float)
    snap_to_grid_changed = Signal(bool)
    snap_to_hoop_changed = Signal(bool)
    snap_to_layers_changed = Signal(bool)
    hoop_visible_changed = Signal(bool)
    hoop_size_changed = Signal(tuple)
    rulers_visible_changed = Signal(bool)
    ruler_unit_changed = Signal(str)
    thread_palette_changed = Signal(str)
    custom_palettes_changed = Signal()

    def __init__(self):
        """Initializes the instance and loads valid recent file paths."""
        super().__init__()
        self._settings = QSettings()
        self._recent_files: list[str] = []

        self._load_recent_files()

        # Migration: correct transparent handle color if it was saved.
        if self.get_canvas_handle_color_name() == "#007acdff":
            self.set_canvas_handle_color_name("#ff007acd")

    def get_window_geometry(self) -> QByteArray | bytes | None:
        """Returns the saved main window geometry bytes, or None if unset."""
        return self._settings.value("main_window/window_geometry", defaultValue=None)

    def get_window_state(self) -> QByteArray | bytes | None:
        """Returns the saved main window dock/toolbar state bytes, or None if unset."""
        return self._settings.value("main_window/window_state", defaultValue=None)

    def set_window_geometry(self, geometry: QByteArray | bytes | None) -> None:
        """Persists the main window geometry bytes (or clears when None)."""
        self._settings.setValue("main_window/window_geometry", geometry)

    def set_window_state(self, state: QByteArray | bytes | None) -> None:
        """Persists the main window dock/toolbar state bytes (or clears when None)."""
        self._settings.setValue("main_window/window_state", state)

    def get_default_window_geometry(self) -> QByteArray | bytes | None:
        """Returns the fallback default window geometry bytes, or None if unset."""
        return self._settings.value("main_window/default_window_geometry", defaultValue=None)

    def get_default_window_state(self) -> QByteArray | bytes | None:
        """Returns the fallback default window state bytes, or None if unset."""
        return self._settings.value("main_window/default_window_state", defaultValue=None)

    def set_default_window_geometry(self, geometry: QByteArray | bytes | None) -> None:
        """Persists the fallback default window geometry bytes (or clears when None)."""
        self._settings.setValue("main_window/default_window_geometry", geometry)

    def set_default_window_state(self, state: QByteArray | bytes | None) -> None:
        """Persists the fallback default window state bytes (or clears when None)."""
        self._settings.setValue("main_window/default_window_state", state)

    def set_hoop_visible(self, visible: bool) -> None:
        """Updates the default hoop visibility preference and emits on change."""
        if self.get_hoop_visible() != visible:
            self._settings.setValue("hoop/visible", visible)
            self.hoop_visible_changed.emit(visible)

    def get_hoop_visible(self) -> bool:
        """Returns whether the hoop overlay is visible by default."""
        return _sanitize_bool(self._settings.value("hoop/visible", defaultValue=True), True)

    def set_hoop_size(self, size: tuple[float, float]) -> None:
        """Updates the default hoop size ``(width_in, height_in)`` and emits on change."""
        current = self.get_hoop_size()
        if current[0] != size[0] or current[1] != size[1]:
            self._settings.setValue("hoop/size_x", size[0])
            self._settings.setValue("hoop/size_y", size[1])
            self.hoop_size_changed.emit(size)

    def get_hoop_size(self) -> tuple[float, float]:
        """Returns the default hoop size ``(width_in, height_in)`` in inches."""
        width_in = _sanitize_float(
            self._settings.value("hoop/size_x", defaultValue=4.0), 4.0, 0.1, 100.0
        )
        height_in = _sanitize_float(
            self._settings.value("hoop/size_y", defaultValue=4.0), 4.0, 0.1, 100.0
        )
        return width_in, height_in

    def get_custom_hoop_size(self) -> tuple[float, float]:
        """Returns the persisted custom hoop size ``(width_in, height_in)`` in inches."""
        width_in = _sanitize_float(
            self._settings.value("hoop/custom_size_x", defaultValue=10.0), 10.0, 0.1, 100.0
        )
        height_in = _sanitize_float(
            self._settings.value("hoop/custom_size_y", defaultValue=10.0), 10.0, 0.1, 100.0
        )
        return width_in, height_in

    def set_custom_hoop_size(self, size: tuple[float, float]) -> None:
        """Persists the custom hoop size ``(width_in, height_in)`` separately from presets."""
        width_in = _sanitize_float(size[0], 10.0, 0.1, 100.0)
        height_in = _sanitize_float(size[1], 10.0, 0.1, 100.0)
        self._settings.setValue("hoop/custom_size_x", width_in)
        self._settings.setValue("hoop/custom_size_y", height_in)

    def get_hoop_color_name(self) -> str:
        """Returns the default hoop boundary hex color string."""
        return str(self._settings.value("hoop/foreground_color", defaultValue="#c0c0c0ff"))

    def set_hoop_color_name(self, color: str) -> None:
        """Updates the default hoop color and emits on change."""
        if self.get_hoop_color_name() != color:
            self._settings.setValue("hoop/foreground_color", color)
            self.canvas_hoop_color_changed.emit(color)

    def set_open_file_on_startup(self, value: bool) -> None:
        """Sets whether previously open files are reopened on startup."""
        self._settings.setValue("files/open_file_on_startup", value)

    def get_open_file_on_startup(self) -> bool:
        """Returns whether previously open files are reopened on startup."""
        return _sanitize_bool(
            self._settings.value("files/open_file_on_startup", defaultValue=True), True
        )

    def set_open_files(self, files: Sequence[str]) -> None:
        """Persists the list of currently open file paths."""
        self._settings.setValue("files/open_files", list(files))

    def get_open_files(self) -> Sequence[str]:
        """Returns the persisted list of open file paths."""
        files = self._settings.value("files/open_files", [])
        if files is None:
            return []
        if isinstance(files, str):
            return [files]
        return list(files)

    def set_active_file(self, filename: str | None) -> None:
        """Persists the active document file path, or None when untitled."""
        self._settings.setValue("files/active_file", filename)

    def get_active_file(self) -> str | None:
        """Returns the persisted active file path, or None if none was recorded."""
        return self._settings.value("files/active_file", defaultValue=None)

    def get_recent_files(self) -> Sequence[str]:
        """Returns the MRU list of existing recent project/image file paths."""
        return self._recent_files

    def add_recent_file(self, filename: str) -> None:
        """Prepends ``filename`` to the MRU recent-files list and persists it."""
        if filename in self._recent_files:
            self._recent_files.remove(filename)
        self._recent_files.insert(0, filename)
        if len(self._recent_files) > self.MAX_RECENT_FILES:
            self._recent_files.pop()
        self.save_recent_files()

    def clear_recent_files(self) -> None:
        """Clears all entries from the recent-files list."""
        self._recent_files.clear()
        self.save_recent_files()

    def save_recent_files(self) -> None:
        """Writes the current recent-files list to ``QSettings``."""
        self._settings.setValue("files/recent_files", self._recent_files)

    def _get_existing_dir(self, key: str) -> str:
        """Returns a persisted directory path for ``key`` if it still exists."""
        raw = self._settings.value(key, defaultValue="")
        if isinstance(raw, str) and raw and os.path.isdir(raw):
            return raw
        return ""

    def _set_existing_dir(self, key: str, directory: str) -> None:
        """Persists ``directory`` under ``key`` only when it points to an existing dir."""
        if directory and os.path.isdir(directory):
            self._settings.setValue(key, directory)

    def get_last_project_dir(self) -> str:
        """Returns the last-used project directory if it still exists, otherwise ``""``."""
        return self._get_existing_dir("files/last_project_dir")

    def set_last_project_dir(self, directory: str) -> None:
        """Persists ``directory`` as the last-used project directory if it exists."""
        self._set_existing_dir("files/last_project_dir", directory)

    def get_last_image_dir(self) -> str:
        """Returns the last-used image import directory if it still exists, otherwise ``""``."""
        return self._get_existing_dir("files/last_image_dir")

    def set_last_image_dir(self, directory: str) -> None:
        """Persists ``directory`` as the last-used image import directory if it exists."""
        self._set_existing_dir("files/last_image_dir", directory)

    def get_crop_to_content_on_import(self) -> bool:
        """Returns whether imported images should be cropped to content by default."""
        return _sanitize_bool(
            self._settings.value("files/crop_to_content_on_import", defaultValue=False),
            False,
        )

    def set_crop_to_content_on_import(self, enabled: bool) -> None:
        """Persists the default ``Crop to content`` preference for image imports."""
        self._settings.setValue("files/crop_to_content_on_import", bool(enabled))

    def get_partition_foreground_color_name(self) -> str:
        """Returns the selected partition highlight hex color string."""
        return str(self._settings.value("partition/foreground_color", defaultValue="#800000ff"))

    def set_partition_foreground_color_name(self, color: str) -> None:
        """Persists the selected partition highlight hex color string."""
        self._settings.setValue("partition/foreground_color", color)

    def get_partition_background_color_name(self) -> str:
        """Returns the unselected partition overlay hex color string."""
        return str(self._settings.value("partition/background_color", defaultValue="#80ff0000"))

    def set_partition_background_color_name(self, color: str) -> None:
        """Updates the unselected partition overlay color and emits on change."""
        if self.get_partition_background_color_name() != color:
            self._settings.setValue("partition/background_color", color)
            self.partition_background_color_changed.emit(color)

    def get_canvas_background_color_name(self) -> str:
        """Returns the default workspace background hex color string."""
        return str(self._settings.value("canvas/background_color", defaultValue="#a0a0a0ff"))

    def set_canvas_background_color_name(self, color: str) -> None:
        """Updates the workspace background color and emits on change."""
        if self.get_canvas_background_color_name() != color:
            self._settings.setValue("canvas/background_color", color)
            self.canvas_background_color_changed.emit(color)

    def get_canvas_handle_color_name(self) -> str:
        """Returns the canvas selection handle hex color string."""
        return str(self._settings.value("canvas/handle_color", defaultValue="#ff007acd"))

    def set_canvas_handle_color_name(self, color: str) -> None:
        """Updates the canvas selection handle color and emits on change."""
        if self.get_canvas_handle_color_name() != color:
            self._settings.setValue("canvas/handle_color", color)
            self.canvas_handle_color_changed.emit(color)

    def get_grid_visible(self) -> bool:
        """Returns whether the canvas millimeter grid overlay is enabled."""
        return _sanitize_bool(
            self._settings.value("canvas/grid_visible", defaultValue=False), False
        )

    def set_grid_visible(self, visible: bool) -> None:
        """Updates grid visibility and emits on change."""
        if self.get_grid_visible() != visible:
            self._settings.setValue("canvas/grid_visible", visible)
            self.grid_visible_changed.emit(visible)

    def get_grid_size_mm(self) -> float:
        """Returns the canvas grid spacing in millimeters."""
        return _sanitize_float(
            self._settings.value("canvas/grid_size_mm", defaultValue=10.0), 10.0, 0.5, 500.0
        )

    def set_grid_size_mm(self, size: float) -> None:
        """Updates the canvas grid spacing in millimeters and emits on change."""
        sanitized = _sanitize_float(size, 10.0, 0.5, 500.0)
        if self.get_grid_size_mm() != sanitized:
            self._settings.setValue("canvas/grid_size_mm", sanitized)
            self.grid_size_changed.emit(sanitized)

    def get_snap_to_grid(self) -> bool:
        """Returns whether dragging snaps to the canvas grid."""
        return _sanitize_bool(self._settings.value("canvas/snap_to_grid", defaultValue=True), True)

    def set_snap_to_grid(self, snap: bool) -> None:
        """Updates snap-to-grid mode and emits on change."""
        if self.get_snap_to_grid() != snap:
            self._settings.setValue("canvas/snap_to_grid", snap)
            self.snap_to_grid_changed.emit(snap)

    def get_snap_to_hoop(self) -> bool:
        """Returns whether dragging snaps to the embroidery hoop boundary."""
        return _sanitize_bool(self._settings.value("canvas/snap_to_hoop", defaultValue=True), True)

    def set_snap_to_hoop(self, snap: bool) -> None:
        """Updates snap-to-hoop mode and emits on change."""
        if self.get_snap_to_hoop() != snap:
            self._settings.setValue("canvas/snap_to_hoop", snap)
            self.snap_to_hoop_changed.emit(snap)

    def get_snap_to_layers(self) -> bool:
        """Returns whether dragging snaps to sibling layer edges."""
        return _sanitize_bool(
            self._settings.value("canvas/snap_to_layers", defaultValue=True), True
        )

    def set_snap_to_layers(self, snap: bool) -> None:
        """Updates snap-to-layers mode and emits on change."""
        if self.get_snap_to_layers() != snap:
            self._settings.setValue("canvas/snap_to_layers", snap)
            self.snap_to_layers_changed.emit(snap)

    def set_delete_point_enabled(self, enabled: bool) -> None:
        """Persists whether deleting points in the partition editor is enabled."""
        self._settings.setValue("partition/delete_point_enabled", enabled)

    def get_delete_point_enabled(self) -> bool:
        """Returns whether deleting points in the partition editor is enabled."""
        return _sanitize_bool(
            self._settings.value("partition/delete_point_enabled", defaultValue=False), False
        )

    def get_report_settings(self) -> dict[str, Any]:
        """Return sanitized embroidery report settings from ``report/*`` in ``QSettings``.

        Validates enums, parses booleans safely, rejects non-finite numbers,
        and clamps numeric ranges across all 17 report preference keys.

        Returns:
            Dictionary mapping each report preference key to its sanitized value.
        """
        result: dict[str, Any] = {}
        for key, (allowed, default) in _REPORT_ENUM_SPECS.items():
            raw = self._settings.value(f"report/{key}", defaultValue=default, type=str)
            result[key] = _sanitize_enum(raw, allowed, default)

        for key, default in _REPORT_BOOL_SPECS.items():
            result[key] = self._read_report_bool(key, default)

        for key, (default, lo, hi) in _REPORT_INT_SPECS.items():
            result[key] = self._read_report_int(key, default, lo, hi)

        for key, (default, lo, hi) in _REPORT_FLOAT_SPECS.items():
            result[key] = self._read_report_float(key, default, lo, hi)

        return result

    def set_report_settings(self, settings: Mapping[str, Any]) -> None:
        """Persist sanitized, clamped embroidery report settings under ``report/*``.

        Args:
            settings: Mapping with any subset of the 17 report preference keys.
        """
        for key, (allowed, default) in _REPORT_ENUM_SPECS.items():
            if key in settings:
                self._settings.setValue(
                    f"report/{key}", _sanitize_enum(settings[key], allowed, default)
                )

        for key, default in _REPORT_BOOL_SPECS.items():
            if key in settings:
                self._settings.setValue(f"report/{key}", _sanitize_bool(settings[key], default))

        for key, (default, lo, hi) in _REPORT_INT_SPECS.items():
            if key in settings:
                self._settings.setValue(
                    f"report/{key}", _sanitize_int(settings[key], default, lo, hi)
                )

        for key, (default, lo, hi) in _REPORT_FLOAT_SPECS.items():
            if key in settings:
                self._settings.setValue(
                    f"report/{key}", _sanitize_float(settings[key], default, lo, hi)
                )

    def get_rulers_visible(self) -> bool:
        """Returns whether canvas physical rulers are visible."""
        return _sanitize_bool(
            self._settings.value("canvas/rulers_visible", defaultValue=True), True
        )

    def set_rulers_visible(self, visible: bool) -> None:
        """Persists canvas ruler visibility and emits on change."""
        flag = bool(visible)
        if self.get_rulers_visible() != flag:
            self._settings.setValue("canvas/rulers_visible", flag)
            self.rulers_visible_changed.emit(flag)

    def get_ruler_unit(self) -> str:
        """Returns the preferred canvas ruler unit (``"mm"`` or ``"in"``)."""
        raw = self._settings.value("canvas/ruler_unit", defaultValue="mm", type=str)
        return _sanitize_enum(raw, frozenset({"mm", "in"}), "mm")

    def set_ruler_unit(self, unit: str) -> None:
        """Persists the preferred canvas ruler unit and emits on change."""
        normalized = _sanitize_enum(unit, frozenset({"mm", "in"}), "mm")
        if self.get_ruler_unit() != normalized:
            self._settings.setValue("canvas/ruler_unit", normalized)
            self.ruler_unit_changed.emit(normalized)

    def get_thread_palette(self) -> str:
        """Returns the default embroidery thread palette identifier."""
        raw = self._settings.value(
            "embroidery/thread_palette", defaultValue=DEFAULT_THREAD_PALETTE_ID, type=str
        )
        return resolve_thread_palette_id(raw)

    def set_thread_palette(self, palette_id: str) -> None:
        """Persists the default embroidery thread palette identifier and emits on change."""
        if not has_thread_palette(palette_id):
            raise ValueError(f"Unknown thread palette: {palette_id!r}")
        if self.get_thread_palette() != palette_id:
            self._settings.setValue("embroidery/thread_palette", palette_id)
            self.thread_palette_changed.emit(palette_id)

    def get_custom_palettes_dir(self) -> Path:
        """Returns the writable application directory used to store imported ``.gpl`` palettes."""
        base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        root = Path(base) if base else Path.home() / ".pixem"
        return root / "palettes"

    def get_custom_palette_paths(self) -> Sequence[str]:
        """Returns existing filesystem paths for persisted custom ``.gpl`` palettes."""
        raw = self._settings.value("embroidery/custom_palettes", [])
        if raw is None or raw == "":
            return []
        candidates = [raw] if isinstance(raw, str) else list(raw)
        return [path for path in candidates if isinstance(path, str) and os.path.isfile(path)]

    def _save_custom_palette_paths(self, paths: Sequence[str]) -> None:
        self._settings.setValue("embroidery/custom_palettes", list(paths))

    def _allocate_custom_dest_path(self, source_path: Path, target_dir: Path) -> Path:
        """Selects a non-colliding ``.gpl`` destination path inside ``target_dir``."""
        ascii_stem = (
            unicodedata.normalize("NFKD", source_path.stem)
            .encode("ascii", "ignore")
            .decode("ascii")
        )
        slug = _CUSTOM_FILENAME_SLUG_RE.sub("_", ascii_stem.strip().lower()).strip("_") or "palette"
        candidate = target_dir / f"{slug}.gpl"
        resolved_source = source_path.resolve()
        if not candidate.exists() or candidate.resolve() == resolved_source:
            return candidate
        idx = 2
        while True:
            numbered = target_dir / f"{slug}_{idx}.gpl"
            if not numbered.exists() or numbered.resolve() == resolved_source:
                return numbered
            idx += 1

    def _allocate_custom_palette_id(self, base_id: str, dest_resolved: Path) -> str:
        """Returns a unique ``custom:...`` ID that does not collide with distinct palettes."""
        candidate = base_id
        idx = 2
        while has_thread_palette(candidate):
            existing = get_thread_palette(candidate)
            if (
                not existing.is_builtin
                and existing.source_path
                and Path(existing.source_path).resolve() == dest_resolved
            ):
                return candidate
            candidate = f"{base_id}_{idx}"
            idx += 1
        return candidate

    def import_custom_palette(
        self, filepath: str, *, custom_dir: Path | None = None
    ) -> ThreadPalette:
        """Validates, copies, registers, and persists a custom ``.gpl`` palette file.

        Args:
            filepath: Source ``.gpl`` file chosen by the user.
            custom_dir: Optional destination directory override for hermetic testing.

        Returns:
            Registered custom ``ThreadPalette`` backed by the stored file copy.

        Raises:
            OSError: If reading or copying the palette file fails.
            ValueError: If the file is not a valid ``.gpl`` palette.
        """
        source_path = Path(filepath)
        parsed = load_gpl_palette(source_path)

        target_dir = custom_dir if custom_dir is not None else self.get_custom_palettes_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        dest_path = self._allocate_custom_dest_path(source_path, target_dir)
        if source_path.resolve() != dest_path.resolve():
            shutil.copy2(source_path, dest_path)

        dest_resolved = dest_path.resolve()
        palette_id = self._allocate_custom_palette_id(parsed.palette_id, dest_resolved)
        stored_palette = register_custom_palette(
            replace(parsed, palette_id=palette_id, source_path=str(dest_path))
        )

        paths = list(self.get_custom_palette_paths())
        dest_str = str(dest_path)
        if not any(Path(existing).resolve() == dest_resolved for existing in paths):
            paths.append(dest_str)
            self._save_custom_palette_paths(paths)

        self.custom_palettes_changed.emit()
        return stored_palette

    def remove_custom_palette(self, palette_id: str, *, custom_dir: Path | None = None) -> bool:
        """Unregisters and removes a persisted custom palette.

        Args:
            palette_id: Custom palette identifier to delete.
            custom_dir: Optional managed palette directory override for testing.

        Returns:
            True if a custom palette was removed, False if unknown or built-in.
        """
        if not has_thread_palette(palette_id):
            return False
        palette = get_thread_palette(palette_id)
        if palette.is_builtin:
            return False

        raw_default = self._settings.value(
            "embroidery/thread_palette",
            defaultValue=DEFAULT_THREAD_PALETTE_ID,
            type=str,
        )
        was_default = raw_default == palette_id

        unregister_custom_palette(palette_id)

        target_dir = (
            custom_dir if custom_dir is not None else self.get_custom_palettes_dir()
        ).resolve()
        source_resolved = Path(palette.source_path).resolve() if palette.source_path else None
        remaining_paths = [
            path
            for path in self.get_custom_palette_paths()
            if source_resolved is None or Path(path).resolve() != source_resolved
        ]
        self._save_custom_palette_paths(remaining_paths)

        if source_resolved is not None and source_resolved.is_file():
            with contextlib.suppress(ValueError, OSError):
                if source_resolved.is_relative_to(target_dir):
                    source_resolved.unlink()

        if was_default:
            self._settings.setValue("embroidery/thread_palette", DEFAULT_THREAD_PALETTE_ID)
            self.thread_palette_changed.emit(DEFAULT_THREAD_PALETTE_ID)

        self.custom_palettes_changed.emit()
        return True

    def load_custom_palettes(self) -> Sequence[ThreadPalette]:
        """Loads and registers all valid persisted custom ``.gpl`` palettes."""
        loaded: list[ThreadPalette] = []
        valid_paths: list[str] = []
        raw_paths = self._settings.value("embroidery/custom_palettes", [])
        if raw_paths is None or raw_paths == "":
            candidates: list[object] = []
        elif isinstance(raw_paths, str):
            candidates = [raw_paths]
        else:
            candidates = list(raw_paths)

        for path_str in candidates:
            if not isinstance(path_str, str) or not os.path.isfile(path_str):
                logger.warning("Skipping missing custom thread palette file: %s", path_str)
                continue
            try:
                parsed = load_gpl_palette(path_str)
                palette_id = self._allocate_custom_palette_id(
                    parsed.palette_id, Path(path_str).resolve()
                )
                registered = register_custom_palette(replace(parsed, palette_id=palette_id))
            except (OSError, ValueError) as exc:
                logger.warning("Failed to load custom thread palette %s: %s", path_str, exc)
                continue
            loaded.append(registered)
            valid_paths.append(path_str)

        if valid_paths != candidates:
            self._save_custom_palette_paths(valid_paths)
        return loaded

    def _read_report_bool(self, key: str, default: bool) -> bool:
        raw = self._settings.value(f"report/{key}", defaultValue=default)
        return _sanitize_bool(raw, default)

    def _read_report_int(self, key: str, default: int, lo: int, hi: int) -> int:
        raw = self._settings.value(f"report/{key}", defaultValue=default)
        return _sanitize_int(raw, default, lo, hi)

    def _read_report_float(self, key: str, default: float, lo: float, hi: float) -> float:
        raw = self._settings.value(f"report/{key}", defaultValue=default)
        return _sanitize_float(raw, default, lo, hi)

    def _load_recent_files(self) -> None:
        recent_files = self._settings.value("files/recent_files", [])
        if isinstance(recent_files, list):
            self._recent_files = [filename for filename in recent_files if os.path.exists(filename)]
        elif isinstance(recent_files, str) and os.path.exists(recent_files):
            self._recent_files = [recent_files]


_global_preferences: Preferences | None = None


def get_global_preferences() -> Preferences:
    """Returns the lazily initialized singleton ``Preferences`` instance.

    Deferring instantiation ensures ``QSettings()`` is created after
    ``QApplication.setOrganizationName()`` has been configured.
    """
    global _global_preferences
    if _global_preferences is None:
        _global_preferences = Preferences()
    return _global_preferences


def set_global_preferences(prefs: Preferences | None) -> None:
    """Replaces or clears the global ``Preferences`` singleton (for test isolation)."""
    global _global_preferences
    _global_preferences = prefs
