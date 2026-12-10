# Pixem
# Copyright 2026 - Ricardo Quesada
"""Shared hermetic test doubles and QSettings isolation helpers."""

from __future__ import annotations

import inspect
import os
import sys
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

from PySide6.QtCore import QByteArray, QObject, QSettings, Signal

import preferences
from embroidery.threads import (
    DEFAULT_THREAD_PALETTE_ID,
    ThreadPalette,
    clear_custom_palettes,
    get_thread_palette,
    has_thread_palette,
    load_gpl_palette,
    register_custom_palette,
    resolve_thread_palette_id,
    unregister_custom_palette,
)

_PREFERENCE_TARGET_MODULE_NAMES: tuple[str, ...] = (
    "preferences",
    "state",
    "canvas",
    "canvas_transform_controller",
    "document",
    "embroidery_export_dialog",
    "main_window",
    "partition_dialog",
    "pixel_editor_dialog",
    "preference_dialog",
    "project_io_controller",
    "report_dialog",
    "viewport_zoom",
)


class FakePreferences(QObject):
    """Isolated in-memory Preferences double so tests never touch host QSettings."""

    STATE_VERSION = 1
    MAX_RECENT_FILES = 20

    partition_background_color_changed = Signal(str)
    canvas_background_color_changed = Signal(str)
    canvas_hoop_color_changed = Signal(str)
    canvas_handle_color_changed = Signal(str)
    hoop_visible_changed = Signal(bool)
    hoop_size_changed = Signal(tuple)
    grid_visible_changed = Signal(bool)
    grid_size_changed = Signal(float)
    snap_to_grid_changed = Signal(bool)
    snap_to_hoop_changed = Signal(bool)
    snap_to_layers_changed = Signal(bool)
    rulers_visible_changed = Signal(bool)
    ruler_unit_changed = Signal(str)
    thread_palette_changed = Signal(str)
    custom_palettes_changed = Signal()

    def __init__(
        self,
        *,
        hoop_size: tuple[float, float] = (4.0, 4.0),
        custom_hoop_size: tuple[float, float] = (10.0, 10.0),
        hoop_visible: bool = True,
        hoop_color_name: str = "#ff0000",
        canvas_background_color_name: str = "#000000",
        partition_foreground_color_name: str = "#ffffff",
        partition_background_color_name: str = "#00ff00",
        canvas_handle_color_name: str = "#ffaa00",
        grid_visible: bool = False,
        grid_size_mm: float = 10.0,
        snap_to_grid: bool = False,
        snap_to_hoop: bool = False,
        snap_to_layers: bool = False,
        rulers_visible: bool = True,
        ruler_unit: str = "mm",
        delete_point_enabled: bool = False,
        open_file_on_startup: bool = False,
        crop_to_content_on_import: bool = False,
        thread_palette: str = DEFAULT_THREAD_PALETTE_ID,
    ) -> None:
        super().__init__()
        self._hoop_size = hoop_size
        self._custom_hoop_size = custom_hoop_size
        self._hoop_visible = hoop_visible
        self._hoop_color_name = hoop_color_name
        self._canvas_background_color_name = canvas_background_color_name
        self._partition_foreground_color_name = partition_foreground_color_name
        self._partition_background_color_name = partition_background_color_name
        self._canvas_handle_color_name = canvas_handle_color_name
        self._grid_visible = grid_visible
        self._grid_size_mm = grid_size_mm
        self._snap_to_grid = snap_to_grid
        self._snap_to_hoop = snap_to_hoop
        self._snap_to_layers = snap_to_layers
        self._rulers_visible = rulers_visible
        self._ruler_unit = ruler_unit
        self._delete_point_enabled = delete_point_enabled
        self._open_file_on_startup = open_file_on_startup
        self._crop_to_content_on_import = bool(crop_to_content_on_import)
        self._thread_palette = resolve_thread_palette_id(thread_palette)
        self._custom_palette_paths: list[str] = []
        self._recent_files: list[str] = []
        self._open_files: list[str] = []
        self._active_file: str | None = None
        self._last_project_dir = ""
        self._last_image_dir = ""
        self._window_geometry: QByteArray | bytes | None = None
        self._window_state: QByteArray | bytes | None = None
        self._default_window_geometry: QByteArray | bytes | None = None
        self._default_window_state: QByteArray | bytes | None = None
        self._report_settings: dict[str, object] = {}

    def get_hoop_size(self) -> tuple[float, float]:
        return self._hoop_size

    def set_hoop_size(self, size: tuple[float, float]) -> None:
        if size != self._hoop_size:
            self._hoop_size = (float(size[0]), float(size[1]))
            self.hoop_size_changed.emit(self._hoop_size)

    def get_custom_hoop_size(self) -> tuple[float, float]:
        return self._custom_hoop_size

    def set_custom_hoop_size(self, size: tuple[float, float]) -> None:
        self._custom_hoop_size = (float(size[0]), float(size[1]))

    def get_hoop_color_name(self) -> str:
        return self._hoop_color_name

    def set_hoop_color_name(self, color: str) -> None:
        if color != self._hoop_color_name:
            self._hoop_color_name = color
            self.canvas_hoop_color_changed.emit(color)

    def get_hoop_visible(self) -> bool:
        return self._hoop_visible

    def set_hoop_visible(self, visible: bool) -> None:
        flag = bool(visible)
        if flag != self._hoop_visible:
            self._hoop_visible = flag
            self.hoop_visible_changed.emit(flag)

    def get_canvas_background_color_name(self) -> str:
        return self._canvas_background_color_name

    def set_canvas_background_color_name(self, color: str) -> None:
        if color != self._canvas_background_color_name:
            self._canvas_background_color_name = color
            self.canvas_background_color_changed.emit(color)

    def get_partition_foreground_color_name(self) -> str:
        return self._partition_foreground_color_name

    def set_partition_foreground_color_name(self, color: str) -> None:
        self._partition_foreground_color_name = color

    def get_partition_background_color_name(self) -> str:
        return self._partition_background_color_name

    def set_partition_background_color_name(self, color: str) -> None:
        if color != self._partition_background_color_name:
            self._partition_background_color_name = color
            self.partition_background_color_changed.emit(color)

    def get_canvas_handle_color_name(self) -> str:
        return self._canvas_handle_color_name

    def set_canvas_handle_color_name(self, color: str) -> None:
        if color != self._canvas_handle_color_name:
            self._canvas_handle_color_name = color
            self.canvas_handle_color_changed.emit(color)

    def get_grid_visible(self) -> bool:
        return self._grid_visible

    def set_grid_visible(self, visible: bool) -> None:
        flag = bool(visible)
        if flag != self._grid_visible:
            self._grid_visible = flag
            self.grid_visible_changed.emit(flag)

    def get_grid_size_mm(self) -> float:
        return self._grid_size_mm

    def set_grid_size_mm(self, size: float) -> None:
        val = float(size)
        if val != self._grid_size_mm:
            self._grid_size_mm = val
            self.grid_size_changed.emit(val)

    def get_snap_to_grid(self) -> bool:
        return self._snap_to_grid

    def set_snap_to_grid(self, snap: bool) -> None:
        flag = bool(snap)
        if flag != self._snap_to_grid:
            self._snap_to_grid = flag
            self.snap_to_grid_changed.emit(flag)

    def get_snap_to_hoop(self) -> bool:
        return self._snap_to_hoop

    def set_snap_to_hoop(self, snap: bool) -> None:
        flag = bool(snap)
        if flag != self._snap_to_hoop:
            self._snap_to_hoop = flag
            self.snap_to_hoop_changed.emit(flag)

    def get_snap_to_layers(self) -> bool:
        return self._snap_to_layers

    def set_snap_to_layers(self, snap: bool) -> None:
        flag = bool(snap)
        if flag != self._snap_to_layers:
            self._snap_to_layers = flag
            self.snap_to_layers_changed.emit(flag)

    def get_rulers_visible(self) -> bool:
        return self._rulers_visible

    def set_rulers_visible(self, visible: bool) -> None:
        flag = bool(visible)
        if flag != self._rulers_visible:
            self._rulers_visible = flag
            self.rulers_visible_changed.emit(flag)

    def get_ruler_unit(self) -> str:
        return self._ruler_unit

    def set_ruler_unit(self, unit: str) -> None:
        norm = unit if unit in ("mm", "in") else "mm"
        if norm != self._ruler_unit:
            self._ruler_unit = norm
            self.ruler_unit_changed.emit(norm)

    def get_open_file_on_startup(self) -> bool:
        return self._open_file_on_startup

    def set_open_file_on_startup(self, value: bool) -> None:
        self._open_file_on_startup = bool(value)

    def get_open_files(self) -> list[str]:
        return list(self._open_files)

    def set_open_files(self, files: Iterable[str]) -> None:
        self._open_files = list(files)

    def get_active_file(self) -> str | None:
        return self._active_file

    def set_active_file(self, filename: str | None) -> None:
        self._active_file = filename

    def get_recent_files(self) -> list[str]:
        return list(self._recent_files)

    def add_recent_file(self, filename: str) -> None:
        if filename in self._recent_files:
            self._recent_files.remove(filename)
        self._recent_files.insert(0, filename)
        if len(self._recent_files) > self.MAX_RECENT_FILES:
            self._recent_files.pop()

    def clear_recent_files(self) -> None:
        self._recent_files.clear()

    def save_recent_files(self) -> None:
        pass

    def get_window_geometry(self) -> QByteArray | bytes | None:
        return self._window_geometry

    def set_window_geometry(self, geometry: QByteArray | bytes | None) -> None:
        self._window_geometry = geometry

    def get_window_state(self) -> QByteArray | bytes | None:
        return self._window_state

    def set_window_state(self, state: QByteArray | bytes | None) -> None:
        self._window_state = state

    def get_default_window_geometry(self) -> QByteArray | bytes | None:
        return self._default_window_geometry

    def set_default_window_geometry(self, geometry: QByteArray | bytes | None) -> None:
        self._default_window_geometry = geometry

    def get_default_window_state(self) -> QByteArray | bytes | None:
        return self._default_window_state

    def set_default_window_state(self, state: QByteArray | bytes | None) -> None:
        self._default_window_state = state

    def get_delete_point_enabled(self) -> bool:
        return self._delete_point_enabled

    def set_delete_point_enabled(self, enabled: bool) -> None:
        self._delete_point_enabled = bool(enabled)

    def get_report_settings(self) -> dict[str, object]:
        return dict(self._report_settings)

    def set_report_settings(self, settings: dict[str, object]) -> None:
        self._report_settings.update(settings)

    def get_last_project_dir(self) -> str:
        return self._last_project_dir

    def set_last_project_dir(self, directory: str) -> None:
        if directory and os.path.isdir(directory):
            self._last_project_dir = directory

    def get_last_image_dir(self) -> str:
        return self._last_image_dir

    def set_last_image_dir(self, directory: str) -> None:
        if directory and os.path.isdir(directory):
            self._last_image_dir = directory

    def get_crop_to_content_on_import(self) -> bool:
        return self._crop_to_content_on_import

    def set_crop_to_content_on_import(self, enabled: bool) -> None:
        self._crop_to_content_on_import = bool(enabled)

    def get_thread_palette(self) -> str:
        return resolve_thread_palette_id(self._thread_palette)

    def set_thread_palette(self, palette_id: str) -> None:
        if not has_thread_palette(palette_id):
            raise ValueError(f"Unknown thread palette: {palette_id!r}")
        if self._thread_palette != palette_id:
            self._thread_palette = palette_id
            self.thread_palette_changed.emit(palette_id)

    def get_custom_palette_paths(self) -> list[str]:
        return [p for p in self._custom_palette_paths if os.path.isfile(p)]

    def import_custom_palette(self, filepath: str, *, custom_dir: object = None) -> ThreadPalette:
        palette = register_custom_palette(load_gpl_palette(filepath))
        if filepath not in self._custom_palette_paths:
            self._custom_palette_paths.append(filepath)
        self.custom_palettes_changed.emit()
        return palette

    def remove_custom_palette(self, palette_id: str, *, custom_dir: object = None) -> bool:
        if not has_thread_palette(palette_id):
            return False
        palette = get_thread_palette(palette_id)
        if palette.is_builtin:
            return False
        unregister_custom_palette(palette_id)
        if palette.source_path in self._custom_palette_paths:
            self._custom_palette_paths.remove(palette.source_path)
        if self._thread_palette == palette_id:
            self.set_thread_palette(DEFAULT_THREAD_PALETTE_ID)
        self.custom_palettes_changed.emit()
        return True

    def load_custom_palettes(self) -> list[ThreadPalette]:
        loaded: list[ThreadPalette] = []
        for path in self.get_custom_palette_paths():
            loaded.append(register_custom_palette(load_gpl_palette(path)))
        return loaded

    def clear_custom_palettes(self) -> None:
        self._custom_palette_paths.clear()
        clear_custom_palettes()


def _collect_patch_targets(extra_modules: Iterable[object]) -> list[object]:
    targets: list[object] = []
    seen_ids: set[int] = set()
    for name in _PREFERENCE_TARGET_MODULE_NAMES:
        mod = sys.modules.get(name)
        if mod is not None and hasattr(mod, "get_global_preferences") and id(mod) not in seen_ids:
            targets.append(mod)
            seen_ids.add(id(mod))
    for mod in extra_modules:
        if mod is not None and hasattr(mod, "get_global_preferences") and id(mod) not in seen_ids:
            targets.append(mod)
            seen_ids.add(id(mod))
    return targets


@contextmanager
def isolated_preferences(
    prefs: FakePreferences | None = None,
    *,
    extra_modules: Iterable[object] = (),
) -> Iterator[FakePreferences]:
    """Installs an in-memory ``FakePreferences`` across ``preferences`` and loaded modules."""
    target_prefs = FakePreferences() if prefs is None else prefs
    prev_global = getattr(preferences, "_global_preferences", None)
    preferences.set_global_preferences(target_prefs)  # type: ignore[arg-type]
    with ExitStack() as stack:
        for mod in _collect_patch_targets(extra_modules):
            current = mod.get_global_preferences
            kwargs: dict[str, object] = {"return_value": target_prefs}
            if inspect.isfunction(current) and not hasattr(current, "assert_called"):
                kwargs["autospec"] = True
            stack.enter_context(patch.object(mod, "get_global_preferences", **kwargs))
        try:
            yield target_prefs
        finally:
            preferences.set_global_preferences(prev_global)


@contextmanager
def isolated_ini_preferences(
    ini_filename: str = "pixem_test_prefs.ini",
    *,
    extra_modules: Iterable[object] = (),
) -> Iterator[tuple[preferences.Preferences, str]]:
    """Provides an ephemeral real ``Preferences`` backed by a temporary INI file."""
    prev_global = getattr(preferences, "_global_preferences", None)
    with tempfile.TemporaryDirectory() as tmpdir:
        ini_path = os.path.join(tmpdir, ini_filename)
        with patch.object(
            preferences,
            "QSettings",
            autospec=True,
            side_effect=lambda *args, **kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
        ):
            prefs = preferences.Preferences()
        preferences.set_global_preferences(prefs)
        with ExitStack() as stack:
            for mod in _collect_patch_targets(extra_modules):
                current = mod.get_global_preferences
                kwargs: dict[str, object] = {"return_value": prefs}
                if inspect.isfunction(current) and not hasattr(current, "assert_called"):
                    kwargs["autospec"] = True
                stack.enter_context(patch.object(mod, "get_global_preferences", **kwargs))
            try:
                yield prefs, ini_path
            finally:
                preferences.set_global_preferences(prev_global)
