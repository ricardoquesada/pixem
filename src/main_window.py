# Pixem
# Copyright 2024 Ricardo Quesada
"""The main window of the Pixem application.

This module contains the `MainWindow` class, which serves as the primary UI
orchestrator. It sets up menus, toolbars, docks, document tabs, and the
thread-safe slots invoked by the MCP bridge.
"""

import copy
import logging
import math
import os.path
import re
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path as FilePath
from types import MappingProxyType
from typing import TYPE_CHECKING, override

from coloraide import Color
from PySide6.QtCore import (
    QEvent,
    QMimeData,
    QObject,
    QPoint,
    QPointF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QBrush,
    QCloseEvent,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QGuiApplication,
    QIcon,
    QImage,
    QKeyEvent,
    QKeySequence,
    QPalette,
    QPixmap,
    QUndoGroup,
    QUndoStack,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDockWidget,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMenuBar,
    QMessageBox,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QStatusBar,
    QStyle,
    QTabWidget,
    QToolBar,
    QToolButton,
    QUndoView,
    QVBoxLayout,
    QWidget,
)

from about_dialog import AboutDialog
from canvas import Canvas, ViewMode
from deselectable_list_widget import DeselectableListWidget
from document import Document
from embroidery import (
    DEFAULT_FILL_PARAMS,
    DEFAULT_MIN_JUMP_MM,
    SUPPORTED_FILL_METHODS,
    SUPPORTED_MACHINE_FORMATS,
    EmbroideryExporter,
    EmbroideryExportError,
    StitchPlan,
)
from embroidery.exporter import (
    SUPPORTED_EXTENSIONS,
    VALID_ORIGIN_MODES,
    _validate_output_path,
)
from embroidery.model import collect_stitch_plan_warnings
from embroidery_export_dialog import EmbroideryExportOptionsDialog
from font_dialog import FontDialog
from image_parser import ImageParser
from image_utils import (
    create_icon_from_svg,
    create_toolbar_glyph_icon,
    qimage_to_base64_string,
)
from layer import (
    EMBROIDERY_FLOAT_BOUNDS,
    EMBROIDERY_INT_BOUNDS,
    EmbroideryParameters,
    ImageLayer,
    Layer,
    LayerAlign,
    LayerProperties,
    TextLayer,
)
from mcp_server import McpBridge
from partition import Partition
from partition_dialog import PartitionDialog
from path_finder import PathFinder
from pixel_editor_dialog import PixelEditorDialog
from preference_dialog import PreferenceDialog
from preferences import get_global_preferences
from qt_gc_guard import MainThreadGcScheduler, dispose_dialog
from report_dialog import EmbroideryReportDialog
from shape import Path, Point, Rect
from shortcuts_dialog import ShortcutsDialog
from state import State
from state_properties import StateProperties, StatePropertyFlags
from stitch_inspector import StitchInspectionResult
from welcome_widget import WelcomeWidget, format_recent_file_entries

if TYPE_CHECKING:
    from mcp_server import McpServerThread

logger = logging.getLogger(__name__)

ICON_SIZE = 22
_FILTER_EXTENSION_RE = re.compile(r"\*\.([a-z0-9]+)")

ZOOM_STATUS_PRESETS: tuple[float, ...] = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 12.0)
DROPPABLE_PROJECT_EXTENSIONS: frozenset[str] = frozenset({".pixemproj"})
DROPPABLE_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif"}
)

ALLOWED_EMBROIDERY_PARAM_KEYS: frozenset[str] = frozenset(
    {
        "pull_compensation_mm",
        "max_stitch_length_mm",
        "fill_method",
        "odd_pixel_angle_degrees",
        "even_pixel_angle_degrees",
        "min_jump_stitch_length_mm",
        "fill_underlay",
        "row_spacing_mm",
        "cross_stitch_passes",
    }
)

VALID_PIXEL_ASPECT_RATIO_MODES: frozenset[str] = frozenset(
    {"Square", "VGA / NTSC", "PAL-N", "Freeform"}
)
_PIXEL_ASPECT_RATIOS: Mapping[str, float] = MappingProxyType(
    {"Square": 1.0, "VGA / NTSC": 1.2, "PAL-N": 0.83}
)


def _is_finite_number(value: object) -> bool:
    """Return True if ``value`` is a finite int or float and not a ``bool``.

    Args:
        value: Arbitrary JSON-decoded value from an MCP payload.

    Returns:
        ``True`` for finite numbers; ``False`` for booleans, ``NaN``, ``inf``, or non-numbers.
    """
    # Exclude bool explicitly because Python defines bool as a subclass of int.
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_strict_int(value: object) -> bool:
    """Return True if ``value`` is an integer and not a ``bool``."""
    return isinstance(value, int) and not isinstance(value, bool)


def _default_image_layer_name(filename: str, fallback_index: int) -> str:
    """Build a default layer name from an imported image filename.

    Args:
        filename: Source filesystem path of the imported image.
        fallback_index: 1-based fallback index when the filename stem is empty.

    Returns:
        Stripped filename stem when non-empty, otherwise ``ImageLayer <index>``.
    """
    stem = FilePath(filename).stem.strip()
    return stem if stem else f"ImageLayer {fallback_index}"


def _default_text_layer_name(text: str, fallback_index: int, max_len: int = 24) -> str:
    """Build a concise default layer name from text layer contents.

    Args:
        text: Raw text entered for the layer.
        fallback_index: 1-based fallback index when the collapsed text is empty.
        max_len: Maximum length before truncating with a trailing ellipsis.

    Returns:
        Whitespace-collapsed text (truncated with ``…`` if longer than ``max_len``),
        or ``TextLayer <index>`` when blank.
    """
    collapsed = " ".join(text.split())
    if not collapsed:
        return f"TextLayer {fallback_index}"
    if len(collapsed) > max_len:
        return f"{collapsed[: max(0, max_len - 1)].rstrip()}…"
    return collapsed


def _parse_partition_color_rgb(color_str: str | None) -> int:
    """Parse a partition hex color string into a 24-bit RGB int, or ``-1`` if invalid."""
    if not color_str:
        return -1
    qc = QColor(color_str)
    if not qc.isValid():
        return -1
    return qc.rgb() & 0xFFFFFF


def _format_partition_label(partition: Partition) -> str:
    """Formats a partition list label with pixel and connecting path counts."""
    px_count = partition.pixel_count
    path_count = sum(1 for shape in partition.route if isinstance(shape, Path))
    base = partition.name or (partition.color.upper() if partition.color else "Partition")
    if path_count > 0:
        path_word = "path" if path_count == 1 else "paths"
        return f"{base} · {px_count} px, {path_count} {path_word}"
    return f"{base} · {px_count} px"


def _format_partition_tooltip(partition: Partition) -> str:
    """Formats a multi-line tooltip summarizing partition color, pixels, and paths."""
    px_count = partition.pixel_count
    path_count = sum(1 for shape in partition.route if isinstance(shape, Path))
    color_hex = partition.color.upper() if partition.color else "None"
    title = partition.name or color_hex
    return (
        f"{title}\n"
        f"Color: {color_hex}\n"
        f"Pixels: {px_count}\n"
        f"Connecting paths: {path_count}"
    )


def _create_partition_list_item(partition_key: str, partition: Partition) -> QListWidgetItem:
    """Builds a partition ``QListWidgetItem`` with swatch icon, label, and tooltip."""
    item = QListWidgetItem(_format_partition_label(partition))
    item.setData(Qt.ItemDataRole.UserRole, partition_key)
    pixmap = QPixmap(16, 16)
    if partition.color:
        pixmap.fill(QColor(partition.color))
    else:
        pixmap.fill(Qt.GlobalColor.transparent)
    item.setIcon(QIcon(pixmap))
    item.setToolTip(_format_partition_tooltip(partition))
    return item


def _compute_covered_colors(
    layer: Layer, partition_uuid: str | None, partition: Partition
) -> frozenset[int]:
    """Collect 24-bit RGB colors of later-stitched partitions in ``layer``.

    Restricts ``covered_colors`` to later partitions in the same layer (since other
    layers use independent transforms and pixel grids) and excludes the target
    partition's own color so split same-color sibling partitions are not treated as
    contrasting future cover.
    """
    current_color_int = _parse_partition_color_rgb(partition.color)
    later_colors: set[int] = set()
    seen_target = False

    for part_uuid, part in layer.partitions.items():
        if not seen_target:
            if part_uuid == partition_uuid or part is partition:
                seen_target = True
            continue
        part_color_int = _parse_partition_color_rgb(part.color)
        if part_color_int != -1:
            later_colors.add(part_color_int)

    if current_color_int != -1:
        later_colors.discard(current_color_int)

    return frozenset(later_colors)


def _validate_embroidery_param_updates(
    current: EmbroideryParameters, updates: dict
) -> EmbroideryParameters:
    """Validate and merge allow-listed MCP embroidery parameter overrides.

    Rejects unknown keys, booleans masquerading as ints, non-finite floats,
    unsupported fill methods, and out-of-range values before copying ``current``.

    Args:
        current: Existing layer embroidery configuration.
        updates: Non-empty partial dictionary of parameter overrides.

    Returns:
        New ``EmbroideryParameters`` instance with validated updates applied.

    Raises:
        ValueError: If ``updates`` is invalid, empty, has unknown keys, or fails range checks.
    """
    if not isinstance(updates, dict) or not updates:
        raise ValueError("At least one embroidery parameter update must be provided.")

    unknown_keys = sorted(set(updates.keys()) - ALLOWED_EMBROIDERY_PARAM_KEYS)
    if unknown_keys:
        raise ValueError(f"Unsupported embroidery parameter key(s): {', '.join(unknown_keys)}")

    new_params = copy.deepcopy(current)

    for key, (lo, hi) in EMBROIDERY_FLOAT_BOUNDS.items():
        if key in updates:
            val = updates[key]
            if not _is_finite_number(val) or not (lo <= float(val) <= hi):
                raise ValueError(f"{key} must be a finite number in [{lo}, {hi}]")
            setattr(new_params, key, float(val))

    for key, (lo, hi) in EMBROIDERY_INT_BOUNDS.items():
        if key in updates:
            val = updates[key]
            if not _is_strict_int(val) or not (lo <= val <= hi):
                raise ValueError(f"{key} must be an integer in [{lo}, {hi}]")
            setattr(new_params, key, val)

    if "fill_method" in updates:
        val = updates["fill_method"]
        if not isinstance(val, str) or val not in SUPPORTED_FILL_METHODS:
            raise ValueError(f"fill_method must be one of {sorted(SUPPORTED_FILL_METHODS)}")
        new_params.fill_method = val

    if "fill_underlay" in updates:
        val = updates["fill_underlay"]
        if not isinstance(val, bool):
            raise ValueError("fill_underlay must be a boolean")
        new_params.fill_underlay = val

    return new_params


@contextmanager
def block_signals(objs: QObject | Iterable[QObject]) -> Iterator[None]:
    """Context manager that temporarily blocks Qt signals on one or more QObjects.

    Args:
        objs: Single `QObject` or iterable of `QObject` instances to mute.
    """
    try:
        if isinstance(objs, Iterable):
            for obj in objs:
                obj.blockSignals(True)
        else:
            objs.blockSignals(True)
        yield
    finally:
        if isinstance(objs, Iterable):
            for obj in objs:
                obj.blockSignals(False)
        else:
            objs.blockSignals(False)


class MainWindow(QMainWindow):
    """Primary application window coordinating UI docks, document tabs, and MCP actions."""

    def __init__(self, filename: str | None = None):
        """Initializes the instance.

        Args:
            filename: Optional project or image path to open immediately on startup.
        """
        super().__init__()

        self._undo_group = QUndoGroup(self)
        self._connected_doc: Document | None = None
        self._active_workers: set[ParseImageWorker] = set()
        self._last_stack_indexes: dict[QUndoStack, int] = {}
        self._mcp_bridge: McpBridge | None = None
        self._mcp_server_thread: McpServerThread | None = None
        self._welcome_widget: WelcomeWidget | None = None
        self._hovered_stitch_info: StitchInspectionResult | None = None
        self._last_cursor_coords: tuple[float | None, float | None, int | None, int | None] = (
            None,
            None,
            None,
            None,
        )
        # Pause cyclic GC off-thread sweeps while MainWindow owns native Qt windows.
        self._gc_scheduler = MainThreadGcScheduler(self)
        self._setup_ui()

        self._save_default_settings()
        self._load_settings()

        if filename:
            self.open_file(filename)
        elif get_global_preferences().get_open_file_on_startup():
            self._restore_startup_files()

        self._update_window_title()

    def _restore_startup_files(self) -> None:
        prefs = get_global_preferences()
        for file_path in prefs.get_open_files():
            if os.path.exists(file_path):
                self._open_filename(file_path)

        active_file = prefs.get_active_file()
        if not active_file:
            return
        for i in range(self._tab_widget.count()):
            doc = self._tab_widget.widget(i)
            if isinstance(doc, Document) and doc.state.project_filename == active_file:
                self._tab_widget.setCurrentIndex(i)
                break

    def _setup_ui(self) -> None:
        self.setAcceptDrops(True)
        self._setup_menu()
        self._setup_toolbar()
        self._setup_central_widget()
        self._setup_simulator_shuttle_shortcuts()

        self._setup_layers_dock()
        self._setup_partitions_dock()
        self._setup_property_dock()
        self._setup_embroidery_params_dock()
        self._setup_undo_dock()

        # Insert dock toggle actions once all docks exist.
        self._view_menu.insertActions(
            self._show_hoop_separator_action,
            [
                self._layers_dock.toggleViewAction(),
                self._partitions_dock.toggleViewAction(),
                self._property_dock.toggleViewAction(),
                self._embroidery_params_dock.toggleViewAction(),
                self._undo_dock.toggleViewAction(),
            ],
        )

        self._setup_statusbar()
        self._update_qactions()

    def _setup_menu(self) -> None:
        menu_bar = self.menuBar()
        self._setup_file_menu(menu_bar)
        self._setup_edit_menu(menu_bar)
        self._setup_view_menu(menu_bar)
        self._setup_layer_menu(menu_bar)
        self._setup_partition_menu(menu_bar)
        self._setup_help_menu(menu_bar)

    def _setup_file_menu(self, menu_bar: QMenuBar) -> None:
        file_menu = QMenu(self.tr("&File"), self)
        menu_bar.addMenu(file_menu)

        self._new_action = QAction(QIcon.fromTheme("document-new"), self.tr("New Project"), self)
        self._new_action.setShortcut(QKeySequence("Ctrl+N"))
        self._new_action.triggered.connect(self._on_new_project)
        file_menu.addAction(self._new_action)

        self._open_action = QAction(
            QIcon.fromTheme("document-open"), self.tr("Open Image or Project"), self
        )
        self._open_action.setShortcut(QKeySequence("Ctrl+O"))
        self._open_action.triggered.connect(self._on_file_open)
        file_menu.addAction(self._open_action)

        self._recent_menu = QMenu(self.tr("Recent Files"), file_menu)
        file_menu.addMenu(self._recent_menu)
        self._populate_recent_menu()

        self._close_action = QAction(
            QIcon.fromTheme("window-close"), self.tr("Close Project"), self
        )
        self._close_action.setShortcut(QKeySequence("Ctrl+W"))
        self._close_action.triggered.connect(self._on_close_project)
        file_menu.addAction(self._close_action)

        file_menu.addSeparator()

        self._save_action = QAction(QIcon.fromTheme("document-save"), self.tr("Save Project"), self)
        self._save_action.setShortcut(QKeySequence("Ctrl+S"))
        self._save_action.triggered.connect(self._on_save_project)
        file_menu.addAction(self._save_action)

        self._save_as_action = QAction(
            QIcon.fromTheme("document-save-as"), self.tr("Save Project As..."), self
        )
        self._save_as_action.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self._save_as_action.triggered.connect(self._on_save_project_as)
        file_menu.addAction(self._save_as_action)

        file_menu.addSeparator()

        self._export_action = QAction(
            create_toolbar_glyph_icon("export"), self.tr("Export Embroidery..."), self
        )
        self._export_action.setShortcut(QKeySequence("Ctrl+E"))
        self._export_action.setToolTip(self.tr("Export Embroidery... (Ctrl+E)"))
        self._export_action.triggered.connect(self._on_export_embroidery)
        file_menu.addAction(self._export_action)

        self._export_as_action = QAction(self.tr("Export Embroidery As..."), self)
        self._export_as_action.setShortcut(QKeySequence("Ctrl+Shift+E"))
        self._export_as_action.triggered.connect(self._on_export_embroidery_as)
        file_menu.addAction(self._export_as_action)

        self._export_to_png_as_action = QAction(self.tr("Export to PNG As..."), self)
        self._export_to_png_as_action.triggered.connect(self._on_export_to_png_as)
        file_menu.addAction(self._export_to_png_as_action)

        print_icon = create_icon_from_svg(
            ":/icons/svg/actions/document-print-symbolic.svg"
        ) or QIcon.fromTheme("document-print")
        self._print_report_action = QAction(print_icon, self.tr("Print / Report..."), self)
        self._print_report_action.setShortcut(QKeySequence.StandardKey.Print)
        self._print_report_action.triggered.connect(self._on_print_report)
        file_menu.addAction(self._print_report_action)

        # TEMPORARY: keep legacy Ink/Stitch SVG export available during transition.
        self._export_legacy_svg_action = QAction(
            self.tr("Export Legacy Ink/Stitch SVG (Temporary)..."), self
        )
        self._export_legacy_svg_action.triggered.connect(self._on_export_legacy_svg)
        file_menu.addAction(self._export_legacy_svg_action)

        file_menu.addSeparator()

        self._exit_action = QAction(QIcon.fromTheme("application-exit"), self.tr("Exit"), self)
        self._exit_action.setShortcut(QKeySequence("Ctrl+Q"))
        self._exit_action.triggered.connect(self._on_exit_application)
        file_menu.addAction(self._exit_action)

    def _setup_edit_menu(self, menu_bar: QMenuBar) -> None:
        edit_menu = QMenu(self.tr("&Edit"), self)
        menu_bar.addMenu(edit_menu)

        self._undo_action = self._undo_group.createUndoAction(self, self.tr("&Undo"))
        self._undo_action.setShortcut("Ctrl+Z")
        self._undo_action.setIcon(QIcon.fromTheme("edit-undo"))
        edit_menu.addAction(self._undo_action)

        self._redo_action = self._undo_group.createRedoAction(self, self.tr("&Redo"))
        self._redo_action.setShortcut("Ctrl+Shift+Z")
        self._redo_action.setIcon(QIcon.fromTheme("edit-redo"))
        edit_menu.addAction(self._redo_action)

        edit_menu.addSeparator()

        select_icon = create_icon_from_svg(":/icons/svg/actions/object-select-symbolic.svg")
        self._canvas_mode_move_action = QAction(select_icon, self.tr("Select Mode"), self)
        self._canvas_mode_move_action.setCheckable(True)
        self._canvas_mode_move_action.setChecked(True)
        self._canvas_mode_move_action.triggered.connect(self._on_canvas_mode_move)
        edit_menu.addAction(self._canvas_mode_move_action)

        draw_icon = create_icon_from_svg(":/icons/svg/actions/draw-freehand-symbolic.svg")
        self._edit_layer_pixels_action = QAction(draw_icon, self.tr("Edit Layer Pixels"), self)
        self._edit_layer_pixels_action.triggered.connect(self._on_edit_layer_pixels)

        edit_menu.addSeparator()

        self._preferences_action = QAction(
            QIcon.fromTheme("preferences-system"), self.tr("&Preferences"), self
        )
        self._preferences_action.triggered.connect(self._on_preferences)
        edit_menu.addAction(self._preferences_action)

        self._document_properties_action = QAction(
            QIcon.fromTheme("document-properties"), self.tr("&Document Properties"), self
        )
        self._document_properties_action.setShortcut(QKeySequence("Ctrl+Shift+D"))
        self._document_properties_action.triggered.connect(self._on_document_properties)
        edit_menu.addAction(self._document_properties_action)

    def _setup_view_menu(self, menu_bar: QMenuBar) -> None:
        self._view_menu = QMenu(self.tr("&View"), self)
        menu_bar.addMenu(self._view_menu)

        self._zoom_in_action = QAction(QIcon.fromTheme("zoom-in"), self.tr("Zoom In"), self)
        self._zoom_in_action.setShortcut(QKeySequence.StandardKey.ZoomIn)
        self._zoom_in_action.triggered.connect(self._on_zoom_in)
        self._view_menu.addAction(self._zoom_in_action)

        self._zoom_out_action = QAction(QIcon.fromTheme("zoom-out"), self.tr("Zoom Out"), self)
        self._zoom_out_action.setShortcut(QKeySequence.StandardKey.ZoomOut)
        self._zoom_out_action.triggered.connect(self._on_zoom_out)
        self._view_menu.addAction(self._zoom_out_action)

        self._zoom_reset_action = QAction(
            QIcon.fromTheme("zoom-original"), self.tr("Reset Zoom (1:1)"), self
        )
        self._zoom_reset_action.setShortcut(QKeySequence("Ctrl+0"))
        self._zoom_reset_action.triggered.connect(self._on_zoom_reset)
        self._view_menu.addAction(self._zoom_reset_action)

        self._zoom_fit_action = QAction(
            QIcon.fromTheme("zoom-fit-best"), self.tr("Zoom to Fit"), self
        )
        self._zoom_fit_action.setShortcut(QKeySequence("Ctrl+9"))
        self._zoom_fit_action.triggered.connect(self._on_zoom_fit)
        self._view_menu.addAction(self._zoom_fit_action)

        self._view_menu.addSeparator()

        self._view_mode_action_group = QActionGroup(self)
        self._view_mode_action_group.setExclusive(True)

        self._pixel_view_action = QAction(
            create_toolbar_glyph_icon("pixel_view"), self.tr("Pixel View"), self
        )
        self._pixel_view_action.setCheckable(True)
        self._pixel_view_action.setChecked(True)
        self._pixel_view_action.setData(ViewMode.PIXEL)
        self._pixel_view_action.setShortcut(QKeySequence("Ctrl+1"))
        self._pixel_view_action.setToolTip(self.tr("Pixel View (Ctrl+1)"))
        self._view_mode_action_group.addAction(self._pixel_view_action)
        self._view_menu.addAction(self._pixel_view_action)

        self._realistic_stitch_view_action = QAction(
            create_toolbar_glyph_icon("realistic_stitch"),
            self.tr("Realistic Stitch View"),
            self,
        )
        self._realistic_stitch_view_action.setCheckable(True)
        self._realistic_stitch_view_action.setData(ViewMode.REALISTIC_STITCH)
        self._realistic_stitch_view_action.setShortcut(QKeySequence("Ctrl+2"))
        self._realistic_stitch_view_action.setToolTip(self.tr("Realistic Stitch View (Ctrl+2)"))
        self._view_mode_action_group.addAction(self._realistic_stitch_view_action)
        self._view_menu.addAction(self._realistic_stitch_view_action)

        self._technical_stitch_view_action = QAction(
            create_toolbar_glyph_icon("technical_stitch"),
            self.tr("Technical Stitch View"),
            self,
        )
        self._technical_stitch_view_action.setCheckable(True)
        self._technical_stitch_view_action.setData(ViewMode.TECHNICAL_STITCH)
        self._technical_stitch_view_action.setShortcut(QKeySequence("Ctrl+3"))
        self._technical_stitch_view_action.setToolTip(self.tr("Technical Stitch View (Ctrl+3)"))
        self._view_mode_action_group.addAction(self._technical_stitch_view_action)
        self._view_menu.addAction(self._technical_stitch_view_action)

        self._view_mode_action_group.triggered.connect(self._on_view_mode_action_triggered)

        self._view_menu.addSeparator()

        self._show_jump_stitches_action = QAction(
            create_toolbar_glyph_icon("jump_stitches"), self.tr("Show Jump Stitches"), self
        )
        self._show_jump_stitches_action.setCheckable(True)
        self._show_jump_stitches_action.setChecked(True)
        self._show_jump_stitches_action.setShortcut(QKeySequence("Ctrl+J"))
        self._show_jump_stitches_action.setToolTip(self.tr("Show Jump Stitches (Ctrl+J)"))
        self._show_jump_stitches_action.triggered.connect(self._on_toggle_show_jump_stitches)
        self._view_menu.addAction(self._show_jump_stitches_action)

        self._show_pixel_underlay_action = QAction(self.tr("Show Faint Pixel Underlay"), self)
        self._show_pixel_underlay_action.setCheckable(True)
        self._show_pixel_underlay_action.setChecked(False)
        self._show_pixel_underlay_action.setShortcut(QKeySequence("Ctrl+U"))
        self._show_pixel_underlay_action.triggered.connect(self._on_toggle_show_pixel_underlay)
        self._view_menu.addAction(self._show_pixel_underlay_action)

        self._show_stitch_player_action = QAction(
            create_toolbar_glyph_icon("stitch_player"), self.tr("Show Stitch Simulator"), self
        )
        self._show_stitch_player_action.setCheckable(True)
        self._show_stitch_player_action.setChecked(False)
        self._show_stitch_player_action.setShortcut(QKeySequence("Ctrl+Shift+P"))
        self._show_stitch_player_action.setToolTip(self.tr("Show Stitch Simulator (Ctrl+Shift+P)"))
        self._show_stitch_player_action.triggered.connect(self._on_toggle_stitch_player)
        self._view_menu.addAction(self._show_stitch_player_action)

        # Bound to K globally so Space stays free for Canvas panning.
        self._play_pause_stitch_action = QAction(self.tr("Play / Pause Stitch Simulation"), self)
        self._play_pause_stitch_action.setShortcut(QKeySequence("K"))
        self._play_pause_stitch_action.triggered.connect(self._on_play_pause_stitch)
        self._view_menu.addAction(self._play_pause_stitch_action)

        self._view_menu.addSeparator()
        self._show_hoop_separator_action = self._view_menu.addSeparator()

        prefs = get_global_preferences()
        self._show_hoop_action = QAction(self.tr("&Show hoop size"), self)
        self._show_hoop_action.setCheckable(True)
        self._show_hoop_action.triggered.connect(
            lambda: self._on_show_hoop_size(self._show_hoop_action)
        )
        self._view_menu.addAction(self._show_hoop_action)
        self._show_hoop_action.setChecked(prefs.get_hoop_visible())
        prefs.hoop_visible_changed.connect(self._on_pref_hoop_visible_changed)

        self._show_grid_action = QAction(QIcon.fromTheme("view-grid"), self.tr("Show &Grid"), self)
        self._show_grid_action.setCheckable(True)
        self._show_grid_action.setShortcut(QKeySequence("Ctrl+G"))
        self._show_grid_action.triggered.connect(self._on_show_grid)
        self._view_menu.addAction(self._show_grid_action)
        self._show_grid_action.setChecked(prefs.get_grid_visible())

        self._show_rulers_action = QAction(self.tr("Show &Rulers"), self)
        self._show_rulers_action.setCheckable(True)
        self._show_rulers_action.setShortcut(QKeySequence("Ctrl+R"))
        self._show_rulers_action.triggered.connect(self._on_show_rulers)
        self._view_menu.addAction(self._show_rulers_action)
        self._show_rulers_action.setChecked(
            bool(getattr(prefs, "get_rulers_visible", lambda: True)())
        )
        if hasattr(prefs, "rulers_visible_changed"):
            prefs.rulers_visible_changed.connect(self._show_rulers_action.setChecked)

        snapping_menu = QMenu(self.tr("Snapping"), self)
        self._view_menu.addMenu(snapping_menu)

        self._snap_to_grid_action = QAction(self.tr("Snap to Grid"), self)
        self._snap_to_grid_action.setCheckable(True)
        self._snap_to_grid_action.triggered.connect(self._on_snap_to_grid)
        snapping_menu.addAction(self._snap_to_grid_action)
        self._snap_to_grid_action.setChecked(prefs.get_snap_to_grid())

        self._snap_to_hoop_action = QAction(self.tr("Snap to Hoop"), self)
        self._snap_to_hoop_action.setCheckable(True)
        self._snap_to_hoop_action.triggered.connect(self._on_snap_to_hoop)
        snapping_menu.addAction(self._snap_to_hoop_action)
        self._snap_to_hoop_action.setChecked(prefs.get_snap_to_hoop())

        self._snap_to_layers_action = QAction(self.tr("Snap to Layers"), self)
        self._snap_to_layers_action.setCheckable(True)
        self._snap_to_layers_action.triggered.connect(self._on_snap_to_layers)
        snapping_menu.addAction(self._snap_to_layers_action)
        self._snap_to_layers_action.setChecked(prefs.get_snap_to_layers())

        prefs.grid_visible_changed.connect(self._show_grid_action.setChecked)
        prefs.snap_to_grid_changed.connect(self._snap_to_grid_action.setChecked)
        prefs.snap_to_hoop_changed.connect(self._snap_to_hoop_action.setChecked)
        prefs.snap_to_layers_changed.connect(self._snap_to_layers_action.setChecked)

        self._view_menu.addSeparator()

        self._reset_layout_action = QAction(self.tr("Reset Layout"), self)
        self._reset_layout_action.triggered.connect(self._on_reset_layout)
        self._view_menu.addAction(self._reset_layout_action)

    def _setup_layer_menu(self, menu_bar: QMenuBar) -> None:
        layer_menu = QMenu(self.tr("&Layer"), self)
        menu_bar.addMenu(layer_menu)

        self._add_image_layer_action = QAction(
            QIcon.fromTheme("insert-image"), self.tr("Add Image Layer"), self
        )
        self._add_image_layer_action.setShortcut(QKeySequence("Ctrl+I"))
        self._add_image_layer_action.triggered.connect(self._on_layer_add_image)
        layer_menu.addAction(self._add_image_layer_action)

        self._add_text_layer_action = QAction(
            QIcon.fromTheme("insert-text"), self.tr("Add Text Layer"), self
        )
        self._add_text_layer_action.setShortcut(QKeySequence("Ctrl+T"))
        self._add_text_layer_action.triggered.connect(self._on_layer_add_text)
        layer_menu.addAction(self._add_text_layer_action)

        self._duplicate_layer_action = QAction(
            QIcon.fromTheme("edit-copy"), self.tr("Duplicate Layer"), self
        )
        self._duplicate_layer_action.setShortcut(QKeySequence("Ctrl+D"))
        self._duplicate_layer_action.triggered.connect(self._on_layer_duplicate)
        layer_menu.addAction(self._duplicate_layer_action)

        self._delete_layer_action = QAction(
            QIcon.fromTheme("edit-delete"), self.tr("Delete Layer"), self
        )
        self._delete_layer_action.triggered.connect(self._on_layer_delete)
        layer_menu.addAction(self._delete_layer_action)

        layer_menu.addAction(self._edit_layer_pixels_action)

        self._flip_horizontal_action = QAction(self.tr("Flip Horizontal"), self)
        self._flip_horizontal_action.triggered.connect(self._on_layer_flip_horizontal)
        layer_menu.addAction(self._flip_horizontal_action)

        self._flip_vertical_action = QAction(self.tr("Flip Vertical"), self)
        self._flip_vertical_action.triggered.connect(self._on_layer_flip_vertical)
        layer_menu.addAction(self._flip_vertical_action)

        layer_menu.addSeparator()
        aligns = (
            (
                LayerAlign.HORIZONTAL_LEFT,
                self.tr("Align Horizontal Left"),
                "align-horizontal-left-symbolic.svg",
            ),
            (
                LayerAlign.HORIZONTAL_CENTER,
                self.tr("Align Horizontal Center"),
                "align-horizontal-center-symbolic.svg",
            ),
            (
                LayerAlign.HORIZONTAL_RIGHT,
                self.tr("Align Horizontal Right"),
                "align-horizontal-right-symbolic.svg",
            ),
            (
                LayerAlign.VERTICAL_TOP,
                self.tr("Align Vertical Top"),
                "align-vertical-top-symbolic.svg",
            ),
            (
                LayerAlign.VERTICAL_CENTER,
                self.tr("Align Vertical Center"),
                "align-vertical-center-symbolic.svg",
            ),
            (
                LayerAlign.VERTICAL_BOTTOM,
                self.tr("Align Vertical Bottom"),
                "align-vertical-bottom-symbolic.svg",
            ),
        )

        self._align_actions: dict[LayerAlign, QAction] = {}
        for i, (align_mode, label, icon_file) in enumerate(aligns):
            icon = create_icon_from_svg(f":/icons/svg/actions/{icon_file}")
            action = QAction(icon, label, self)
            action.triggered.connect(self._on_layer_align)
            action.setData(align_mode)
            self._align_actions[align_mode] = action
            layer_menu.addAction(action)
            if i == 2:
                layer_menu.addSeparator()

        layer_menu.addSeparator()

        self._fit_to_hoop_action = QAction(self.tr("Fit to Hoop"), self)
        self._fit_to_hoop_action.setShortcut(QKeySequence("Ctrl+Shift+H"))
        self._fit_to_hoop_action.triggered.connect(self._on_layer_fit_to_hoop)
        layer_menu.addAction(self._fit_to_hoop_action)

    def _setup_partition_menu(self, menu_bar: QMenuBar) -> None:
        partition_menu = QMenu(self.tr("&Partition"), self)
        menu_bar.addMenu(partition_menu)

        self._edit_partition_action = QAction(
            create_toolbar_glyph_icon("edit_partition"), self.tr("Edit Partition"), self
        )
        # Reassign from Ctrl+P so QKeySequence.StandardKey.Print stays unambiguous.
        self._edit_partition_action.setShortcut(QKeySequence("Ctrl+Alt+P"))
        self._edit_partition_action.setToolTip(self.tr("Edit Partition (Ctrl+Alt+P)"))
        self._edit_partition_action.triggered.connect(self._on_partition_edit)
        partition_menu.addAction(self._edit_partition_action)

        self._change_partition_color_action = QAction(
            create_toolbar_glyph_icon("change_color"), self.tr("Change Color..."), self
        )
        self._change_partition_color_action.setToolTip(
            self.tr("Change Partition Color (Preserves Stitch Route)")
        )
        self._change_partition_color_action.triggered.connect(self._on_partition_change_color)
        partition_menu.addAction(self._change_partition_color_action)

        self._optimize_all_partitions_action = QAction(
            create_icon_from_svg(":/icons/svg/actions/simplify-symbolic.svg"),
            self.tr("Optimize All Partitions"),
            self,
        )
        self._optimize_all_partitions_action.setShortcut(QKeySequence("Ctrl+Shift+O"))
        self._optimize_all_partitions_action.setToolTip(
            self.tr(
                "Optimize stitch routes for all partitions in the selected layer (Ctrl+Shift+O)"
            )
        )
        self._optimize_all_partitions_action.triggered.connect(self._on_partition_optimize_all)
        partition_menu.addAction(self._optimize_all_partitions_action)

        self._reorder_partitions_action = QAction(
            create_toolbar_glyph_icon("reorder"), self.tr("Reorder Partitions"), self
        )
        self._reorder_partitions_action.setToolTip(self.tr("Reorder Partitions"))
        self._reorder_partitions_action.triggered.connect(self._on_partition_reorder)
        partition_menu.addAction(self._reorder_partitions_action)

        self._delete_partition_action = QAction(
            create_toolbar_glyph_icon("delete"), self.tr("Delete Partition"), self
        )
        self._delete_partition_action.setToolTip(self.tr("Delete Partition"))
        self._delete_partition_action.triggered.connect(self._on_partition_delete)
        partition_menu.addAction(self._delete_partition_action)

    def _setup_help_menu(self, menu_bar: QMenuBar) -> None:
        help_menu = QMenu(self.tr("&Help"), self)
        menu_bar.addMenu(help_menu)

        self._shortcuts_action = QAction(self.tr("Keyboard Shortcuts..."), self)
        self._shortcuts_action.setShortcut(QKeySequence("F1"))
        self._shortcuts_action.triggered.connect(self._on_show_shortcuts_dialog)
        help_menu.addAction(self._shortcuts_action)

        self.about_action = QAction(self.tr("About"), self)
        self.about_action.triggered.connect(self._on_show_about_dialog)
        help_menu.addAction(self.about_action)

    def _setup_toolbar(self) -> None:
        self._toolbar = QToolBar(self.tr("Tools"))
        self._toolbar.setObjectName("main_window_toolbar")
        self._toolbar.setIconSize(QSize(16, 16))
        self.addToolBar(self._toolbar)

        self._toolbar.addAction(self._open_action)
        self._toolbar.addAction(self._save_action)
        self._toolbar.addAction(self._export_action)
        self._toolbar.addAction(self._print_report_action)
        self._toolbar.addSeparator()

        self._toolbar.addAction(self._add_image_layer_action)
        self._toolbar.addAction(self._add_text_layer_action)
        self._toolbar.addSeparator()

        self._toolbar.addAction(self._edit_layer_pixels_action)
        self._toolbar.addSeparator()

        for i, action in enumerate(self._align_actions.values()):
            self._toolbar.addAction(action)
            if i == 2:
                self._toolbar.addSeparator()

        self._toolbar.addSeparator()
        self._toolbar.addAction(self._undo_action)
        self._toolbar.addAction(self._redo_action)
        self._toolbar.addSeparator()

        self._toolbar.addAction(self._zoom_in_action)
        self._toolbar.addAction(self._zoom_out_action)
        self._toolbar.addAction(self._zoom_fit_action)
        self._toolbar.addSeparator()
        self._toolbar.addAction(self._show_grid_action)
        self._toolbar.addSeparator()
        self._toolbar.addAction(self._pixel_view_action)
        self._toolbar.addAction(self._realistic_stitch_view_action)
        self._toolbar.addAction(self._technical_stitch_view_action)
        self._toolbar.addSeparator()
        self._toolbar.addAction(self._show_jump_stitches_action)
        self._toolbar.addAction(self._show_stitch_player_action)

    def _setup_central_widget(self) -> None:
        self._central_stack = QStackedWidget(self)
        self._welcome_widget = WelcomeWidget(self)
        self._welcome_widget.new_project_requested.connect(self._on_new_project)
        self._welcome_widget.open_file_requested.connect(self._on_file_open)
        self._welcome_widget.recent_file_selected.connect(self._open_filename)

        self._tab_widget = QTabWidget()
        self._tab_widget.setDocumentMode(True)
        self._tab_widget.setTabsClosable(True)
        self._tab_widget.setMovable(True)
        self._tab_widget.tabCloseRequested.connect(self._on_tab_close_requested)
        self._tab_widget.currentChanged.connect(self._on_current_document_changed)

        self._central_stack.addWidget(self._welcome_widget)
        self._central_stack.addWidget(self._tab_widget)
        self.setCentralWidget(self._central_stack)

        self._welcome_widget.set_recent_files(get_global_preferences().get_recent_files())
        self._sync_central_stack()

    def _sync_central_stack(self) -> None:
        """Displays document tabs when open, or the welcome view when empty."""
        self._central_stack.setCurrentWidget(
            self._tab_widget if self._tab_widget.count() > 0 else self._welcome_widget
        )

    def _setup_layers_dock(self) -> None:
        self._layer_list = QListWidget()
        self._layer_list.setDragDropMode(QListWidget.InternalMove)
        self._layer_list.model().rowsMoved.connect(self._on_layer_rows_moved)
        self._layer_list.currentItemChanged.connect(self._on_layer_current_item_changed)
        self._layer_list.itemChanged.connect(self._on_layer_list_item_changed)
        self._layer_list.itemDoubleClicked.connect(self._on_layer_item_double_clicked)
        self._layer_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._layer_list.customContextMenuRequested.connect(self._on_layer_list_context_menu)
        self._layer_list.installEventFilter(self)

        self._layers_dock_toolbar = QToolBar(self.tr("Layer Actions"))
        self._layers_dock_toolbar.setObjectName("layers_dock_toolbar")
        self._layers_dock_toolbar.setIconSize(QSize(16, 16))
        self._layers_dock_toolbar.addAction(self._add_image_layer_action)
        self._layers_dock_toolbar.addAction(self._add_text_layer_action)
        self._layers_dock_toolbar.addAction(self._duplicate_layer_action)
        self._layers_dock_toolbar.addAction(self._delete_layer_action)

        layers_container = QWidget()
        layers_layout = QVBoxLayout(layers_container)
        layers_layout.setContentsMargins(0, 0, 0, 0)
        layers_layout.setSpacing(2)
        layers_layout.addWidget(self._layer_list)
        layers_layout.addWidget(self._layers_dock_toolbar)

        self._layers_dock = QDockWidget(self.tr("Layers"), self)
        self._layers_dock.setObjectName("layers_dock")
        self._layers_dock.setWidget(layers_container)
        self.addDockWidget(Qt.RightDockWidgetArea, self._layers_dock)

    def _setup_partitions_dock(self) -> None:
        self._partition_list = DeselectableListWidget()
        self._partition_list.setDragDropMode(QListWidget.InternalMove)
        self._partition_list.model().rowsMoved.connect(self._on_partition_rows_moved)
        self._partition_list.currentItemChanged.connect(self._on_partition_current_item_changed)
        self._partition_list.itemDoubleClicked.connect(self._on_partition_item_double_clicked)
        self._partition_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._partition_list.customContextMenuRequested.connect(
            self._on_partition_list_context_menu
        )
        self._partition_list.installEventFilter(self)

        self._partitions_dock_toolbar = QToolBar(self.tr("Partition Actions"))
        self._partitions_dock_toolbar.setObjectName("partitions_dock_toolbar")
        self._partitions_dock_toolbar.setIconSize(QSize(16, 16))
        self._partitions_dock_toolbar.addAction(self._edit_partition_action)
        self._partitions_dock_toolbar.addAction(self._change_partition_color_action)
        self._partitions_dock_toolbar.addAction(self._optimize_all_partitions_action)
        self._partitions_dock_toolbar.addAction(self._reorder_partitions_action)
        self._partitions_dock_toolbar.addAction(self._delete_partition_action)

        partitions_container = QWidget()
        partitions_layout = QVBoxLayout(partitions_container)
        partitions_layout.setContentsMargins(0, 0, 0, 0)
        partitions_layout.setSpacing(2)
        partitions_layout.addWidget(self._partition_list)
        partitions_layout.addWidget(self._partitions_dock_toolbar)

        self._partitions_dock = QDockWidget(self.tr("Partitions"), self)
        self._partitions_dock.setObjectName("partitions_dock")
        self._partitions_dock.setWidget(partitions_container)
        self.addDockWidget(Qt.RightDockWidgetArea, self._partitions_dock)

    def _setup_property_dock(self) -> None:
        self._property_editor = QWidget()
        self._property_editor.setObjectName("property_widget")
        self._property_editor.setEnabled(False)
        self._property_layout = QFormLayout(self._property_editor)

        self._name_edit = QLineEdit()
        self._name_edit.editingFinished.connect(self._on_update_layer_property)
        self._property_layout.addRow(self.tr("Name:"), self._name_edit)

        self._position_x_spinbox = QDoubleSpinBox()
        self._position_x_spinbox.setRange(-1000.0, 1000.0)
        self._position_x_spinbox.setKeyboardTracking(False)
        self._position_x_spinbox.valueChanged.connect(self._on_update_layer_property)
        self._property_layout.addRow(self.tr("Position X (mm):"), self._position_x_spinbox)

        self._position_y_spinbox = QDoubleSpinBox()
        self._position_y_spinbox.setRange(-1000.0, 1000.0)
        self._position_y_spinbox.setKeyboardTracking(False)
        self._position_y_spinbox.valueChanged.connect(self._on_update_layer_property)
        self._property_layout.addRow(self.tr("Position Y (mm):"), self._position_y_spinbox)

        self._pixel_aspect_ratio_combo = QComboBox()
        self._pixel_aspect_ratio_combo.addItems(["Square", "VGA / NTSC", "PAL-N", "Freeform"])
        self._pixel_aspect_ratio_combo.currentIndexChanged.connect(
            self._on_pixel_aspect_ratio_changed
        )
        self._property_layout.addRow(self.tr("Pixel Aspect Ratio:"), self._pixel_aspect_ratio_combo)

        self._pixel_width_spinbox = QDoubleSpinBox()
        self._pixel_width_spinbox.setMinimum(1.0)
        self._pixel_width_spinbox.setKeyboardTracking(False)
        self._pixel_width_spinbox.valueChanged.connect(self._on_pixel_width_changed)
        self._property_layout.addRow(self.tr("Pixel Width (mm):"), self._pixel_width_spinbox)

        self._pixel_height_spinbox = QDoubleSpinBox()
        self._pixel_height_spinbox.setMinimum(1.0)
        self._pixel_height_spinbox.setKeyboardTracking(False)
        self._pixel_height_spinbox.valueChanged.connect(self._on_update_layer_property)
        self._property_layout.addRow(self.tr("Pixel Height (mm):"), self._pixel_height_spinbox)

        self._layer_width_spinbox = QDoubleSpinBox()
        self._layer_width_spinbox.setDecimals(1)
        self._layer_width_spinbox.setSingleStep(1.0)
        self._layer_width_spinbox.setRange(1.0, 9999.9)
        self._layer_width_spinbox.setKeyboardTracking(False)
        self._layer_width_spinbox.valueChanged.connect(self._on_layer_width_changed)

        self._layer_height_spinbox = QDoubleSpinBox()
        self._layer_height_spinbox.setDecimals(1)
        self._layer_height_spinbox.setSingleStep(1.0)
        self._layer_height_spinbox.setRange(1.0, 9999.9)
        self._layer_height_spinbox.setKeyboardTracking(False)
        self._layer_height_spinbox.valueChanged.connect(self._on_layer_height_changed)

        size_hbox = QHBoxLayout()
        size_hbox.addWidget(self._layer_width_spinbox)
        size_hbox.addWidget(QLabel("×"))
        size_hbox.addWidget(self._layer_height_spinbox)
        self._property_layout.addRow(self.tr("Size (mm):"), size_hbox)

        self._rotation_slider = QSlider(Qt.Horizontal)
        self._rotation_slider.setRange(0, 360)
        self._rotation_slider.setValue(0)
        self._rotation_slider.valueChanged.connect(self._on_update_layer_property)

        self._rotation_spinbox = QSpinBox()
        self._rotation_spinbox.setRange(0, 360)
        self._rotation_spinbox.setValue(0)
        self._rotation_spinbox.setKeyboardTracking(False)
        self._rotation_spinbox.valueChanged.connect(self._rotation_slider.setValue)

        hbox = QHBoxLayout()
        hbox.addWidget(self._rotation_spinbox)
        hbox.addWidget(self._rotation_slider)
        self._property_layout.addRow(self.tr("Rotation:"), hbox)

        self._visible_checkbox = QCheckBox()
        self._visible_checkbox.stateChanged.connect(self._on_update_layer_property)
        self._property_layout.addRow(self.tr("Visible:"), self._visible_checkbox)

        self._opacity_slider = QSlider(Qt.Horizontal)
        self._opacity_slider.setRange(0, 100)
        self._opacity_slider.setValue(100)
        self._opacity_slider.valueChanged.connect(self._on_update_layer_property)

        self._opacity_spinbox = QSpinBox()
        self._opacity_spinbox.setRange(0, 100)
        self._opacity_spinbox.setValue(100)
        self._opacity_spinbox.setSuffix("%")
        self._opacity_spinbox.setKeyboardTracking(False)
        self._opacity_spinbox.valueChanged.connect(self._opacity_slider.setValue)

        opacity_hbox = QHBoxLayout()
        opacity_hbox.addWidget(self._opacity_spinbox)
        opacity_hbox.addWidget(self._opacity_slider)
        self._property_layout.addRow(self.tr("Opacity:"), opacity_hbox)

        self._property_dock = QDockWidget(self.tr("Layer Properties"), self)
        self._property_dock.setObjectName("property_dock")
        self._property_dock.setWidget(self._property_editor)
        self.addDockWidget(Qt.RightDockWidgetArea, self._property_dock)

    def _setup_embroidery_params_dock(self) -> None:
        self._embroidery_params_editor = QWidget()
        self._embroidery_params_editor.setObjectName("embroidery_params_editor")
        self._embroidery_params_editor.setEnabled(False)
        self._embroidery_params_layout = QFormLayout(self._embroidery_params_editor)

        self._pull_compensation_spinbox = QDoubleSpinBox()
        self._embroidery_params_layout.addRow(
            self.tr("Pull Compensation (mm):"), self._pull_compensation_spinbox
        )

        self._max_stitch_length_spinbox = QDoubleSpinBox()
        self._embroidery_params_layout.addRow(
            self.tr("Max Stitch Length (mm):"), self._max_stitch_length_spinbox
        )

        self._min_jump_stitch_length_spinbox = QDoubleSpinBox()
        self._min_jump_stitch_length_spinbox.setSingleStep(0.5)
        self._min_jump_stitch_length_spinbox.setSpecialValueText(
            self.tr("Auto ({:.1f} mm)").format(DEFAULT_MIN_JUMP_MM)
        )
        self._min_jump_stitch_length_spinbox.setToolTip(
            self.tr(
                "Maximum gap (mm) sewn as a trimless jump. Gaps longer than this "
                "add lock stitches and a thread trim. Set to 0.0 to use the default ({:.1f} mm)."
            ).format(DEFAULT_MIN_JUMP_MM)
        )
        self._embroidery_params_layout.addRow(
            self.tr("Min Jump Stitch Length (mm):"), self._min_jump_stitch_length_spinbox
        )

        self._fill_method_combo = QComboBox()
        fill_items = {
            "auto_fill": self.tr("Auto Fill"),
            "circular_fill": self.tr("Circular Fill"),
            "contour_fill": self.tr("Contour Fill"),
            "legacy_fill": self.tr("Legacy Fill"),
            "cross_stitch": self.tr("Cross Stitch (X)"),
        }
        for key, label in fill_items.items():
            self._fill_method_combo.addItem(label, key)
        default_fill_idx = self._fill_method_combo.findData(DEFAULT_FILL_PARAMS.fill_method)
        if default_fill_idx != -1:
            self._fill_method_combo.setCurrentIndex(default_fill_idx)
        self._fill_method_combo.currentIndexChanged.connect(self._on_update_embroidery_property)
        self._fill_method_combo.currentIndexChanged.connect(self._update_embroidery_ui_state)
        self._embroidery_params_layout.addRow(self.tr("Fill Method:"), self._fill_method_combo)

        self._row_spacing_spinbox = QDoubleSpinBox()
        self._row_spacing_spinbox.setSingleStep(0.05)
        self._row_spacing_spinbox.setDecimals(2)
        self._embroidery_params_layout.addRow(
            self.tr("Row Spacing (mm):"), self._row_spacing_spinbox
        )

        self._cross_stitch_passes_spinbox = QSpinBox()
        self._cross_stitch_passes_spinbox.setSingleStep(1)
        self._embroidery_params_layout.addRow(
            self.tr("Cross-Stitch Passes:"), self._cross_stitch_passes_spinbox
        )

        self._odd_angle_spinbox = QSpinBox()
        self._embroidery_params_layout.addRow(
            self.tr("Odd-Pixel Angle (degrees):"), self._odd_angle_spinbox
        )

        self._even_angle_spinbox = QSpinBox()
        self._embroidery_params_layout.addRow(
            self.tr("Even-Pixel Angle (degrees):"), self._even_angle_spinbox
        )

        self._configure_embroidery_spinboxes()

        self._fill_underlay_checkbox = QCheckBox()
        self._fill_underlay_checkbox.setChecked(DEFAULT_FILL_PARAMS.fill_underlay)
        self._fill_underlay_checkbox.stateChanged.connect(self._on_update_embroidery_property)
        self._embroidery_params_layout.addRow(
            self.tr("Fill Underlay:"), self._fill_underlay_checkbox
        )

        self._embroidery_params_dock = QDockWidget(self.tr("Layer Embroidery Properties"), self)
        self._embroidery_params_dock.setObjectName("layer_embroidery_dock")
        self._embroidery_params_dock.setWidget(self._embroidery_params_editor)
        self.addDockWidget(Qt.RightDockWidgetArea, self._embroidery_params_dock)

    def _configure_embroidery_spinboxes(self) -> None:
        for key, spinbox in (
            ("pull_compensation_mm", self._pull_compensation_spinbox),
            ("max_stitch_length_mm", self._max_stitch_length_spinbox),
            ("min_jump_stitch_length_mm", self._min_jump_stitch_length_spinbox),
            ("row_spacing_mm", self._row_spacing_spinbox),
        ):
            lo, hi = EMBROIDERY_FLOAT_BOUNDS[key]
            spinbox.setRange(lo, hi)
            spinbox.setValue(getattr(DEFAULT_FILL_PARAMS, key))
            spinbox.setKeyboardTracking(False)
            spinbox.valueChanged.connect(self._on_update_embroidery_property)

        for key, spinbox in (
            ("cross_stitch_passes", self._cross_stitch_passes_spinbox),
            ("odd_pixel_angle_degrees", self._odd_angle_spinbox),
            ("even_pixel_angle_degrees", self._even_angle_spinbox),
        ):
            lo, hi = EMBROIDERY_INT_BOUNDS[key]
            spinbox.setRange(lo, hi)
            spinbox.setValue(getattr(DEFAULT_FILL_PARAMS, key))
            spinbox.setKeyboardTracking(False)
            spinbox.valueChanged.connect(self._on_update_embroidery_property)

    def _setup_undo_dock(self) -> None:
        self._undo_dock = QDockWidget(self.tr("Undo List"), self)
        self._undo_dock.setObjectName("undo_dock")
        self._undo_dock.setHidden(True)
        self._undo_dock.setFloating(True)
        self._undo_view = QUndoView()
        self._undo_view.setObjectName("undo_view")
        self._undo_dock.setWidget(self._undo_view)
        self.addDockWidget(Qt.RightDockWidgetArea, self._undo_dock)

    def _setup_statusbar(self) -> None:
        self._statusbar = QStatusBar()
        self.setStatusBar(self._statusbar)
        self._stitch_telemetry_label = QLabel()
        self._total_colors_label = QLabel()
        self._total_partitions_label = QLabel()
        self._total_pixels_label = QLabel()
        self._statusbar.addPermanentWidget(self._stitch_telemetry_label)
        self._statusbar.addPermanentWidget(self._total_partitions_label)
        self._statusbar.addPermanentWidget(self._total_colors_label)
        self._statusbar.addPermanentWidget(self._total_pixels_label)

        self._cursor_position_label = QLabel()
        self._statusbar.addWidget(self._cursor_position_label)

        self._zoom_status_button = QToolButton(self)
        self._zoom_status_button.setAutoRaise(True)
        self._zoom_status_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._zoom_status_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self._zoom_status_button.setMinimumWidth(68)
        self._zoom_status_button.setToolTip(self.tr("Canvas Zoom (click for presets)"))

        self._zoom_status_menu = QMenu(self._zoom_status_button)
        self._zoom_status_menu.addAction(self._zoom_fit_action)
        self._zoom_status_menu.addAction(self._zoom_reset_action)
        self._zoom_status_menu.addSeparator()

        self._zoom_preset_actions: list[tuple[float, QAction]] = []
        for factor in ZOOM_STATUS_PRESETS:
            pct = round(factor * 100)
            action = QAction(f"{pct}%", self._zoom_status_menu)
            action.setCheckable(True)
            action.setData(factor)
            action.triggered.connect(self._on_zoom_preset_action_triggered)
            self._zoom_status_menu.addAction(action)
            self._zoom_preset_actions.append((factor, action))

        self._zoom_status_menu.aboutToShow.connect(self._sync_zoom_preset_menu_checks)
        self._zoom_status_button.setMenu(self._zoom_status_menu)
        self._statusbar.addPermanentWidget(self._zoom_status_button)
        self._update_zoom_status_label()

    def _update_statusbar(self) -> None:
        colors: set[str] = set()
        total_partitions = 0
        total_pixels = 0
        if self.state is not None:
            for layer in self.state.layers:
                for partition in layer.partitions.values():
                    total_partitions += 1
                    colors.add(partition.color)
                    total_pixels += partition.pixel_count

        self._total_colors_label.setText(self.tr("Total Colors: {}").format(len(colors)))
        self._total_partitions_label.setText(
            self.tr("Total Partitions: {}").format(total_partitions)
        )
        self._total_pixels_label.setText(self.tr("Total Pixels: {}").format(total_pixels))
        self._update_stitch_telemetry_label()
        self._update_zoom_status_label()

    def _update_zoom_status_label(self) -> None:
        if self.state is None:
            self._zoom_status_button.setText("—")
            self._zoom_status_button.setEnabled(False)
            return
        self._zoom_status_button.setText(f"{round(self.state.zoom_factor * 100)}%")
        self._zoom_status_button.setEnabled(True)

    @Slot()
    def _sync_zoom_preset_menu_checks(self) -> None:
        current = self.state.zoom_factor if self.state is not None else None
        for factor, action in self._zoom_preset_actions:
            checked = current is not None and abs(current - factor) < 0.005
            action.setChecked(checked)

    @Slot()
    def _on_zoom_preset_action_triggered(self) -> None:
        sender = self.sender()
        if isinstance(sender, QAction) and isinstance(sender.data(), (int, float)):
            self._on_zoom_preset_triggered(float(sender.data()))

    def _on_zoom_preset_triggered(self, zoom_factor: float) -> None:
        if self.canvas and self.state:
            self.canvas.set_zoom_factor(zoom_factor)

    def _update_stitch_telemetry_label(self) -> None:
        doc = self.active_document
        if self.state is None or doc is None:
            self._stitch_telemetry_label.setText(self.tr("Stitches: 0"))
            self._stitch_telemetry_label.setStyleSheet("")
            self._stitch_telemetry_label.setToolTip("")
            return

        plan = doc.stitch_cache.plan
        if plan is None:
            text = (
                self.tr("Stitches: Digitizing...")
                if doc.stitch_cache.is_digitizing
                else self.tr("Stitches: 0")
            )
            self._stitch_telemetry_label.setText(text)
            self._stitch_telemetry_label.setStyleSheet("")
            self._stitch_telemetry_label.setToolTip("")
            return

        stats = plan.compute_stats()
        color_stops = stats.color_changes + (1 if stats.total_stitches > 0 else 0)
        if stats.bounds_mm is not None:
            min_x, min_y, max_x, max_y = stats.bounds_mm
            width_mm = max_x - min_x
            height_mm = max_y - min_y
        else:
            width_mm = 0.0
            height_mm = 0.0

        sec = stats.estimated_duration_sec
        if sec <= 0:
            duration_text = "0s"
        elif sec < 60:
            duration_text = f"~{round(sec)}s"
        else:
            duration_text = f"~{max(1, round(sec / 60.0))}m"

        summary = (
            f"Stitches: {stats.total_stitches:,} · "
            f"Trims: {stats.total_trims} · "
            f"Jumps: {stats.total_jumps} · "
            f"Colors: {color_stops} · "
            f"{duration_text} · "
            f"{width_mm:.1f}x{height_mm:.1f}mm"
        )
        if stats.exceeds_hoop:
            hoop_w, hoop_h = plan.hoop_size_mm
            self._stitch_telemetry_label.setText(f"{summary} · Hoop Exceeded")
            self._stitch_telemetry_label.setStyleSheet("color: #b45309; font-weight: bold;")
            self._stitch_telemetry_label.setToolTip(
                self.tr("Design ({:.1f} x {:.1f} mm) exceeds hoop ({:.0f} x {:.0f} mm).").format(
                    width_mm, height_mm, hoop_w, hoop_h
                )
            )
        else:
            self._stitch_telemetry_label.setText(summary)
            self._stitch_telemetry_label.setStyleSheet("")
            self._stitch_telemetry_label.setToolTip("")

    def _populate_recent_menu(self) -> None:
        self._recent_menu.clear()
        self._recent_menu.setToolTipsVisible(True)
        recent_files = get_global_preferences().get_recent_files()
        for label, file_name in format_recent_file_entries(recent_files):
            action = QAction(label, self)
            action.setData(file_name)
            action.setToolTip(file_name)
            action.setStatusTip(file_name)
            action.triggered.connect(self._on_recent_file)
            self._recent_menu.addAction(action)

        self._recent_menu.addSeparator()
        action = QAction(QIcon.fromTheme("edit-clear"), self.tr("Clear Menu"), self)
        action.triggered.connect(self._on_clear_recent_files)
        self._recent_menu.addAction(action)

        self._recent_menu.setEnabled(len(recent_files) > 0)
        if self._welcome_widget is not None:
            self._welcome_widget.set_recent_files(recent_files)

    def _update_qactions(self):
        """Enables or disables QActions based on open project and selection state."""
        enabled = self.state is not None
        selected_layer = self.state.selected_layer if (enabled and self.state is not None) else None
        layer_selected = (
            enabled and self._layer_list.currentItem() is not None and selected_layer is not None
        )
        has_partitions = layer_selected and len(selected_layer.partitions) > 0
        partition_selected = layer_selected and selected_layer.selected_partition is not None

        self._save_action.setEnabled(enabled)
        self._save_as_action.setEnabled(enabled)
        self._close_action.setEnabled(enabled)
        self._export_action.setEnabled(enabled)
        self._export_as_action.setEnabled(enabled)
        self._export_to_png_as_action.setEnabled(enabled)
        self._print_report_action.setEnabled(enabled)
        self._export_legacy_svg_action.setEnabled(enabled)

        self._add_text_layer_action.setEnabled(enabled)
        self._add_image_layer_action.setEnabled(enabled)
        self._delete_layer_action.setEnabled(layer_selected)
        self._duplicate_layer_action.setEnabled(layer_selected)
        self._fit_to_hoop_action.setEnabled(layer_selected)

        self._edit_partition_action.setEnabled(partition_selected)
        self._change_partition_color_action.setEnabled(partition_selected)

        self._zoom_in_action.setEnabled(enabled)
        self._zoom_out_action.setEnabled(enabled)
        self._zoom_reset_action.setEnabled(enabled)
        self._zoom_fit_action.setEnabled(enabled)

        self._pixel_view_action.setEnabled(enabled)
        self._realistic_stitch_view_action.setEnabled(enabled)
        self._technical_stitch_view_action.setEnabled(enabled)
        self._show_jump_stitches_action.setEnabled(enabled)
        self._show_pixel_underlay_action.setEnabled(enabled)
        self._show_stitch_player_action.setEnabled(enabled)
        self._play_pause_stitch_action.setEnabled(enabled)

        for action in self._align_actions.values():
            action.setEnabled(layer_selected)

        # Not really actions, but should be disabled anyway
        self._layer_list.setEnabled(enabled)
        self._partition_list.setEnabled(enabled)
        self._optimize_all_partitions_action.setEnabled(has_partitions)
        self._reorder_partitions_action.setEnabled(has_partitions)
        self._delete_partition_action.setEnabled(partition_selected)

        # Only enable property editors if a layer is selected
        self._property_editor.setEnabled(layer_selected)
        self._embroidery_params_editor.setEnabled(layer_selected)
        self._flip_horizontal_action.setEnabled(layer_selected)
        self._flip_vertical_action.setEnabled(layer_selected)

        # Only enable Edit Pixels if an ImageLayer is selected
        self._edit_layer_pixels_action.setEnabled(
            layer_selected and isinstance(selected_layer, ImageLayer)
        )

        self._sync_view_mode_actions(self.active_document)
        self._update_zoom_status_label()

    def _sync_view_mode_actions(self, doc: Document | None) -> None:
        """Sync view-mode and simulator action checked states without emitting signals."""
        view_actions = (
            self._pixel_view_action,
            self._realistic_stitch_view_action,
            self._technical_stitch_view_action,
            self._show_jump_stitches_action,
            self._show_pixel_underlay_action,
            self._show_stitch_player_action,
            self._show_hoop_action,
        )
        with block_signals(view_actions):
            if doc is None:
                self._pixel_view_action.setChecked(True)
                self._show_jump_stitches_action.setChecked(True)
                self._show_pixel_underlay_action.setChecked(False)
                self._show_stitch_player_action.setChecked(False)
                self._show_hoop_action.setChecked(get_global_preferences().get_hoop_visible())
                return

            mode = doc.view_mode
            self._pixel_view_action.setChecked(mode == ViewMode.PIXEL)
            self._realistic_stitch_view_action.setChecked(mode == ViewMode.REALISTIC_STITCH)
            self._technical_stitch_view_action.setChecked(mode == ViewMode.TECHNICAL_STITCH)
            self._show_jump_stitches_action.setChecked(doc.show_jump_stitches)
            self._show_pixel_underlay_action.setChecked(doc.show_pixel_underlay_in_stitch_view)
            self._show_stitch_player_action.setChecked(doc.stitch_player_visible)
            self._show_hoop_action.setChecked(doc.state.hoop_visible)

    def _load_settings(self):
        """Loads window geometry and state from global preferences."""
        prefs = get_global_preferences()
        geometry = prefs.get_window_geometry()
        if geometry is not None:
            self.restoreGeometry(geometry)
        state = prefs.get_window_state()
        if state is not None:
            self.restoreState(state, prefs.STATE_VERSION)

    def _save_default_settings(self):
        """Saves the initial window layout as the default."""
        # Save defaults before restoring saved settings. needed for "reset layout"
        prefs = get_global_preferences()
        prefs.set_default_window_geometry(self.saveGeometry())
        prefs.set_default_window_state(self.saveState(prefs.STATE_VERSION))

    def _save_settings(self):
        """Saves the current window geometry, state, and recent files."""
        prefs = get_global_preferences()
        prefs.set_window_geometry(self.saveGeometry())
        prefs.set_window_state(self.saveState(prefs.STATE_VERSION))
        prefs.save_recent_files()

        # Save open files
        open_files = []
        active_filename = None
        current_tab_index = self._tab_widget.currentIndex()

        for i in range(self._tab_widget.count()):
            doc = self._tab_widget.widget(i)
            if isinstance(doc, Document) and doc.state.project_filename:
                open_files.append(doc.state.project_filename)
                if i == current_tab_index:
                    active_filename = doc.state.project_filename

        prefs.set_open_files(open_files)
        prefs.set_active_file(active_filename)

    def _update_window_title(self):
        """Updates the main window title.

        The title includes the project name and an asterisk (*) if there are unsaved changes.
        """
        title = "Pixem"
        if self.state is not None:
            is_dirty = not self.state.undo_stack.isClean()
            dirty_str = "*" if is_dirty else ""
            filename = "(untitled)"
            if self.state.project_filename is not None:
                filename = f"{os.path.basename(self.state.project_filename)}"
            title = f"{filename}{dirty_str} - {title}"
        self.setWindowTitle(title)

    def _update_tab_title(self, index: int):
        """Updates the tab title for the document at the given index."""
        widget = self._tab_widget.widget(index)
        if not isinstance(widget, Document):
            return

        state = widget.state
        filename = self.tr("Untitled")
        if state.project_filename:
            filename = os.path.basename(state.project_filename)

        is_dirty = not state.undo_stack.isClean()
        dirty_str = "*" if is_dirty else ""

        self._tab_widget.setTabText(index, f"{filename}{dirty_str}")

    def _on_document_clean_changed(self, doc: Document):
        """Slot called when a document's clean state changes."""
        index = self._tab_widget.indexOf(doc)
        if index != -1:
            self._update_tab_title(index)
        if doc == self.active_document:
            self._update_window_title()

    def _find_open_document_index(self, filename: str) -> int | None:
        """Returns the tab index matching ``filename``, or None if not open."""
        target = os.path.realpath(os.path.abspath(filename))
        for i in range(self._tab_widget.count()):
            doc = self._tab_widget.widget(i)
            if isinstance(doc, Document) and doc.state.project_filename:
                existing = os.path.realpath(os.path.abspath(doc.state.project_filename))
                if existing == target:
                    return i
        return None

    def _open_filename(self, filename: str) -> None:
        existing_idx = self._find_open_document_index(filename)
        if existing_idx is not None:
            self._tab_widget.setCurrentIndex(existing_idx)
            self.statusBar().showMessage(
                self.tr("Switched to already open project {}").format(os.path.basename(filename)),
                3000,
            )
            return

        try:
            state = State.load_from_filename(filename)
            if state is None:
                logger.warning("Failed to load state from filename %s", filename)
                QMessageBox.warning(
                    self,
                    self.tr("Error loading project"),
                    self.tr("Failed to load project from {}").format(filename),
                )
                return
            self._create_document(state, filename)
        except Exception:
            # UI boundary catch so unexpected load errors show an alert dialog.
            logger.exception("Failed to load project from %s", filename)
            QMessageBox.warning(
                self,
                self.tr("Error loading project"),
                self.tr("Failed to load project from {}").format(filename),
            )
            return

        get_global_preferences().add_recent_file(filename)
        self._populate_recent_menu()

    def _connect_document_signals(self, doc: Document):
        """Connects signals from the document's state and canvas."""
        if not doc:
            return

        state = doc.state
        state.layer_property_changed.connect(self._on_state_layer_property_changed)
        state.layer_embroidery_params_changed.connect(
            self._on_state_layer_embroidery_params_changed
        )
        state.state_property_changed.connect(self._on_state_state_property_changed)
        state.partition_route_updated.connect(self._on_state_partition_route_updated)
        state.layer_partitions_changed.connect(self._on_state_layer_partitions_changed)
        state.layers_reordered.connect(self._on_state_layers_reordered)
        state.layer_removed.connect(self._on_state_layer_removed)
        state.layer_pixels_changed.connect(self._on_state_layer_pixels_changed)
        state.layer_added.connect(self._on_state_layer_added)

        canvas = doc.canvas
        canvas.position_changed.connect(self._on_canvas_position_changed)
        canvas.layer_selection_changed.connect(self._on_canvas_layer_selection_changed)
        canvas.layer_double_clicked.connect(self._on_canvas_layer_double_clicked)
        canvas.cursor_position_changed.connect(self._on_canvas_cursor_position_changed)
        canvas.view_mode_changed.connect(self._on_canvas_view_mode_changed)
        canvas.stitch_hovered.connect(self._on_canvas_stitch_hovered)
        canvas.canvas_context_menu_requested.connect(self._on_canvas_context_menu)

        doc.stitch_cache.plan_updated.connect(self._on_stitch_plan_updated)
        doc.stitch_cache.digitization_finished.connect(self._on_stitch_digitization_finished)
        doc.stitch_player_visibility_changed.connect(
            self._on_document_stitch_player_visibility_changed
        )

    def _disconnect_document_signals(self, doc: Document):
        """Disconnects signals from the document."""
        if not doc:
            return

        # Use try-pass to handle cases where objects are already deleted
        try:
            state = doc.state
            state.layer_property_changed.disconnect(self._on_state_layer_property_changed)
            state.layer_embroidery_params_changed.disconnect(
                self._on_state_layer_embroidery_params_changed
            )
            state.state_property_changed.disconnect(self._on_state_state_property_changed)
            state.partition_route_updated.disconnect(self._on_state_partition_route_updated)
            state.layer_partitions_changed.disconnect(self._on_state_layer_partitions_changed)
            state.layers_reordered.disconnect(self._on_state_layers_reordered)
            state.layer_removed.disconnect(self._on_state_layer_removed)
            state.layer_pixels_changed.disconnect(self._on_state_layer_pixels_changed)
            state.layer_added.disconnect(self._on_state_layer_added)

            canvas = doc.canvas
            canvas.position_changed.disconnect(self._on_canvas_position_changed)
            canvas.layer_selection_changed.disconnect(self._on_canvas_layer_selection_changed)
            canvas.layer_double_clicked.disconnect(self._on_canvas_layer_double_clicked)
            canvas.cursor_position_changed.disconnect(self._on_canvas_cursor_position_changed)
            canvas.view_mode_changed.disconnect(self._on_canvas_view_mode_changed)
            canvas.stitch_hovered.disconnect(self._on_canvas_stitch_hovered)
            canvas.canvas_context_menu_requested.disconnect(self._on_canvas_context_menu)

            doc.stitch_cache.plan_updated.disconnect(self._on_stitch_plan_updated)
            doc.stitch_cache.digitization_finished.disconnect(self._on_stitch_digitization_finished)
            doc.stitch_player_visibility_changed.disconnect(
                self._on_document_stitch_player_visibility_changed
            )
        except (RuntimeError, TypeError, ValueError):
            # Qt wrapper may already be destroyed when disconnecting closed tabs.
            pass

    def _add_layer(self, layer: Layer):
        """Adds a layer to the current state.

        Args:
            layer: The layer to add.
        """
        self.state.add_layer(layer)

    def _update_layer_list_item_icon(self, item: QListWidgetItem, layer: Layer):
        """Updates the icon of a QListWidgetItem based on the layer's image."""
        if layer.image:
            thumb_size = 24
            thumb_img = layer.image.scaled(
                thumb_size,
                thumb_size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            item.setIcon(QIcon(QPixmap.fromImage(thumb_img)))

    def _find_layer_list_item(self, layer_uuid: str) -> QListWidgetItem | None:
        """Returns the layer list item for ``layer_uuid``, or None if absent."""
        for i in range(self._layer_list.count()):
            item = self._layer_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == layer_uuid:
                return item
        return None

    def _sync_layer_list_item(self, item: QListWidgetItem, layer: Layer) -> None:
        """Updates ``item`` text, check state, and dimmed styling from ``layer``."""
        item.setText(layer.name or "")
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if layer.visible else Qt.CheckState.Unchecked)
        font = item.font()
        font.setItalic(not layer.visible)
        item.setFont(font)
        if layer.visible:
            item.setForeground(QBrush())
        else:
            item.setForeground(
                self._layer_list.palette().brush(
                    QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text
                )
            )

    def _create_layer_list_item(self, layer: Layer) -> QListWidgetItem:
        """Creates a layer list item with its thumbnail icon and visibility."""
        item = QListWidgetItem(layer.name or "")
        item.setData(Qt.ItemDataRole.UserRole, layer.uuid)
        self._update_layer_list_item_icon(item, layer)
        self._sync_layer_list_item(item, layer)
        return item

    def _populate_partitions(self, layer: Layer):
        """Populates the partition list widget with partitions from the given layer.

        Args:
            layer: The layer whose partitions are to be displayed.
        """
        # Called from on_layer_item_changed
        with block_signals(self._partition_list):
            self._partition_list.clear()

        if len(layer.partitions) == 0:
            layer.selected_partition_uuid = None
            logger.warning(
                "Failed to select partition, perhaps layer %s has not been analyzed yet",
                layer.uuid,
            )
            return

        selected_partition_idx = -1
        # First: add all items
        for i, (partition_key, partition) in enumerate(layer.partitions.items()):
            item = _create_partition_list_item(partition_key, partition)
            self._partition_list.addItem(item)
            if layer.selected_partition_uuid == partition_key:
                selected_partition_idx = i

        # Second: select the correct one if present
        if selected_partition_idx >= 0:
            with block_signals(self._partition_list):
                self._partition_list.setCurrentRow(selected_partition_idx)

    def _populate_property_editor(self, properties: LayerProperties) -> None:
        """Populates the property editor with the properties of the selected layer.

        Args:
            properties: The layer properties to display.
        """
        with block_signals(self._name_edit):
            self._name_edit.setText(properties.name)
        with block_signals(self._position_x_spinbox):
            self._position_x_spinbox.setValue(properties.position[0])
        with block_signals(self._position_y_spinbox):
            self._position_y_spinbox.setValue(properties.position[1])
        with block_signals(self._rotation_slider):
            self._rotation_slider.setValue(round(properties.rotation))
        with block_signals(self._rotation_spinbox):
            self._rotation_spinbox.setValue(round(properties.rotation))
        with block_signals(self._pixel_width_spinbox):
            self._pixel_width_spinbox.setValue(properties.pixel_size[0])
        with block_signals(self._pixel_height_spinbox):
            self._pixel_height_spinbox.setValue(properties.pixel_size[1])
        with block_signals(self._visible_checkbox):
            self._visible_checkbox.setChecked(properties.visible)
        opacity_pct = round(properties.opacity * 100)
        with block_signals((self._opacity_slider, self._opacity_spinbox)):
            self._opacity_slider.setValue(opacity_pct)
            self._opacity_spinbox.setValue(opacity_pct)
        with block_signals(self._pixel_aspect_ratio_combo):
            self._pixel_aspect_ratio_combo.setCurrentText(properties.pixel_aspect_ratio_mode)

        # Update UI state based on mode
        self._pixel_height_spinbox.setEnabled(properties.pixel_aspect_ratio_mode == "Freeform")

        selected_layer = self.state.selected_layer if self.state is not None else None
        if selected_layer is not None:
            img_w = selected_layer.image.width()
            img_h = selected_layer.image.height()
            if img_w > 0 and img_h > 0:
                with block_signals((self._layer_width_spinbox, self._layer_height_spinbox)):
                    self._layer_width_spinbox.setValue(img_w * properties.pixel_size[0])
                    self._layer_height_spinbox.setValue(img_h * properties.pixel_size[1])

    def _sync_physical_size_spinboxes(self, layer: Layer | None) -> None:
        """Syncs the physical layer width and height spinboxes from ``layer``."""
        if layer is None:
            return
        img_w = layer.image.width()
        img_h = layer.image.height()
        if img_w <= 0 or img_h <= 0:
            return
        with block_signals((self._layer_width_spinbox, self._layer_height_spinbox)):
            self._layer_width_spinbox.setValue(img_w * layer.pixel_size.width())
            self._layer_height_spinbox.setValue(img_h * layer.pixel_size.height())

    def _populate_embroidery_editor(self, embroidery_params: EmbroideryParameters):
        """Populates the embroidery editor with parameters from the selected layer.

        Args:
            embroidery_params: The embroidery parameters to display.
        """
        with block_signals(self._pull_compensation_spinbox):
            self._pull_compensation_spinbox.setValue(embroidery_params.pull_compensation_mm)
        with block_signals(self._max_stitch_length_spinbox):
            self._max_stitch_length_spinbox.setValue(embroidery_params.max_stitch_length_mm)
        with block_signals(self._min_jump_stitch_length_spinbox):
            self._min_jump_stitch_length_spinbox.setValue(
                embroidery_params.min_jump_stitch_length_mm
            )
        with block_signals(self._odd_angle_spinbox):
            self._odd_angle_spinbox.setValue(embroidery_params.odd_pixel_angle_degrees)
        with block_signals(self._even_angle_spinbox):
            self._even_angle_spinbox.setValue(embroidery_params.even_pixel_angle_degrees)
        with block_signals(self._fill_method_combo):
            index = self._fill_method_combo.findData(embroidery_params.fill_method)
            if index == -1:
                index = self._fill_method_combo.findData(DEFAULT_FILL_PARAMS.fill_method)
            if index == -1 and self._fill_method_combo.count() > 0:
                index = 0
            if index != -1:
                self._fill_method_combo.setCurrentIndex(index)
        with block_signals(self._row_spacing_spinbox):
            self._row_spacing_spinbox.setValue(embroidery_params.row_spacing_mm)
        with block_signals(self._cross_stitch_passes_spinbox):
            self._cross_stitch_passes_spinbox.setValue(embroidery_params.cross_stitch_passes)
        with block_signals(self._fill_underlay_checkbox):
            self._fill_underlay_checkbox.setChecked(embroidery_params.fill_underlay)

        self._update_embroidery_ui_state()

    def _maybe_abort_operation_if_dirty(self, doc: Document | None) -> bool:
        """Prompts to save, discard, or cancel when ``doc`` has unsaved changes.

        Args:
            doc: Document being closed, or None (no-op returning False).

        Returns:
            True if closing/aborting should be canceled, False if it may proceed.
        """
        if doc is None or doc.state.undo_stack.isClean():
            return False

        project_filename = doc.state.project_filename
        if project_filename:
            doc_name = os.path.basename(project_filename)
        else:
            doc_name = self.tr("Untitled")
        reply = QMessageBox.warning(
            self,
            self.tr("Unsaved Changes"),
            self.tr("Save changes to '{}' before closing?").format(doc_name),
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if reply == QMessageBox.StandardButton.Save:
            return not self._save_document(doc)
        return reply != QMessageBox.StandardButton.Discard

    def _process_double_click_on_layer(self, layer_uuid: str) -> None:
        if self.state is None:
            return
        layer = self.state.get_layer_for_uuid(layer_uuid)
        if layer is None:
            logger.warning("Cannot find layer with UUID %s", layer_uuid)
            return
        if isinstance(layer, TextLayer):
            dialog = FontDialog(layer.text, layer.font_name, layer.color_name)
            accepted = False
            text = font_name = color_name = ""
            try:
                if dialog.exec() == QDialog.Accepted:
                    accepted = True
                    text, font_name, color_name = dialog.get_data()
            finally:
                dispose_dialog(dialog)
            if (
                accepted
                and text
                and (
                    text != layer.text
                    or font_name != layer.font_name
                    or color_name != layer.color_name
                )
            ):
                self.state.update_text_layer(layer, text, font_name, color_name)
        elif isinstance(layer, ImageLayer):
            self._edit_layer_pixels(layer)

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        for i in range(self._tab_widget.count()):
            doc = self._tab_widget.widget(i)
            if isinstance(doc, Document) and self._maybe_abort_operation_if_dirty(doc):
                event.ignore()
                return

        logger.info("Closing Pixem")
        self._save_settings()

        if self._connected_doc is not None:
            self._disconnect_document_signals(self._connected_doc)
            self._connected_doc = None
        for i in range(self._tab_widget.count()):
            doc = self._tab_widget.widget(i)
            if isinstance(doc, Document):
                doc.cleanup()

        if self._mcp_server_thread is not None:
            self._mcp_server_thread.stop()
            self._mcp_server_thread = None

        self._gc_scheduler.stop()
        super().closeEvent(event)

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Handles Delete/Backspace shortcuts scoped to the Layers and Partitions lists."""
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)
            and not (
                event.modifiers()
                & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
            )
        ):
            if watched is self._layer_list:
                self._on_layer_delete()
                return True
            if watched is self._partition_list:
                self._on_partition_delete()
                return True
        return super().eventFilter(watched, event)

    @Slot()
    def _on_new_project(self) -> None:
        state = State()
        self._create_document(state, None)

    def open_file(self, filename: str) -> None:
        """Opens a project file or imports an image file as a new project.

        Args:
            filename: Filesystem path to a `.pixemproj` or raster image file.
        """
        if not filename:
            return

        _, ext = os.path.splitext(filename)
        if ext.lower() == ".pixemproj":
            self._open_filename(filename)
        else:
            try:
                layer = ImageLayer(filename)
            except ValueError:
                logger.warning("Could not open image file: %s", filename)
                QMessageBox.warning(
                    self,
                    self.tr("Error"),
                    self.tr("Could not open image file: {}").format(filename),
                )
                return
            state = State()
            doc = self._create_document(state, None)
            layer.name = _default_image_layer_name(filename, len(doc.state.layers) + 1)
            self._parse_layer_asynchronously(
                layer,
                QColor(doc.state.canvas_background_color),
                lambda layer_obj: doc.state.add_layer(layer_obj),
            )

    def _resolve_file_dialog_dir(self, *, prefer_image_dir: bool = False) -> str:
        """Returns the best starting directory for open/save file dialogs."""
        prefs = get_global_preferences()
        proj_dir = (
            os.path.dirname(self.state.project_filename)
            if self.state and self.state.project_filename
            else ""
        )
        candidates = (
            (prefs.get_last_image_dir(), proj_dir, prefs.get_last_project_dir())
            if prefer_image_dir
            else (proj_dir, prefs.get_last_project_dir())
        )
        for candidate in candidates:
            if candidate and os.path.isdir(candidate):
                return candidate
        return ""

    @Slot()
    def _on_file_open(self) -> None:
        """Slot for opening a project file or importing an image."""
        options = QFileDialog.Options()
        start_dir = self._resolve_file_dialog_dir()
        filename, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Open File"),
            start_dir,
            self.tr(
                "All Supported Files (*.pixemproj *.png *.jpg *.jpeg *.bmp *.webp *.gif);;"
                "Pixem project (*.pixemproj);;All files (*)"
            ),
            options=options,
        )
        if filename:
            prefs = get_global_preferences()
            parent_dir = os.path.dirname(filename)
            if os.path.splitext(filename)[1].lower() == ".pixemproj":
                prefs.set_last_project_dir(parent_dir)
            else:
                prefs.set_last_image_dir(parent_dir)
            self.open_file(filename)
        else:
            logger.warning("Could not open file. Invalid filename")

    @Slot()
    def _on_recent_file(self) -> None:
        """Slot for opening a file from the 'Recent Files' menu."""
        filename = self.sender().data()
        self._open_filename(filename)

    @Slot()
    def _on_clear_recent_files(self) -> None:
        """Slot for clearing the 'Recent Files' menu."""
        get_global_preferences().clear_recent_files()
        self._populate_recent_menu()

    def _save_document(self, doc: Document) -> bool:
        """Saves ``doc`` to its existing path, or prompts for one if untitled."""
        filename = doc.state.project_filename
        if filename is None:
            return self._save_document_as(doc)
        if not doc.state.save_to_filename(filename):
            QMessageBox.critical(
                self,
                self.tr("Error"),
                self.tr("Could not save project to {}").format(filename),
            )
            return False
        return True

    def _save_document_as(self, doc: Document) -> bool:
        """Prompts for a destination path and saves ``doc``."""
        doc_dir = os.path.dirname(doc.state.project_filename) if doc.state.project_filename else ""
        start_dir = (
            doc_dir if doc_dir and os.path.isdir(doc_dir) else self._resolve_file_dialog_dir()
        )
        filename, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("Save Project"),
            start_dir,
            self.tr("Pixem files (*.pixemproj);;All files (*)"),
        )
        if not filename:
            return False

        _, ext = os.path.splitext(filename)
        if ext.lower() != ".pixemproj":
            filename = f"{filename}.pixemproj"
        if not doc.state.save_to_filename(filename):
            QMessageBox.critical(
                self,
                self.tr("Error"),
                self.tr("Could not save project to {}").format(filename),
            )
            return False

        get_global_preferences().set_last_project_dir(os.path.dirname(filename))

        if doc is self.active_document:
            self._update_window_title()

        index = self._tab_widget.indexOf(doc)
        if index != -1:
            self._update_tab_title(index)

        get_global_preferences().add_recent_file(filename)
        self._populate_recent_menu()
        return True

    @Slot()
    def _on_save_project(self) -> None:
        """Slot for saving the current project."""
        doc = self.active_document
        if doc is None:
            return
        self._save_document(doc)

    @Slot()
    def _on_save_project_as(self) -> None:
        """Slot for saving the current project to a new file."""
        doc = self.active_document
        if doc is None:
            return
        self._save_document_as(doc)

    @Slot()
    def _on_export_embroidery(self) -> None:
        """Export machine embroidery stitches to the remembered embroidery file or prompt."""
        self._run_embroidery_export(force_save_as=False)

    @Slot()
    def _on_export_embroidery_as(self) -> None:
        """Prompt for options and destination file, then export machine embroidery stitches."""
        self._run_embroidery_export(force_save_as=True)

    def _run_embroidery_export(self, force_save_as: bool) -> None:
        doc = self.active_document
        if self.state is None or doc is None:
            return

        plan = self._flush_active_stitch_plan()
        if plan is None:
            return
        dialog = EmbroideryExportOptionsDialog(
            plan=plan,
            hoop_size_mm=plan.hoop_size_mm,
            default_origin_mode=self.state.properties.embroidery_origin_mode,
            default_snap_to_pec=self.state.properties.embroidery_snap_to_pec,
            parent=self,
        )
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            origin_mode = dialog.origin_mode
            snap_to_pec = dialog.snap_to_pec
        finally:
            dispose_dialog(dialog)

        filename = self.state.properties.embroidery_export_filename
        if force_save_as or not filename or not os.path.exists(filename):
            filename = self._prompt_embroidery_export_filename(filename)
            if not filename:
                return

        try:
            self.state.export_to_embroidery(
                filename,
                stitch_plan=plan,
                origin_mode=origin_mode,
                snap_to_pec=snap_to_pec,
            )
            self.statusBar().showMessage(
                self.tr("Exported embroidery to {}").format(filename), 5000
            )
        except EmbroideryExportError as exc:
            QMessageBox.warning(
                self,
                self.tr("Embroidery Export Failed"),
                str(exc),
            )
        except OSError as exc:
            QMessageBox.critical(
                self,
                self.tr("Embroidery Export Error"),
                self.tr("Could not write embroidery file:\n{}").format(exc),
            )

    def _prompt_embroidery_export_filename(self, current_path: str | None) -> str:
        suggested = current_path
        if suggested:
            parent_dir = os.path.dirname(suggested)
            if parent_dir and not os.path.isdir(parent_dir):
                base_name = os.path.basename(suggested)
                proj_dir = (
                    os.path.dirname(self.state.project_filename)
                    if self.state and self.state.project_filename
                    else ""
                )
                if proj_dir and os.path.isdir(proj_dir):
                    suggested = os.path.join(proj_dir, base_name)
                else:
                    suggested = base_name
        if not suggested:
            if self.state and self.state.project_filename:
                base, _ = os.path.splitext(self.state.project_filename)
                suggested = f"{base}.pes"
            else:
                suggested = "export.pes"

        all_globs = " ".join(glob for _ext, _label, glob in SUPPORTED_MACHINE_FORMATS)
        format_filters = [f"All Embroidery Formats ({all_globs})"]
        format_filters.extend(
            f"{label} ({glob})" for _ext, label, glob in SUPPORTED_MACHINE_FORMATS
        )
        format_filters.append(self.tr("All files (*)"))
        filter_str = ";;".join(format_filters)

        filename, selected_filter = QFileDialog.getSaveFileName(
            self,
            self.tr("Export Embroidery"),
            suggested,
            filter_str,
            format_filters[0],
        )
        if not filename:
            return ""

        suffix = FilePath(filename).suffix.lstrip(".").lower()
        if not suffix:
            match = _FILTER_EXTENSION_RE.search(selected_filter or "")
            ext = match.group(1) if match and match.group(1) in SUPPORTED_EXTENSIONS else "pes"
            filename = f"{filename}.{ext}"
        return filename

    @Slot()
    def _on_print_report(self) -> None:
        """Flush pending stitch digitization and open the Embroidery Report dialog.

        Shows an informational alert and returns early if the active design has
        zero stitches.
        """
        if self.state is None or self.active_document is None:
            return

        plan = self._flush_active_stitch_plan()
        if plan is None or plan.compute_stats().total_stitches <= 0:
            QMessageBox.information(
                self,
                self.tr("Print / Report"),
                self.tr("Cannot generate a report for a design with zero stitches."),
            )
            return

        if self.state.project_filename:
            base, _ = os.path.splitext(self.state.project_filename)
            project_title = os.path.basename(base) or self.tr("Pixem Design")
            default_pdf_path = f"{base}_report.pdf"
        else:
            project_title = self.tr("Untitled")
            default_pdf_path = None

        dialog = EmbroideryReportDialog(
            plan=plan,
            project_title=project_title,
            default_origin_mode=self.state.properties.embroidery_origin_mode,
            default_snap_to_pec=self.state.properties.embroidery_snap_to_pec,
            default_pdf_path=default_pdf_path,
            preferences=get_global_preferences(),
            parent=self,
        )
        try:
            dialog.exec()
        finally:
            dispose_dialog(dialog)

    @Slot()
    def _on_export_legacy_svg(self) -> None:
        """TEMPORARY: legacy Ink/Stitch SVG export preserved during transition."""
        if self.state is None:
            return
        fullpath_svg = self.state.properties.export_filename
        if fullpath_svg is None:
            if self.state.project_filename:
                base, _ = os.path.splitext(self.state.project_filename)
                fullpath_svg = f"{base}.svg"
            else:
                fullpath_svg = "export.svg"
        filename, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("Export Legacy Ink/Stitch SVG (Temporary)"),
            fullpath_svg,
            self.tr("SVG (*.svg);;All files (*)"),
            "SVG (*.svg)",
        )
        if filename:
            _, ext = os.path.splitext(filename)
            if ext.lower() != ".svg":
                filename = filename + ".svg"
            if not self.state.export_to_svg(filename):
                QMessageBox.critical(
                    self,
                    self.tr("Export Error"),
                    self.tr("Could not write SVG file:\n{}").format(filename),
                )

    @Slot(QAction)
    def _on_view_mode_action_triggered(self, action: QAction) -> None:
        doc = self.active_document
        if doc is None:
            return
        mode = action.data()
        if isinstance(mode, ViewMode):
            doc.view_mode = mode
            self._sync_view_mode_actions(doc)

    @Slot(bool)
    def _on_toggle_show_jump_stitches(self, checked: bool) -> None:
        doc = self.active_document
        if doc is None:
            return
        doc.show_jump_stitches = checked

    @Slot(bool)
    def _on_toggle_show_pixel_underlay(self, checked: bool) -> None:
        doc = self.active_document
        if doc is None:
            return
        doc.show_pixel_underlay_in_stitch_view = checked

    @Slot(bool)
    def _on_toggle_stitch_player(self, checked: bool) -> None:
        doc = self.active_document
        if doc is None:
            return
        if checked and doc.view_mode == ViewMode.PIXEL:
            doc.view_mode = ViewMode.REALISTIC_STITCH
        doc.set_stitch_player_visible(checked)
        self._sync_view_mode_actions(doc)

    @Slot()
    def _on_play_pause_stitch(self) -> None:
        doc = self.active_document
        if doc is None:
            return
        if not doc.stitch_player_visible:
            if doc.view_mode == ViewMode.PIXEL:
                doc.view_mode = ViewMode.REALISTIC_STITCH
            doc.set_stitch_player_visible(True)
            doc.stitch_player.play()
        else:
            doc.stitch_player.toggle_play_pause()
        self._sync_view_mode_actions(doc)

    @Slot(object)
    def _on_canvas_view_mode_changed(self, _mode: object) -> None:
        self._sync_view_mode_actions(self.active_document)
        self._update_zoom_status_label()

    @Slot(bool)
    def _on_document_stitch_player_visibility_changed(self, _visible: bool) -> None:
        self._sync_view_mode_actions(self.active_document)
        self._update_zoom_status_label()

    @Slot(object)
    def _on_stitch_plan_updated(self, _plan: object) -> None:
        self._update_stitch_telemetry_label()

    @Slot()
    def _on_stitch_digitization_finished(self) -> None:
        self._update_stitch_telemetry_label()

    @Slot()
    def _on_export_to_png_as(self) -> None:
        """Slot for exporting the current canvas view to a PNG file."""
        if self.state is None or self.canvas is None:
            return
        fullpath_svg = self.state.properties.export_filename
        if fullpath_svg is None:
            if self.state.project_filename:
                base, _ = os.path.splitext(self.state.project_filename)
                fullpath_svg = f"{base}.svg"
            else:
                fullpath_svg = "export.svg"
        base, _ = os.path.splitext(fullpath_svg)
        fullpath_png = f"{base}.png"
        filename, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("Export Project"),
            fullpath_png,
            self.tr("PNG (*.png);;All files (*)"),
            "PNG (*.png)",
        )
        if not filename:
            return
        image = self.canvas.render_to_qimage()
        if image is None or image.isNull():
            QMessageBox.warning(
                self,
                self.tr("Export Error"),
                self.tr("Failed to render canvas to PNG image."),
            )
            return
        _, ext = os.path.splitext(filename)
        if ext.lower() != ".png":
            filename = filename + ".png"
        if not self.state.export_to_png(filename, image):
            QMessageBox.critical(
                self,
                self.tr("Export Error"),
                self.tr("Could not write PNG file:\n{}").format(filename),
            )
            return
        self.statusBar().showMessage(self.tr("Exported PNG to {}").format(filename), 5000)

    @Slot()
    def _on_close_project(self) -> None:
        """Closes the current project tab."""
        index = self._tab_widget.currentIndex()
        if index != -1:
            self._tab_widget.tabCloseRequested.emit(index)

    @Slot()
    def _on_exit_application(self) -> None:
        """Slot for exiting the application."""
        QApplication.quit()

    @Slot()
    def _on_show_hoop_size(self, action: QAction) -> None:
        """Slot to toggle the visibility of the embroidery hoop guide.

        Args:
            action: The action that triggered the slot.
        """
        is_checked = action.isChecked()
        if self.state is not None:
            self.state.hoop_visible = is_checked
        else:
            get_global_preferences().set_hoop_visible(is_checked)
        if self.canvas:
            self.canvas.on_preferences_updated()
            self.canvas.update()
        self.update()

    @Slot(bool)
    def _on_pref_hoop_visible_changed(self, visible: bool) -> None:
        """Syncs the Show Hoop action when no document is open."""
        if self.state is None:
            with block_signals(self._show_hoop_action):
                self._show_hoop_action.setChecked(visible)

    @Slot()
    def _on_show_grid(self) -> None:
        """Slot to toggle the visibility of the canvas grid."""
        visible = self._show_grid_action.isChecked()
        get_global_preferences().set_grid_visible(visible)

    @Slot()
    def _on_show_rulers(self) -> None:
        """Slot to toggle physical canvas ruler visibility."""
        visible = self._show_rulers_action.isChecked()
        prefs = get_global_preferences()
        if hasattr(prefs, "set_rulers_visible"):
            prefs.set_rulers_visible(visible)
        doc = self.active_document
        if doc is not None:
            doc.set_rulers_visible(visible)

    def _setup_simulator_shuttle_shortcuts(self) -> None:
        """Bind single-key shuttle controls to the central tab widget scope."""
        bindings = (
            ("J", self._on_sim_speed_down),
            ("L", self._on_sim_speed_up),
            (",", self._on_sim_step_prev),
            (".", self._on_sim_step_next),
            ("<", self._on_sim_step_prev_10),
            (">", self._on_sim_step_next_10),
            ("[", self._on_sim_prev_color),
            ("]", self._on_sim_next_color),
        )
        self._sim_shuttle_actions: list[QAction] = []
        for seq, slot in bindings:
            action = QAction(self._tab_widget)
            action.setShortcut(QKeySequence(seq))
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            action.triggered.connect(slot)
            self._tab_widget.addAction(action)
            self._sim_shuttle_actions.append(action)

    def _active_visible_stitch_player(self):
        doc = self.active_document
        if doc is None or not doc.stitch_player_visible:
            return None
        return doc.stitch_player

    @Slot()
    def _on_sim_speed_down(self) -> None:
        if (player := self._active_visible_stitch_player()) is not None:
            player.step_speed_down()

    @Slot()
    def _on_sim_speed_up(self) -> None:
        if (player := self._active_visible_stitch_player()) is not None:
            player.step_speed_up()

    @Slot()
    def _on_sim_step_prev(self) -> None:
        if (player := self._active_visible_stitch_player()) is not None:
            player.step_backward(1)

    @Slot()
    def _on_sim_step_next(self) -> None:
        if (player := self._active_visible_stitch_player()) is not None:
            player.step_forward(1)

    @Slot()
    def _on_sim_step_prev_10(self) -> None:
        if (player := self._active_visible_stitch_player()) is not None:
            player.step_backward(10)

    @Slot()
    def _on_sim_step_next_10(self) -> None:
        if (player := self._active_visible_stitch_player()) is not None:
            player.step_forward(10)

    @Slot()
    def _on_sim_prev_color(self) -> None:
        if (player := self._active_visible_stitch_player()) is not None:
            player.prev_color()

    @Slot()
    def _on_sim_next_color(self) -> None:
        if (player := self._active_visible_stitch_player()) is not None:
            player.next_color()

    @Slot()
    def _on_snap_to_grid(self) -> None:
        """Slot to toggle snapping to the grid."""
        snap = self._snap_to_grid_action.isChecked()
        get_global_preferences().set_snap_to_grid(snap)

    @Slot()
    def _on_snap_to_hoop(self) -> None:
        """Slot to toggle snapping to the hoop boundaries/center."""
        snap = self._snap_to_hoop_action.isChecked()
        get_global_preferences().set_snap_to_hoop(snap)

    @Slot()
    def _on_snap_to_layers(self) -> None:
        """Slot to toggle snapping to other layers."""
        snap = self._snap_to_layers_action.isChecked()
        get_global_preferences().set_snap_to_layers(snap)

    @Slot()
    def _on_reset_layout(self) -> None:
        """Slot to reset the window layout to its default state."""
        prefs = get_global_preferences()
        default_geometry = prefs.get_default_window_geometry()
        default_state = prefs.get_default_window_state()
        self.restoreGeometry(default_geometry)
        self.restoreState(default_state, prefs.STATE_VERSION)

        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(
                QStyle.alignedRect(
                    Qt.LayoutDirection.LeftToRight,
                    Qt.AlignmentFlag.AlignCenter,
                    self.size(),
                    screen.geometry(),
                )
            )

    @Slot()
    def _on_preferences(self) -> None:
        """Slot to open the preferences dialog."""
        dialog = PreferenceDialog()
        try:
            dialog.exec()
        finally:
            dispose_dialog(dialog)

    @Slot()
    def _on_document_properties(self) -> None:
        """Slot to open the document properties dialog."""
        if self.state is None:
            return
        dialog = PreferenceDialog(self.state)
        try:
            dialog.exec()
        finally:
            dispose_dialog(dialog)

    @Slot()
    def _on_layer_add_image(self) -> None:
        """Slot to add a new image layer from a file."""
        if self.state is None:
            return
        start_dir = self._resolve_file_dialog_dir(prefer_image_dir=True)
        file_name, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Open Image"),
            start_dir,
            self.tr("Images (*.png *.jpg *.jpeg *.bmp *.webp *.gif);;All files (*)"),
        )
        if file_name:
            get_global_preferences().set_last_image_dir(os.path.dirname(file_name))
            try:
                layer = ImageLayer(file_name)
            except ValueError:
                logger.warning("Could not open image file: %s", file_name)
                QMessageBox.warning(
                    self,
                    self.tr("Error"),
                    self.tr("Could not open image file: {}").format(file_name),
                )
                return
            layer.name = _default_image_layer_name(file_name, len(self.state.layers) + 1)
            self._parse_layer_asynchronously(
                layer, QColor(self.state.canvas_background_color), self._add_layer
            )

    @Slot()
    def _on_layer_add_text(self) -> None:
        """Slot to add a new text layer via the FontDialog."""
        if self.state is None:
            return
        dialog = FontDialog()
        accepted = False
        text = font_name = color_name = ""
        try:
            if dialog.exec() == QDialog.Accepted:
                accepted = True
                text, font_name, color_name = dialog.get_data()
        finally:
            dispose_dialog(dialog)
        if accepted and len(text) > 0:
            layer = TextLayer(text, font_name, color_name)
            layer.name = _default_text_layer_name(text, len(self.state.layers) + 1)
            self._parse_layer_asynchronously(
                layer, QColor(self.state.canvas_background_color), self._add_layer
            )

    @Slot()
    def _on_layer_delete(self) -> None:
        """Slot to delete the currently selected layer."""
        if self.state is None:
            return
        selected_items = self._layer_list.selectedItems()
        layer = self.state.selected_layer

        if not selected_items or not layer:
            logger.warning("Cannot delete layer, no layers selected")
            return

        # Remove it from the state
        self.state.delete_layer(layer)

    @Slot()
    def _on_layer_duplicate(self) -> None:
        """Duplicates the currently selected layer."""
        if self.state is None:
            return

        with block_signals(self._layer_list):
            layer = self.state.selected_layer
            if layer:
                self.state.duplicate_layer(layer)

    @Slot()
    def _on_layer_flip_horizontal(self) -> None:
        """Flips the selected layer horizontally."""
        if self.state is None:
            return
        layer = self.state.selected_layer
        if layer:
            new_image, new_partitions = layer.flipped_image_and_partitions(True, False)
            self.state.update_layer_image_and_partitions(layer, new_image, new_partitions)

    @Slot()
    def _on_layer_flip_vertical(self) -> None:
        """Flips the selected layer vertically."""
        if self.state is None:
            return
        layer = self.state.selected_layer
        if layer:
            new_image, new_partitions = layer.flipped_image_and_partitions(False, True)
            self.state.update_layer_image_and_partitions(layer, new_image, new_partitions)

    @Slot()
    def _on_layer_fit_to_hoop(self) -> None:
        """Fits the currently selected layer to the hoop."""
        if self.state is None:
            return

        with block_signals(self._layer_list):
            layer = self.state.selected_layer
            if layer:
                self.state.fit_layer_to_hoop(layer)

    @Slot()
    def _on_layer_align(self):
        """Slot to align the selected layer based on the triggered action."""
        s = self.sender()
        if self.state is None or self.state.selected_layer is None:
            return
        x, y = self.state.selected_layer.calculate_pos_for_align(s.data(), self.state.hoop_size)
        self._position_x_spinbox.setValue(x)
        self._position_y_spinbox.setValue(y)

    @Slot()
    def _on_zoom_in(self):
        """Zooms in the canvas."""
        if self.canvas and self.state:
            self.canvas.zoom_in()

    @Slot()
    def _on_zoom_out(self):
        """Zooms out the canvas."""
        if self.canvas and self.state:
            self.canvas.zoom_out()

    @Slot()
    def _on_zoom_reset(self):
        """Resets zoom to 1:1."""
        if self.canvas and self.state:
            self.canvas.zoom_reset()

    @Slot()
    def _on_zoom_fit(self):
        """Fits the canvas zoom to the viewport."""
        if self.canvas and self.state:
            self.canvas.zoom_fit()

    @Slot()
    def _on_layer_current_item_changed(
        self, current: QListWidgetItem, previous: QListWidgetItem
    ) -> None:
        """Slot for when the selected item in the layer list changes.

        Updates the property editors and partition list for the newly selected layer.

        Args:
            current: The newly selected layer item.
            previous: The previously selected layer item.
        """
        # Gets triggered when a new layers gets selected. Might happen when an entry gets removed.
        enabled = current is not None and self.state is not None and len(self.state.layers) > 0
        self._property_editor.setEnabled(enabled)
        self._embroidery_params_editor.setEnabled(enabled)
        if enabled:
            layer_uuid = current.data(Qt.UserRole)
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if not layer:
                layer = self.state.layers[-1]

            self.state.selected_layer_uuid = layer.uuid
            self._populate_partitions(layer)
            self._populate_property_editor(layer.properties)
            self._populate_embroidery_editor(layer.embroidery_params)
        else:
            if self.state is not None:
                self.state.selected_layer_uuid = None

        self._update_qactions()

    @Slot()
    def _on_layer_rows_moved(self, parent, start, end, destination):
        """Slot for when layers are reordered in the layer list."""
        if self.state is None:
            logger.warning("Cannot reorder layers, no active state")
            return
        layers = self.state.layers
        new_layers = []
        for row in range(self._layer_list.count()):
            item = self._layer_list.item(row)
            layer_uuid = item.data(Qt.UserRole)
            for layer in layers:
                if layer.uuid == layer_uuid:
                    new_layers.append(layer)
                    break
        self.state.reorder_layers(new_layers)

    @Slot(QListWidgetItem)
    def _on_layer_list_item_changed(self, item: QListWidgetItem) -> None:
        """Toggles layer visibility via the undo stack when checked."""
        if self.state is None:
            return
        layer_uuid = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(layer_uuid, str):
            return
        layer = self.state.get_layer_for_uuid(layer_uuid)
        if layer is None:
            return
        checked = item.checkState() == Qt.CheckState.Checked
        if layer.visible == checked:
            return
        props = copy.deepcopy(layer.properties)
        props.visible = checked
        self.state.set_layer_properties(layer, props)

    @Slot()
    def _on_layer_item_double_clicked(self, item: QListWidgetItem):
        """Slot for when a layer item is double-clicked.

        Args:
            item: The double-clicked list widget item.
        """
        if self.state is None:
            logger.warning("Cannot edit layer, no active state")
            return

        if self.state is not None:
            layer_uuid = item.data(Qt.UserRole)
            self._process_double_click_on_layer(layer_uuid)

    @Slot(QListWidgetItem, QListWidgetItem)
    def _on_partition_current_item_changed(
        self, current: QListWidgetItem, previous: QListWidgetItem
    ) -> None:
        """Slot for when the selected item in the partition list changes.

        Args:
            current: The newly selected partition item.
            previous: The previously selected partition item.
        """
        if self.state is None:
            return

        enabled = current is not None
        selected_layer = self.state.selected_layer
        new_uuid = None
        if enabled:
            new_uuid = current.data(Qt.UserRole)

        if selected_layer is not None and (
            new_uuid is None or new_uuid in selected_layer.partitions
        ):
            # Sanity check: ensure the new_uuid belongs to the selected layer
            # This prevents ValueErrors if the UI is out of sync with the model
            selected_layer.selected_partition_uuid = new_uuid

        self._update_qactions()
        if self.canvas:
            self.canvas.update()
        self.update()

    @Slot(QListWidgetItem)
    def _on_partition_item_double_clicked(self, current: QListWidgetItem) -> None:
        """Slot for when a partition item is double-clicked.

        Args:
            current: The double-clicked list widget item.
        """
        if current is None:
            return
        self._on_partition_edit()

    @Slot()
    def _on_partition_edit(self):
        """Opens the partition editor with later-stitched same-layer colors.

        Collects valid 24-bit RGB integers for partitions appearing after the
        active partition within the same layer so route optimization can bury
        travel stitches under future dense fills, while excluding the active
        partition's own color when split across multiple same-color partitions.
        """
        if self.state is None:
            return
        layer = self.state.selected_layer
        if layer is None:
            return

        partition = layer.selected_partition
        if partition is None:
            return

        covered_colors = _compute_covered_colors(layer, layer.selected_partition_uuid, partition)

        dialog = PartitionDialog(
            layer.image,
            partition,
            covered_colors=covered_colors,
        )
        route = None
        try:
            if dialog.exec():
                route = dialog.get_route()
        finally:
            dispose_dialog(dialog)
        if route is not None:
            self.state.update_partition_route(layer, partition, route)
            partition.route = route

    @Slot()
    def _on_partition_change_color(self) -> None:
        """Opens a color picker to recolor the selected partition while preserving its route."""
        if self.state is None:
            return
        layer = self.state.selected_layer
        if layer is None:
            return
        partition = layer.selected_partition
        if partition is None:
            return
        initial = QColor(partition.color) if partition.color else QColor(Qt.GlobalColor.white)
        color = QColorDialog.getColor(initial, self, self.tr("Change Partition Color"))
        if color.isValid():
            self.state.change_partition_color(layer, partition, color.name())

    @Slot()
    def _on_partition_delete(self) -> None:
        """Slot to delete the selected partition."""
        if self.state is None:
            return

        layer = self.state.selected_layer
        if layer is None:
            return

        if layer.selected_partition_uuid is None:
            return

        if layer.selected_partition_uuid not in layer.partitions:
            return

        partition = layer.partitions[layer.selected_partition_uuid]
        self.state.delete_partition(layer, partition)

    @Slot()
    def _on_partition_optimize_all(self) -> None:
        """Optimizes stitch routes for all partitions in the selected layer."""
        if self.state is None:
            return
        layer = self.state.selected_layer
        if layer is None or not layer.partitions:
            return

        path_finder = PathFinder(layer.image)
        new_partitions: dict[str, Partition] = {}
        changed_count = 0

        for part_uuid, partition in layer.partitions.items():
            rects = [shape for shape in partition.route if isinstance(shape, Rect)]
            color_int = _parse_partition_color_rgb(partition.color)
            if rects and color_int != -1:
                covered = _compute_covered_colors(layer, part_uuid, partition)
                new_route = path_finder.optimize_route(color_int, rects, covered_colors=covered)
            else:
                new_route = list(partition.route)
            if new_route != partition.route:
                changed_count += 1
            new_partitions[part_uuid] = Partition(
                new_route, name=partition.name, color=partition.color
            )

        if changed_count > 0:
            self.state.update_layer_partitions(layer, new_partitions)
            self.statusBar().showMessage(
                self.tr("Optimized {} partition(s) in '{}'").format(changed_count, layer.name),
                5000,
            )
        else:
            self.statusBar().showMessage(
                self.tr("All partitions in '{}' are already optimized").format(layer.name),
                5000,
            )

    @Slot()
    def _on_partition_reorder(self):
        """Slot to reorder partitions based on distance from background color."""
        if self.state is None or self.state.selected_layer is None:
            return

        layer = self.state.selected_layer
        if len(layer.partitions) == 0:
            return

        bg_color = QColor(self.state.canvas_background_color)
        bg = Color(bg_color.name())

        # Sort partitions by distance from background color
        # Furthest colors first (bottom), closest colors last (top)
        sorted_items = sorted(
            layer.partitions.items(),
            key=lambda item: Color(item[1].color).delta_e(bg, method="2000"),
            reverse=True,
        )

        new_partitions = dict(sorted_items)
        self.state.update_layer_partitions(layer, new_partitions)

    @Slot()
    def _on_partition_rows_moved(self, parent, start, end, destination):
        """Slot for when partitions are reordered in the partition list."""
        if self.state is None or self.state.selected_layer is None:
            logger.warning("Cannot reorder partitions, no layer selected")
            return
        layer = self.state.selected_layer
        partitions = layer.partitions

        # reorder dict keys. Dictionary maintains order
        new_partitions = {}
        for row in range(self._partition_list.count()):
            item = self._partition_list.item(row)
            partition_uuid = item.data(Qt.UserRole)
            new_partitions[partition_uuid] = partitions[partition_uuid]
        self.state.update_layer_partitions(layer, new_partitions)

    def _sync_pixel_height_for_aspect_ratio(self, width: float, mode: str) -> None:
        if mode == "Freeform":
            return
        height = width * _PIXEL_ASPECT_RATIOS.get(mode, 1.0)
        with block_signals(self._pixel_height_spinbox):
            self._pixel_height_spinbox.setValue(height)

    def _apply_physical_dimension_change(self, *, edited_width: bool) -> None:
        """Applies a user edit to physical layer width or height in mm."""
        if self.state is None:
            return
        layer = self.state.selected_layer
        if layer is None:
            return
        img_w = layer.image.width()
        img_h = layer.image.height()
        if img_w <= 0 or img_h <= 0:
            return

        min_px = self._pixel_width_spinbox.minimum()
        max_px = self._pixel_width_spinbox.maximum()
        mode = self._pixel_aspect_ratio_combo.currentText()

        if mode != "Freeform":
            ratio = _PIXEL_ASPECT_RATIOS.get(mode, 1.0)
            if edited_width:
                px_w = max(min_px, min(max_px, self._layer_width_spinbox.value() / img_w))
                px_h = max(min_px, min(max_px, px_w * ratio))
            else:
                px_h = max(min_px, min(max_px, self._layer_height_spinbox.value() / img_h))
                px_w = max(min_px, min(max_px, px_h / ratio))
            with block_signals(
                (
                    self._pixel_width_spinbox,
                    self._pixel_height_spinbox,
                    self._layer_width_spinbox,
                    self._layer_height_spinbox,
                )
            ):
                self._pixel_width_spinbox.setValue(px_w)
                self._pixel_height_spinbox.setValue(px_h)
                self._layer_width_spinbox.setValue(img_w * px_w)
                self._layer_height_spinbox.setValue(img_h * px_h)
        elif edited_width:
            px_w = max(min_px, min(max_px, self._layer_width_spinbox.value() / img_w))
            with block_signals(self._pixel_width_spinbox):
                self._pixel_width_spinbox.setValue(px_w)
        else:
            px_h = max(min_px, min(max_px, self._layer_height_spinbox.value() / img_h))
            with block_signals(self._pixel_height_spinbox):
                self._pixel_height_spinbox.setValue(px_h)

        self._on_update_layer_property()

    @Slot()
    def _on_layer_width_changed(self) -> None:
        self._apply_physical_dimension_change(edited_width=True)

    @Slot()
    def _on_layer_height_changed(self) -> None:
        self._apply_physical_dimension_change(edited_width=False)

    @Slot()
    def _on_pixel_width_changed(self) -> None:
        self._sync_pixel_height_for_aspect_ratio(
            self._pixel_width_spinbox.value(),
            self._pixel_aspect_ratio_combo.currentText(),
        )
        self._on_update_layer_property()

    @Slot()
    def _on_pixel_aspect_ratio_changed(self) -> None:
        mode = self._pixel_aspect_ratio_combo.currentText()
        self._pixel_height_spinbox.setEnabled(mode == "Freeform")
        self._sync_pixel_height_for_aspect_ratio(self._pixel_width_spinbox.value(), mode)
        self._on_update_layer_property()

    @Slot()
    def _on_update_layer_property(self) -> None:
        """Slot to update the selected layer's properties from the property editor."""
        enabled = self.state is not None and self.state.selected_layer is not None
        self._property_editor.setEnabled(enabled)
        if enabled:
            properties = LayerProperties(
                position=(self._position_x_spinbox.value(), self._position_y_spinbox.value()),
                rotation=self._rotation_slider.value(),
                pixel_size=(self._pixel_width_spinbox.value(), self._pixel_height_spinbox.value()),
                visible=self._visible_checkbox.isChecked(),
                opacity=self._opacity_slider.value() / 100.0,
                name=self._name_edit.text(),
                pixel_aspect_ratio_mode=self._pixel_aspect_ratio_combo.currentText(),
            )
            self.state.set_layer_properties(self.state.selected_layer, properties)

            if self.canvas:
                self.canvas.recalculate_fixed_size()
            self.update()

    @Slot()
    def _on_update_embroidery_property(self) -> None:
        """Slot to update the selected layer's embroidery parameters from the editor."""
        if self.state is None:
            self._embroidery_params_editor.setEnabled(False)
            return

        selected_layer = self.state.selected_layer
        enabled = selected_layer is not None
        self._embroidery_params_editor.setEnabled(enabled)
        if not enabled:
            return

        embroidery_params = EmbroideryParameters(
            pull_compensation_mm=self._pull_compensation_spinbox.value(),
            max_stitch_length_mm=self._max_stitch_length_spinbox.value(),
            min_jump_stitch_length_mm=self._min_jump_stitch_length_spinbox.value(),
            odd_pixel_angle_degrees=self._odd_angle_spinbox.value(),
            even_pixel_angle_degrees=self._even_angle_spinbox.value(),
            fill_method=self._fill_method_combo.currentData(),
            fill_underlay=self._fill_underlay_checkbox.isChecked(),
            row_spacing_mm=self._row_spacing_spinbox.value(),
            cross_stitch_passes=self._cross_stitch_passes_spinbox.value(),
        )
        self.state.set_layer_embroidery_params(selected_layer, embroidery_params)

    def _update_embroidery_ui_state(self):
        """Updates the enabled state of embroidery widgets based on the selected fill method."""
        fill_method = self._fill_method_combo.currentData()
        enable_angles = fill_method in ("legacy_fill", "auto_fill")
        self._odd_angle_spinbox.setEnabled(enable_angles)
        self._even_angle_spinbox.setEnabled(enable_angles)
        self._fill_underlay_checkbox.setEnabled(enable_angles)
        self._row_spacing_spinbox.setEnabled(
            fill_method in ("auto_fill", "legacy_fill", "contour_fill", "circular_fill")
        )
        self._pull_compensation_spinbox.setEnabled(fill_method != "cross_stitch")
        self._cross_stitch_passes_spinbox.setEnabled(fill_method == "cross_stitch")

    @Slot()
    def _on_show_shortcuts_dialog(self) -> None:
        """Slot to show the keyboard shortcuts cheat-sheet dialog."""
        dialog = ShortcutsDialog(self)
        try:
            dialog.exec()
        finally:
            dispose_dialog(dialog)

    @Slot()
    def _on_show_about_dialog(self) -> None:
        """Slot to show the 'About' dialog."""
        dialog = AboutDialog()
        try:
            dialog.exec()
        finally:
            dispose_dialog(dialog)

    @Slot(QPointF)
    def _on_canvas_position_changed(self, position: QPointF):
        """Slot for when the canvas reports a change in a layer's position.

        Args:
            position: The new position of the layer.
        """
        # Avoid sending two Undo commands if only one can do it
        x = self._position_x_spinbox.value()
        y = self._position_y_spinbox.value()
        if position.x() == x and position.y() == y:
            return
        if position.x() == x and position.y() != y:
            self._position_y_spinbox.setValue(position.y())
        elif position.x() != x and position.y() == y:
            self._position_x_spinbox.setValue(position.x())
        else:
            # Both X and Y are different. Block signals on one to avoid triggering two "updates"
            with block_signals(self._position_y_spinbox):
                self._position_y_spinbox.setValue(position.y())
                self._position_x_spinbox.setValue(position.x())

    @Slot(object, object, object, object)
    def _on_canvas_cursor_position_changed(
        self, x_mm: float | None, y_mm: float | None, col: int | None, row: int | None
    ):
        """Updates the status bar with the current cursor position and stitch info."""
        self._last_cursor_coords = (x_mm, y_mm, col, row)
        self._refresh_cursor_status_label()

    @Slot(object)
    def _on_canvas_stitch_hovered(self, info: StitchInspectionResult | None) -> None:
        """Updates hovered stitch telemetry in the status bar."""
        self._hovered_stitch_info = info
        self._refresh_cursor_status_label()

    def _refresh_cursor_status_label(self) -> None:
        x_mm, y_mm, col, row = self._last_cursor_coords
        coord_text = ""
        if x_mm is not None and y_mm is not None:
            coord_text = f"X: {x_mm:.1f} mm, Y: {y_mm:.1f} mm"
            if col is not None and row is not None:
                coord_text += f" (Col: {col}, Row: {row})"

        info = self._hovered_stitch_info
        if info is None:
            self._cursor_position_label.setText(coord_text)
            return

        layer_name = ""
        part_name = ""
        if self.state is not None and info.layer_uuid:
            layer_obj = self.state.get_layer_for_uuid(info.layer_uuid)
            if layer_obj is not None:
                layer_name = layer_obj.name
                if info.partition_uuid:
                    part_obj = layer_obj.partitions.get(info.partition_uuid)
                    if part_obj is not None:
                        part_name = part_obj.name

        scope = " / ".join(part for part in (layer_name, part_name) if part)
        underlay_tag = " [Underlay]" if info.is_underlay else ""
        stitch_text = (
            f"Stitch #{info.stitch_index:,}/{info.total_stitches:,} · "
            f"{info.thread_name} ({info.color_hex.upper()}) · {info.length_mm:.1f} mm"
        )
        if scope:
            stitch_text += f" · {scope}"
        stitch_text += underlay_tag

        self._cursor_position_label.setText(
            f"{coord_text}  |  {stitch_text}" if coord_text else stitch_text
        )

    @classmethod
    def _extract_droppable_paths(cls, mime_data: QMimeData | None) -> list[str]:
        """Returns local file paths from ``mime_data`` with supported extensions."""
        if mime_data is None or not mime_data.hasUrls():
            return []
        valid: list[str] = []
        allowed = DROPPABLE_PROJECT_EXTENSIONS | DROPPABLE_IMAGE_EXTENSIONS
        for url in mime_data.urls():
            if not url.isLocalFile():
                continue
            local_path = url.toLocalFile()
            if not local_path:
                continue
            _, ext = os.path.splitext(local_path)
            if ext.lower() in allowed:
                valid.append(local_path)
        return valid

    @override
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._extract_droppable_paths(event.mimeData()):
            event.acceptProposedAction()
            return
        event.ignore()

    @override
    def dropEvent(self, event: QDropEvent) -> None:
        paths = self._extract_droppable_paths(event.mimeData())
        if not paths:
            event.ignore()
            return

        drop_pt = event.position().toPoint()
        image_offset_idx = 0
        for path in paths:
            _, ext = os.path.splitext(path)
            if ext.lower() in DROPPABLE_PROJECT_EXTENSIONS:
                self._open_filename(path)
                continue

            doc = self.active_document
            if doc is None:
                self.open_file(path)
                continue

            drop_pos_mm: tuple[float, float] | None = None
            canvas = doc.canvas
            if canvas is not None:
                canvas_local = canvas.mapFrom(self, drop_pt)
                if canvas.rect().contains(canvas_local):
                    world_pt = canvas.screen_to_world(QPointF(canvas_local))
                    stagger = image_offset_idx * 5.0
                    drop_pos_mm = (world_pt.x() + stagger, world_pt.y() + stagger)
            self._import_image_layer_into_doc(doc, path, drop_pos_mm)
            image_offset_idx += 1

        event.acceptProposedAction()

    def _import_image_layer_into_doc(
        self,
        doc: Document,
        filename: str,
        center_pos_mm: tuple[float, float] | None = None,
    ) -> None:
        try:
            layer = ImageLayer(filename)
        except ValueError:
            logger.warning("Could not open image file: %s", filename)
            QMessageBox.warning(
                self,
                self.tr("Error"),
                self.tr("Could not open image file: {}").format(filename),
            )
            return

        layer.name = _default_image_layer_name(filename, len(doc.state.layers) + 1)
        if center_pos_mm is not None:
            orig_w = layer.image.width() * layer.pixel_size.width()
            orig_h = layer.image.height() * layer.pixel_size.height()
            props = copy.deepcopy(layer.properties)
            props.position = (
                max(-1000.0, min(1000.0, round(center_pos_mm[0] - orig_w * 0.5, 2))),
                max(-1000.0, min(1000.0, round(center_pos_mm[1] - orig_h * 0.5, 2))),
            )
            layer.properties = props

        self._parse_layer_asynchronously(
            layer,
            QColor(doc.state.canvas_background_color),
            lambda layer_obj: doc.state.add_layer(layer_obj),
        )

    def _build_layer_context_menu(self, layer: Layer) -> tuple[QMenu, dict[QAction, str]]:
        """Build a context menu for ``layer`` and return dynamic action tags."""
        menu = QMenu(self)
        dynamic_tags: dict[QAction, str] = {}

        if isinstance(layer, ImageLayer):
            menu.addAction(self._edit_layer_pixels_action)
        elif isinstance(layer, TextLayer):
            edit_text_act = menu.addAction(self.tr("Edit Text..."))
            dynamic_tags[edit_text_act] = "edit_text"

        menu.addSeparator()
        menu.addAction(self._duplicate_layer_action)
        menu.addAction(self._fit_to_hoop_action)
        menu.addAction(self._flip_horizontal_action)
        menu.addAction(self._flip_vertical_action)
        vis_label = self.tr("Hide Layer") if layer.visible else self.tr("Show Layer")
        vis_act = menu.addAction(vis_label)
        dynamic_tags[vis_act] = "toggle_visible"
        menu.addSeparator()
        menu.addAction(self._delete_layer_action)
        return menu, dynamic_tags

    def _build_empty_canvas_context_menu(self) -> QMenu:
        """Build a context menu when right-clicking empty canvas space."""
        menu = QMenu(self)
        menu.addAction(self._add_image_layer_action)
        menu.addAction(self._add_text_layer_action)
        menu.addSeparator()
        menu.addAction(self._zoom_fit_action)
        menu.addAction(self._zoom_reset_action)
        return menu

    def _exec_layer_context_menu(self, layer: Layer, global_pos: QPoint) -> None:
        menu, dynamic_tags = self._build_layer_context_menu(layer)
        chosen = menu.exec(global_pos)
        tag = dynamic_tags.get(chosen)
        if tag == "edit_text":
            self._process_double_click_on_layer(layer.uuid)
        elif tag == "toggle_visible" and self.state is not None:
            props = copy.deepcopy(layer.properties)
            props.visible = not layer.visible
            self.state.set_layer_properties(layer, props)

    @Slot(object, object)
    def _on_canvas_context_menu(self, global_pos: QPoint, layer_uuid: str | None) -> None:
        if self.state is None:
            return
        if layer_uuid:
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is not None:
                self._exec_layer_context_menu(layer, global_pos)
                return
        self._build_empty_canvas_context_menu().exec(global_pos)

    @Slot(QPoint)
    def _on_layer_list_context_menu(self, pos: QPoint) -> None:
        if self.state is None:
            return
        item = self._layer_list.itemAt(pos)
        if item is not None:
            self._layer_list.setCurrentItem(item)
            layer = self.state.get_layer_for_uuid(item.data(Qt.UserRole))
            if layer is not None:
                self._exec_layer_context_menu(layer, self._layer_list.viewport().mapToGlobal(pos))
                return
        menu = QMenu(self)
        menu.addAction(self._add_image_layer_action)
        menu.addAction(self._add_text_layer_action)
        menu.exec(self._layer_list.viewport().mapToGlobal(pos))

    @Slot(QPoint)
    def _on_partition_list_context_menu(self, pos: QPoint) -> None:
        if self.state is None or self.state.selected_layer is None:
            return
        item = self._partition_list.itemAt(pos)
        if item is None:
            return
        self._partition_list.setCurrentItem(item)
        menu = QMenu(self)
        menu.addAction(self._edit_partition_action)
        menu.addAction(self._change_partition_color_action)
        menu.addAction(self._optimize_all_partitions_action)
        menu.addAction(self._reorder_partitions_action)
        menu.addSeparator()
        menu.addAction(self._delete_partition_action)
        menu.exec(self._partition_list.viewport().mapToGlobal(pos))

    @Slot(str)
    def _on_canvas_layer_selection_changed(self, layer_uuid: str):
        """Slot for when the canvas reports a change in the selected layer.

        Args:
            layer_uuid: The UUID of the newly selected layer.
        """
        for i in range(self._layer_list.count()):
            item = self._layer_list.item(i)
            if item.data(Qt.UserRole) == layer_uuid:
                self._layer_list.setCurrentRow(i)
                break

    @Slot(str)
    def _on_canvas_layer_double_clicked(self, layer_uuid: str):
        """Slot for when a layer is double-clicked on the canvas.

        Args:
            layer_uuid: The UUID of the double-clicked layer.
        """
        if self.state is None:
            return
        self._process_double_click_on_layer(layer_uuid)

    @Slot()
    def _on_state_layer_property_changed(self, layer: Layer):
        """Slot for when a layer's properties change in the application state.

        Args:
            layer: The layer whose properties have changed.
        """
        if self.state is None:
            logger.warning("Unexpected state. Should not be none")
            return

        item = self._find_layer_list_item(layer.uuid)
        if item is not None:
            with block_signals(self._layer_list):
                self._sync_layer_list_item(item, layer)

        if self.state.selected_layer == layer:
            self._populate_property_editor(layer.properties)

        self._refresh_active_stitch_plan()
        self._update_qactions()
        if self.canvas:
            self.canvas.recalculate_fixed_size()
        self.update()

    def _refresh_active_stitch_plan(self) -> None:
        """Refresh the active document's stitch plan and status-bar telemetry."""
        doc = self.active_document
        if self.state is None or doc is None:
            return
        doc.stitch_cache.request_plan(self.state)
        self._update_stitch_telemetry_label()

    def _flush_active_stitch_plan(self) -> StitchPlan | None:
        """Synchronously flush dirty stitch layers and sync player & status-bar telemetry.

        Returns:
            The flushed ``StitchPlan``, or None if no active document or state
            is loaded.
        """
        doc = self.active_document
        if self.state is None or doc is None:
            return None
        plan = doc.stitch_cache.ensure_up_to_date(self.state)
        doc.stitch_player.set_plan(plan)
        if doc.stitch_player_visible:
            doc.canvas.stitch_limit = doc.stitch_player.current_stitch
        self._update_stitch_telemetry_label()
        return plan

    @Slot(Layer)
    def _on_state_layer_embroidery_params_changed(self, layer: Layer) -> None:
        """Sync embroidery editor widgets cleanly when layer embroidery params mutate."""
        if self.state is None:
            return

        if self.state.selected_layer == layer:
            self._populate_embroidery_editor(layer.embroidery_params)
        self._refresh_active_stitch_plan()
        if self.canvas:
            self.canvas.update()

    @Slot()
    def _on_state_state_property_changed(
        self, flag: StatePropertyFlags, properties: StateProperties
    ):
        """Slot for when a global state property changes.

        Args:
            flag: The flag indicating which property changed.
            properties: The updated state properties object.
        """
        if flag not in [
            StatePropertyFlags.HOOP_SIZE,
            StatePropertyFlags.ZOOM_FACTOR,
            StatePropertyFlags.SELECTED_LAYER_UUID,
            StatePropertyFlags.HOOP_VISIBLE,
            StatePropertyFlags.HOOP_COLOR,
            StatePropertyFlags.CANVAS_BACKGROUND_COLOR,
            StatePropertyFlags.PARTITION_FOREGROUND_COLOR,
            StatePropertyFlags.PARTITION_BACKGROUND_COLOR,
        ]:
            return

        if flag == StatePropertyFlags.HOOP_SIZE:
            self._refresh_active_stitch_plan()
        elif flag == StatePropertyFlags.HOOP_VISIBLE:
            with block_signals(self._show_hoop_action):
                self._show_hoop_action.setChecked(properties.hoop_visible)

        if self.canvas:
            if flag in [
                StatePropertyFlags.HOOP_SIZE,
                StatePropertyFlags.HOOP_VISIBLE,
                StatePropertyFlags.HOOP_COLOR,
                StatePropertyFlags.CANVAS_BACKGROUND_COLOR,
                StatePropertyFlags.PARTITION_FOREGROUND_COLOR,
                StatePropertyFlags.PARTITION_BACKGROUND_COLOR,
            ]:
                self.canvas.on_preferences_updated()

            if flag == StatePropertyFlags.HOOP_SIZE or flag == StatePropertyFlags.ZOOM_FACTOR:
                self.canvas.recalculate_fixed_size()
                self.canvas.update()
                self.update()
                if flag == StatePropertyFlags.ZOOM_FACTOR:
                    self._update_zoom_status_label()
            else:
                self.canvas.update()

    @Slot()
    def _on_state_layer_added(self, layer: Layer):
        """Slot for when a layer is added to the application state.

        Args:
            layer: The newly added layer.
        """
        item = self._create_layer_list_item(layer)

        with block_signals(self._layer_list):
            self._layer_list.addItem(item)

        with block_signals(self._partition_list):
            for partition_key, partition in layer.partitions.items():
                item = _create_partition_list_item(partition_key, partition)
                self._partition_list.addItem(item)

        # Order matters: first layer, then partition
        # Triggers on_layer_item_changed
        self._layer_list.setCurrentRow(len(self.state.layers) - 1)
        # Triggers on_change_partition
        if len(layer.partitions) > 0:
            self._partition_list.setCurrentRow(0)

        self._refresh_active_stitch_plan()
        self._update_statusbar()
        self._update_qactions()
        if self.canvas:
            self.canvas.recalculate_fixed_size()
        self.update()

    @Slot()
    def _on_state_layer_removed(self, layer: Layer):
        """Slot for when a layer is removed from the application state.

        Args:
            layer: The removed layer.
        """
        # Clear the "partitions"
        with block_signals(self._partition_list):
            self._partition_list.clear()

        # Remove it from the widget
        index = -1
        for index in range(self._layer_list.count()):
            item = self._layer_list.item(index)
            if item.data(Qt.UserRole) == layer.uuid:
                break
        if index != -1:
            self._layer_list.takeItem(index)
        else:
            logger.warning("Failed to delete layer from list %s", layer.name)

        # _partition_list should get auto-populated
        # by _on_layer_current_item_changed
        self._refresh_active_stitch_plan()
        self._update_statusbar()
        self._update_qactions()
        if self.canvas:
            self.canvas.recalculate_fixed_size()
        self.update()

    @Slot(Layer)
    def _on_state_layer_partitions_changed(self, layer: Layer):
        """Slot for when a layer's partitions are reordered.

        Args:
            layer: The layer whose partitions were reordered.
        """
        self._refresh_active_stitch_plan()
        if self.state is None or self.state.selected_layer != layer:
            if self.canvas:
                self.canvas.update()
            return
        self._populate_partitions(layer)
        # because a "_on_layer_current_item_changed" should be triggered by "_layer_list.takeItem()"

        self._update_statusbar()
        self._update_qactions()
        if self.canvas:
            self.canvas.recalculate_fixed_size()
            self.canvas.update()

    @Slot()
    def _on_state_layers_reordered(self):
        """Slot for when layers are reordered in the application state."""
        # Save selection
        selected_uuid = self.state.selected_layer_uuid

        with block_signals(self._layer_list):
            self._layer_list.clear()
            for layer in self.state.layers:
                item = self._create_layer_list_item(layer)
                self._layer_list.addItem(item)
                if layer.uuid == selected_uuid:
                    item.setSelected(True)
                    self._layer_list.setCurrentItem(item)

        self._refresh_active_stitch_plan()
        if self.canvas:
            self.canvas.update()

    @Slot(Layer, Partition)
    def _on_state_partition_route_updated(self, layer: Layer, partition: Partition):
        """Slot for when a partition's route is updated.

        Args:
            layer: The layer containing the partition.
            partition: The partition whose route was updated.
        """
        self._refresh_active_stitch_plan()
        if self.state is None or self.state.selected_layer != layer:
            if self.canvas:
                self.canvas.update()
            return

        for idx in range(self._partition_list.count()):
            item = self._partition_list.item(idx)
            part_key = item.data(Qt.ItemDataRole.UserRole)
            if layer.partitions.get(part_key) is partition:
                item.setText(_format_partition_label(partition))
                item.setToolTip(_format_partition_tooltip(partition))
                break

        if self.canvas:
            self.canvas.update()

    @Slot()
    def _on_state_layer_pixels_changed(self, layer: Layer):
        """Slot for when a layer's pixel data has changed.

        Args:
            layer: The layer whose pixels have changed.
        """
        with block_signals(self._layer_list):
            item = self._find_layer_list_item(layer.uuid)
            if item is not None:
                self._update_layer_list_item_icon(item, layer)

        item = self._layer_list.currentItem()
        if item and item.data(Qt.UserRole) == layer.uuid:
            self._populate_partitions(layer)
            self._sync_physical_size_spinboxes(layer)

        self._refresh_active_stitch_plan()
        self._update_statusbar()
        if self.canvas:
            self.canvas.recalculate_fixed_size()
        self.update()

    @Slot()
    def _on_canvas_mode_move(self):
        """Switches the canvas to 'Move' mode."""
        self._canvas_mode_move_action.setChecked(True)
        if self.canvas:
            self.canvas.mode = Canvas.Mode.MOVE

    def _edit_layer_pixels(self, layer: ImageLayer):
        dialog = PixelEditorDialog(
            layer.image,
            self,
            has_custom_routing=layer.has_custom_routing,
        )
        new_image = None
        try:
            if dialog.exec() == QDialog.Accepted:
                new_image = dialog.get_image()
        finally:
            dispose_dialog(dialog)
        if new_image is not None and new_image != layer.image:
            temp_layer = ImageLayer(new_image)

            def on_parsing_finished(parsed_layer):
                self.state.update_layer_image_and_partitions(
                    layer, new_image, parsed_layer.partitions
                )

            self._parse_layer_asynchronously(
                temp_layer, QColor(self.state.canvas_background_color), on_parsing_finished
            )

    @Slot()
    def _on_edit_layer_pixels(self):
        """Slot to edit the pixels of the selected image layer."""
        if self.state is None:
            return
        layer = self.state.selected_layer
        if isinstance(layer, ImageLayer):
            self._edit_layer_pixels(layer)

    @property
    def active_document(self) -> Document | None:
        """Currently selected `Document` tab, or `None` when no document is open."""
        if self._tab_widget.count() == 0:
            return None
        return self._tab_widget.currentWidget()

    @property
    def state(self) -> State | None:
        """Active document `State`, or `None` when no document is open."""
        doc = self.active_document
        return doc.state if doc else None

    @property
    def canvas(self) -> Canvas | None:
        """Active document `Canvas` widget, or `None` when no document is open."""
        doc = self.active_document
        return doc.canvas if doc else None

    def _create_document(self, state: State | None = None, filename: str | None = None) -> Document:
        doc = Document(state, filename)

        # Register undo stack before adding/selecting the tab so currentChanged sees it.
        self._undo_group.addStack(doc.state.undo_stack)
        doc.state.undo_stack.indexChanged.connect(self._on_undo_stack_index_changed)
        doc.state.undo_stack.cleanChanged.connect(lambda: self._on_document_clean_changed(doc))

        self._tab_widget.addTab(doc, "")
        self._tab_widget.setCurrentWidget(doc)
        self._update_tab_title(self._tab_widget.indexOf(doc))
        self._sync_central_stack()

        return doc

    def _parse_layer_asynchronously(
        self,
        layer: Layer,
        background_color: QColor | None,
        callback: Callable[[Layer], None],
        error_callback: Callable[[str], None] | None = None,
    ) -> None:
        self.statusBar().showMessage(self.tr("Analyzing image..."))
        self.setEnabled(False)

        worker = ParseImageWorker(layer.image, background_color)
        self._active_workers.add(worker)

        def on_finished(partitions: dict[str, Partition]) -> None:
            self._active_workers.discard(worker)
            layer._partitions = partitions
            self.statusBar().clearMessage()
            self.setEnabled(True)
            callback(layer)

        def on_error(err: str) -> None:
            self._active_workers.discard(worker)
            self.statusBar().showMessage(self.tr("Error analyzing image: ") + str(err), 5000)
            self.setEnabled(True)
            if error_callback is not None:
                error_callback(str(err))

        worker.signals.finished.connect(on_finished, Qt.QueuedConnection)
        worker.signals.error.connect(on_error, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(worker)

    def _on_tab_close_requested(self, index: int):
        widget = self._tab_widget.widget(index)
        if isinstance(widget, Document):
            if self._maybe_abort_operation_if_dirty(widget):
                return
            if self._connected_doc is widget:
                self._disconnect_document_signals(widget)
                self._connected_doc = None
            widget.cleanup()
            self._undo_group.removeStack(widget.state.undo_stack)
            self._tab_widget.removeTab(index)
            widget.deleteLater()
            self._sync_central_stack()
            if self._tab_widget.count() == 0:
                self._update_window_title()
                self._update_qactions()
                self._update_statusbar()
                self._refresh_docks()

    def _on_current_document_changed(self, index: int):
        # Disconnect previous and pause background simulation cleanly
        if self._connected_doc:
            self._connected_doc.set_active(False)
            self._disconnect_document_signals(self._connected_doc)
            self._connected_doc = None

        doc = self.active_document
        self._hovered_stitch_info = None
        self._last_cursor_coords = (None, None, None, None)
        self._refresh_cursor_status_label()
        if doc:
            self._connect_document_signals(doc)
            self._connected_doc = doc
            self._undo_group.setActiveStack(doc.state.undo_stack)
            self._undo_view.setStack(doc.state.undo_stack)  # Update undo view for active stack
            doc.set_active(True)
        else:
            self._property_editor.setEnabled(False)
            self._embroidery_params_editor.setEnabled(False)

        self._update_window_title()
        self._update_qactions()
        self._update_statusbar()
        self._refresh_active_stitch_plan()
        self._refresh_docks()
        self._sync_central_stack()

        # Ensure canvas has focus if possible, or update other UI related to active canvas

    def _refresh_docks(self):
        """Refreshes all docks based on the current active state."""
        with block_signals(self._layer_list):
            self._layer_list.clear()
        with block_signals(self._partition_list):
            self._partition_list.clear()

        if self.state:
            # Populate Layers
            selected_layer = self.state.selected_layer
            with block_signals(self._layer_list):
                for layer in self.state.layers:
                    item = self._create_layer_list_item(layer)
                    self._layer_list.addItem(item)
                    if selected_layer and layer.uuid == selected_layer.uuid:
                        self._layer_list.setCurrentItem(item)

            # Ensure a layer is selected if possible
            if not selected_layer and self.state.layers:
                # Default to the top layer (last in list)
                selected_layer = self.state.layers[-1]
                self.state.selected_layer_uuid = selected_layer.uuid

                # Update UI selection to match
                # Find the item corresponding to this uuid
                for i in range(self._layer_list.count()):
                    item = self._layer_list.item(i)
                    if item.data(Qt.UserRole) == selected_layer.uuid:
                        with block_signals(self._layer_list):
                            self._layer_list.setCurrentItem(item)
                        break

            # Populate Partitions (triggered by selection or manual)
            if selected_layer:
                self._populate_partitions(selected_layer)
                # Since signals were blocked, we must manually update the UI for the selected layer
                self._property_editor.setEnabled(True)
                self._embroidery_params_editor.setEnabled(True)
                self._populate_property_editor(selected_layer.properties)
                self._populate_embroidery_editor(selected_layer.embroidery_params)
            else:
                self._property_editor.setEnabled(False)
                self._embroidery_params_editor.setEnabled(False)

        # Update properties dock state
        self._update_qactions()

    def set_mcp_server_thread(self, server_thread: "McpServerThread") -> None:
        """Registers the background MCP server thread for clean shutdown on close."""
        self._mcp_server_thread = server_thread
        server_thread.server_error.connect(self._on_mcp_server_error)

    @Slot(str)
    def _on_mcp_server_error(self, message: str) -> None:
        self._mcp_server_thread = None
        QMessageBox.warning(self, self.tr("MCP Server Error"), message)

    def setup_mcp_bridge(self, bridge: McpBridge) -> None:
        """Connects main-thread UI slots to signals emitted by the MCP bridge."""
        self._mcp_bridge = bridge
        bridge.get_project_info_requested.connect(self._on_mcp_get_project_info)
        bridge.get_layer_details_requested.connect(self._on_mcp_get_layer_details)
        bridge.get_layer_image_requested.connect(self._on_mcp_get_layer_image)
        bridge.get_partition_route_requested.connect(self._on_mcp_get_partition_route)
        bridge.find_auto_path_requested.connect(self._on_mcp_find_auto_path)
        bridge.add_layer_requested.connect(self._on_mcp_add_layer)
        bridge.delete_layer_requested.connect(self._on_mcp_delete_layer)
        bridge.duplicate_layer_requested.connect(self._on_mcp_duplicate_layer)
        bridge.fit_layer_to_hoop_requested.connect(self._on_mcp_fit_layer_to_hoop)
        bridge.set_layer_properties_requested.connect(self._on_mcp_set_layer_properties)
        bridge.set_layer_embroidery_params_requested.connect(
            self._on_mcp_set_layer_embroidery_params
        )
        bridge.set_partition_route_requested.connect(self._on_mcp_set_partition_route)
        bridge.optimize_partition_route_requested.connect(self._on_mcp_optimize_partition_route)
        bridge.delete_partition_requested.connect(self._on_mcp_delete_partition)
        bridge.update_layer_partitions_requested.connect(self._on_mcp_update_layer_partitions)
        bridge.undo_requested.connect(self._on_mcp_undo)
        bridge.redo_requested.connect(self._on_mcp_redo)
        bridge.set_project_properties_requested.connect(self._on_mcp_set_project_properties)
        bridge.get_stitch_plan_summary_requested.connect(self._on_mcp_get_stitch_plan_summary)
        bridge.export_embroidery_requested.connect(self._on_mcp_export_embroidery)
        bridge.render_stitch_preview_requested.connect(self._on_mcp_render_stitch_preview)

    def _dispatch_mcp_future(
        self,
        future: Future,
        handler: Callable[[], dict[str, object] | None],
    ) -> None:
        """Runs a main-thread MCP handler and forwards return values or exceptions to `future`."""
        try:
            result = handler()
            if result is not None and not future.done():
                future.set_result(result)
        except Exception as exc:  # noqa: BLE001
            # Cross-thread Future must receive any main-thread handler exception.
            if not future.done():
                future.set_exception(exc)

    def _require_layer_for_mcp(
        self, layer_uuid: str
    ) -> tuple[Layer | None, dict[str, object] | None]:
        if self.state is None:
            return None, {"success": False, "error": "No project loaded"}
        layer = self.state.get_layer_for_uuid(layer_uuid)
        if layer is None:
            return None, {"success": False, "error": f"Layer {layer_uuid} not found"}
        return layer, None

    def _require_partition_for_mcp(
        self, layer_uuid: str, partition_uuid: str
    ) -> tuple[Layer | None, Partition | None, dict[str, object] | None]:
        layer, err = self._require_layer_for_mcp(layer_uuid)
        if err is not None or layer is None:
            return None, None, err
        partition = layer.partitions.get(partition_uuid)
        if partition is None:
            return (
                None,
                None,
                {
                    "success": False,
                    "error": f"Partition {partition_uuid} not found in layer {layer_uuid}",
                },
            )
        return layer, partition, None

    def _mcp_get_project_info(self) -> dict[str, object]:
        if self.state is None:
            return {"success": False, "error": "No project loaded"}
        layers = [
            {
                "uuid": layer.uuid,
                "name": layer.name,
                "type": "text" if isinstance(layer, TextLayer) else "image",
                "visible": layer.visible,
            }
            for layer in self.state.layers
        ]
        return {
            "success": True,
            "project_filename": self.state.project_filename,
            "hoop_size": self.state.hoop_size,
            "hoop_visible": self.state.hoop_visible,
            "hoop_color": self.state.hoop_color,
            "canvas_background_color": self.state.canvas_background_color,
            "partition_foreground_color": self.state.partition_foreground_color,
            "partition_background_color": self.state.partition_background_color,
            "zoom_factor": self.state.zoom_factor,
            "selected_layer_uuid": self.state.selected_layer_uuid,
            "layers": layers,
        }

    @Slot(Future)
    def _on_mcp_get_project_info(self, future: Future) -> None:
        self._dispatch_mcp_future(future, self._mcp_get_project_info)

    @Slot(str, Future)
    def _on_mcp_get_layer_details(self, layer_uuid: str, future: Future) -> None:
        def run() -> dict[str, object]:
            layer, err = self._require_layer_for_mcp(layer_uuid)
            if err is not None or layer is None:
                return err or {"success": False, "error": "No project loaded"}
            partitions = [
                {"uuid": p_uuid, "name": partition.name, "color": partition.color}
                for p_uuid, partition in layer.partitions.items()
            ]
            res: dict[str, object] = {
                "success": True,
                "uuid": layer.uuid,
                "name": layer.name,
                "type": "text" if isinstance(layer, TextLayer) else "image",
                "visible": layer.visible,
                "opacity": layer.opacity,
                "position": (layer.position.x(), layer.position.y()),
                "rotation": layer.rotation,
                "pixel_size": (layer.pixel_size.width(), layer.pixel_size.height()),
                "pixel_aspect_ratio_mode": layer.pixel_aspect_ratio_mode,
                "embroidery_params": asdict(layer.embroidery_params),
                "partitions": partitions,
            }
            if isinstance(layer, TextLayer):
                res["text"] = layer.text
                res["font_name"] = layer.font_name
                res["color_name"] = layer.color_name
            return res

        self._dispatch_mcp_future(future, run)

    @Slot(str, Future)
    def _on_mcp_get_layer_image(self, layer_uuid: str, future: Future) -> None:
        def run() -> dict[str, object]:
            layer, err = self._require_layer_for_mcp(layer_uuid)
            if err is not None or layer is None:
                return err or {"success": False, "error": "No project loaded"}
            return {
                "success": True,
                "image_base64": qimage_to_base64_string(layer.image, "PNG") or "",
                "width": layer.image.width(),
                "height": layer.image.height(),
            }

        self._dispatch_mcp_future(future, run)

    @Slot(str, str, Future)
    def _on_mcp_get_partition_route(
        self, layer_uuid: str, partition_uuid: str, future: Future
    ) -> None:
        def run() -> dict[str, object]:
            _layer, partition, err = self._require_partition_for_mcp(layer_uuid, partition_uuid)
            if err is not None or partition is None:
                return err or {"success": False, "error": "No project loaded"}

            shapes: list[dict[str, object]] = []
            for shape in partition.route:
                if isinstance(shape, Rect):
                    shapes.append({"type": "rect", "x": shape.x, "y": shape.y})
                elif isinstance(shape, Path):
                    shapes.append(
                        {"type": "path", "points": [{"x": p.x, "y": p.y} for p in shape.path]}
                    )
            return {"success": True, "shapes": shapes}

        self._dispatch_mcp_future(future, run)

    @Slot(str, str, int, int, int, int, bool, bool, Future)
    def _on_mcp_find_auto_path(
        self,
        layer_uuid: str,
        partition_uuid: str,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        use_weights: bool,
        simplify: bool,
        future: Future,
    ) -> None:
        def run() -> dict[str, object]:
            layer, partition, err = self._require_partition_for_mcp(layer_uuid, partition_uuid)
            if err is not None or layer is None or partition is None:
                return err or {"success": False, "error": "No project loaded"}

            color_int = int(partition.color.lstrip("#"), 16)
            path_finder = PathFinder(layer.image)
            path_nodes = path_finder.find_shortest_pixel_path(
                color_int, (start_x, start_y), (end_x, end_y), use_weights=use_weights
            )
            if not path_nodes:
                return {"success": False, "error": "No path found"}

            trimmed = path_finder.remove_redundant_points_from_start_and_end_nodes(path_nodes)
            if simplify:
                points = path_finder.simplify_path_to_points(trimmed)
            else:
                points = [Point(n[0], n[1]) for n in trimmed]

            return {"success": True, "points": [{"x": p.x, "y": p.y} for p in points]}

        self._dispatch_mcp_future(future, run)

    def _build_mcp_layer(
        self, args: dict[str, object]
    ) -> tuple[Layer | None, dict[str, object] | None]:
        filepath = args.get("filepath")
        text = args.get("text")

        if filepath is not None:
            if not isinstance(filepath, str) or not filepath.strip():
                return None, {"success": False, "error": "Invalid image file path"}
            try:
                layer = ImageLayer(filepath)
            except ValueError:
                return None, {"success": False, "error": f"Failed to load image from {filepath}"}
            layer.name = os.path.basename(filepath) or "Image Layer"
            return layer, None

        if text is None:
            return None, {"success": False, "error": "Must provide either 'filepath' or 'text'"}

        if not isinstance(text, str) or not text:
            return None, {"success": False, "error": "text must be a non-empty string"}
        font_name = args.get("font_name") or ":/fonts/petscii-charset.bin"
        color_name = args.get("color_name") or "#000000"
        if not isinstance(font_name, str) or not font_name.strip():
            return None, {"success": False, "error": "Invalid font_name"}
        if not isinstance(color_name, str) or not QColor(color_name).isValid():
            return None, {"success": False, "error": f"Invalid color {color_name!r}"}
        try:
            return TextLayer(text, font_name, color_name), None
        except (OSError, TypeError, ValueError) as exc:
            return None, {"success": False, "error": str(exc)}

    @Slot(dict, Future)
    def _on_mcp_add_layer(self, args: dict, future: Future) -> None:
        def run() -> dict[str, object] | None:
            target_state = self.state
            if target_state is None:
                return {"success": False, "error": "No project loaded"}

            layer, err = self._build_mcp_layer(args)
            if err is not None or layer is None:
                return err

            def on_added(layer_obj: Layer) -> None:
                if future.done():
                    return
                if self.state is not target_state:
                    future.set_result(
                        {
                            "success": False,
                            "error": "Active project changed before layer parsing completed",
                        }
                    )
                    return
                target_state.add_layer(layer_obj)
                future.set_result({"success": True, "layer_uuid": layer_obj.uuid})

            def on_parse_error(parse_err: str) -> None:
                if not future.done():
                    future.set_result(
                        {"success": False, "error": f"Failed to parse layer: {parse_err}"}
                    )

            self._parse_layer_asynchronously(
                layer,
                QColor(target_state.canvas_background_color),
                on_added,
                error_callback=on_parse_error,
            )
            return None

        self._dispatch_mcp_future(future, run)

    @Slot(str, Future)
    def _on_mcp_delete_layer(self, layer_uuid: str, future: Future) -> None:
        def run() -> dict[str, object]:
            layer, err = self._require_layer_for_mcp(layer_uuid)
            if err is not None or layer is None or self.state is None:
                return err or {"success": False, "error": "No project loaded"}
            self.state.delete_layer(layer)
            return {"success": True}

        self._dispatch_mcp_future(future, run)

    @Slot(str, Future)
    def _on_mcp_duplicate_layer(self, layer_uuid: str, future: Future) -> None:
        def run() -> dict[str, object]:
            layer, err = self._require_layer_for_mcp(layer_uuid)
            if err is not None or layer is None or self.state is None:
                return err or {"success": False, "error": "No project loaded"}
            self.state.duplicate_layer(layer)
            return {"success": True, "layer_uuid": self.state.selected_layer_uuid}

        self._dispatch_mcp_future(future, run)

    @Slot(str, Future)
    def _on_mcp_fit_layer_to_hoop(self, layer_uuid: str, future: Future) -> None:
        def run() -> dict[str, object]:
            layer, err = self._require_layer_for_mcp(layer_uuid)
            if err is not None or layer is None or self.state is None:
                return err or {"success": False, "error": "No project loaded"}
            self.state.fit_layer_to_hoop(layer)
            return {"success": True}

        self._dispatch_mcp_future(future, run)

    def _validate_mcp_layer_properties(
        self, layer: Layer, props: dict[str, object]
    ) -> tuple[LayerProperties | None, str | None]:
        new_props = copy.deepcopy(layer.properties)

        if "position" in props:
            pos = props["position"]
            if (
                not isinstance(pos, (list, tuple))
                or len(pos) != 2
                or not all(_is_finite_number(v) for v in pos)
            ):
                return None, "position must be a 2-tuple of finite numbers"
            new_props.position = (float(pos[0]), float(pos[1]))
        if "rotation" in props:
            rot = props["rotation"]
            if not _is_strict_int(rot) or not (0 <= rot <= 360):
                return None, "rotation must be an integer in [0, 360]"
            new_props.rotation = int(rot)
        if "opacity" in props:
            opacity = props["opacity"]
            if not _is_finite_number(opacity) or not (0.0 <= float(opacity) <= 1.0):
                return None, "opacity must be a finite number in [0.0, 1.0]"
            new_props.opacity = float(opacity)
        if "visible" in props:
            vis = props["visible"]
            if not isinstance(vis, bool):
                return None, "visible must be a boolean"
            new_props.visible = vis
        if "name" in props:
            name = props["name"]
            if not isinstance(name, str):
                return None, "name must be a string"
            new_props.name = name
        if "pixel_size" in props:
            ps = props["pixel_size"]
            if (
                not isinstance(ps, (list, tuple))
                or len(ps) != 2
                or not all(_is_finite_number(v) and float(v) > 0.0 for v in ps)
            ):
                return None, "pixel_size must be a 2-tuple of finite numbers > 0.0"
            new_props.pixel_size = (float(ps[0]), float(ps[1]))
        if "pixel_aspect_ratio_mode" in props:
            mode = props["pixel_aspect_ratio_mode"]
            if not isinstance(mode, str) or mode not in VALID_PIXEL_ASPECT_RATIO_MODES:
                allowed = ", ".join(sorted(VALID_PIXEL_ASPECT_RATIO_MODES))
                return None, f"pixel_aspect_ratio_mode must be one of: {allowed}"
            new_props.pixel_aspect_ratio_mode = mode

        return new_props, None

    @Slot(str, dict, Future)
    def _on_mcp_set_layer_properties(self, layer_uuid: str, props: dict, future: Future) -> None:
        def run() -> dict[str, object]:
            layer, err = self._require_layer_for_mcp(layer_uuid)
            if err is not None or layer is None or self.state is None:
                return err or {"success": False, "error": "No project loaded"}
            new_props, error_msg = self._validate_mcp_layer_properties(layer, props)
            if error_msg is not None or new_props is None:
                return {"success": False, "error": error_msg or "Invalid properties"}
            self.state.set_layer_properties(layer, new_props)
            return {"success": True}

        self._dispatch_mcp_future(future, run)

    def _parse_mcp_route_shapes(
        self, route_list: object
    ) -> tuple[list[Rect | Path] | None, str | None]:
        if not isinstance(route_list, list):
            return None, "route must be a list"

        shapes: list[Rect | Path] = []
        for idx, shape_dict in enumerate(route_list):
            if not isinstance(shape_dict, dict):
                return None, f"Route item at index {idx} must be a dict"
            shape_type = shape_dict.get("type")
            if shape_type == "rect":
                rx = shape_dict.get("x")
                ry = shape_dict.get("y")
                if not (_is_strict_int(rx) and _is_strict_int(ry)):
                    return None, f"Rect at index {idx} must have integer 'x' and 'y' coordinates"
                shapes.append(Rect(int(rx), int(ry)))
            elif shape_type == "path":
                raw_points = shape_dict.get("points")
                if not isinstance(raw_points, list) or len(raw_points) < 1:
                    return None, f"Path at index {idx} must contain a non-empty 'points' list"
                points: list[Point] = []
                for pt_idx, pt in enumerate(raw_points):
                    if not isinstance(pt, dict):
                        return None, f"Path point {pt_idx} at index {idx} must be a dict"
                    px = pt.get("x")
                    py = pt.get("y")
                    if not (_is_finite_number(px) and _is_finite_number(py)):
                        error_msg = (
                            f"Path point {pt_idx} at index {idx} must have finite 'x' and 'y'"
                            " coordinates"
                        )
                        return None, error_msg
                    points.append(Point(float(px), float(py)))
                shapes.append(Path(points))
            else:
                return None, f"Unknown shape type: {shape_type}"
        return shapes, None

    @Slot(str, str, list, Future)
    def _on_mcp_set_partition_route(
        self, layer_uuid: str, partition_uuid: str, route_list: list, future: Future
    ) -> None:
        def run() -> dict[str, object]:
            layer, partition, err = self._require_partition_for_mcp(layer_uuid, partition_uuid)
            if err is not None or layer is None or partition is None or self.state is None:
                return err or {"success": False, "error": "No project loaded"}
            shapes, error_msg = self._parse_mcp_route_shapes(route_list)
            if error_msg is not None or shapes is None:
                return {"success": False, "error": error_msg or "Invalid route"}
            self.state.update_partition_route(layer, partition, shapes)
            return {"success": True}

        self._dispatch_mcp_future(future, run)

    @Slot(str, str, bool, bool, Future)
    def _on_mcp_optimize_partition_route(
        self,
        layer_uuid: str,
        partition_uuid: str,
        use_covered_colors: bool,
        allow_foreign_bridges: bool,
        future: Future,
    ) -> None:
        """Optimizes a partition's stitch route via PathFinder.optimize_route with undo support."""

        def run() -> dict[str, object]:
            layer, partition, err = self._require_partition_for_mcp(layer_uuid, partition_uuid)
            if err is not None or layer is None or partition is None or self.state is None:
                return err or {"success": False, "error": "No project loaded"}
            if not isinstance(use_covered_colors, bool):
                return {"success": False, "error": "use_covered_colors must be a boolean"}
            if not isinstance(allow_foreign_bridges, bool):
                return {"success": False, "error": "allow_foreign_bridges must be a boolean"}

            rects = [shape for shape in partition.route if isinstance(shape, Rect)]
            if not rects:
                return {
                    "success": True,
                    "changed": False,
                    "rect_count": 0,
                    "path_count": sum(isinstance(s, Path) for s in partition.route),
                    "shape_count": len(partition.route),
                    "covered_colors_count": 0,
                }

            color_int = _parse_partition_color_rgb(partition.color)
            covered_colors = (
                _compute_covered_colors(layer, partition_uuid, partition)
                if use_covered_colors
                else frozenset()
            )
            optimized = PathFinder(layer.image).optimize_route(
                color_int,
                rects,
                covered_colors=covered_colors,
                allow_foreign_bridges=allow_foreign_bridges,
            )

            changed = optimized != list(partition.route)
            if changed:
                self.state.update_partition_route(layer, partition, optimized)

            return {
                "success": True,
                "changed": changed,
                "rect_count": sum(isinstance(s, Rect) for s in optimized),
                "path_count": sum(isinstance(s, Path) for s in optimized),
                "shape_count": len(optimized),
                "covered_colors_count": len(covered_colors),
            }

        self._dispatch_mcp_future(future, run)

    @Slot(str, str, Future)
    def _on_mcp_delete_partition(
        self, layer_uuid: str, partition_uuid: str, future: Future
    ) -> None:
        def run() -> dict[str, object]:
            layer, partition, err = self._require_partition_for_mcp(layer_uuid, partition_uuid)
            if err is not None or layer is None or partition is None or self.state is None:
                return err or {"success": False, "error": "No project loaded"}
            self.state.delete_partition(layer, partition)
            return {"success": True}

        self._dispatch_mcp_future(future, run)

    @Slot(str, list, Future)
    def _on_mcp_update_layer_partitions(
        self, layer_uuid: str, partition_uuids: list, future: Future
    ) -> None:
        def run() -> dict[str, object]:
            layer, err = self._require_layer_for_mcp(layer_uuid)
            if err is not None or layer is None or self.state is None:
                return err or {"success": False, "error": "No project loaded"}
            new_partitions: dict[str, Partition] = {}
            for p_uuid in partition_uuids:
                if p_uuid not in layer.partitions:
                    return {"success": False, "error": f"Partition {p_uuid} not found in layer"}
                new_partitions[p_uuid] = layer.partitions[p_uuid]
            self.state.update_layer_partitions(layer, new_partitions)
            return {"success": True}

        self._dispatch_mcp_future(future, run)

    def _mcp_undo(self) -> dict[str, object]:
        if self.state is None:
            return {"success": False, "error": "No project loaded"}
        self.state.undo_stack.undo()
        return {"success": True}

    @Slot(Future)
    def _on_mcp_undo(self, future: Future) -> None:
        self._dispatch_mcp_future(future, self._mcp_undo)

    def _mcp_redo(self) -> dict[str, object]:
        if self.state is None:
            return {"success": False, "error": "No project loaded"}
        self.state.undo_stack.redo()
        return {"success": True}

    @Slot(Future)
    def _on_mcp_redo(self, future: Future) -> None:
        self._dispatch_mcp_future(future, self._mcp_redo)

    @Slot(int)
    def _on_undo_stack_index_changed(self, index: int) -> None:
        stack = self.sender()
        if not isinstance(stack, QUndoStack):
            return

        last_index = self._last_stack_indexes.get(stack, 0)
        self._last_stack_indexes[stack] = index

        if stack != self._undo_group.activeStack():
            return

        if index > last_index:
            command = stack.command(index - 1)
            if command:
                self.statusBar().showMessage(command.text(), 5000)
        elif index < last_index:
            command = stack.command(index)
            if command:
                self.statusBar().showMessage(self.tr("Undone: ") + command.text(), 5000)

    def _validate_mcp_project_properties(
        self, props: dict[str, object]
    ) -> tuple[dict[str, object] | None, str | None]:
        validated: dict[str, object] = {}
        if "hoop_size" in props:
            hs = props["hoop_size"]
            if (
                not isinstance(hs, (list, tuple))
                or len(hs) != 2
                or not all(_is_finite_number(v) and 0.1 < float(v) <= 5000.0 for v in hs)
            ):
                return None, "hoop_size must be a 2-tuple of finite numbers in (0.1, 5000.0]"
            validated["hoop_size"] = (float(hs[0]), float(hs[1]))
        if "hoop_visible" in props:
            hv = props["hoop_visible"]
            if not isinstance(hv, bool):
                return None, "hoop_visible must be a boolean"
            validated["hoop_visible"] = hv
        for color_key in (
            "hoop_color",
            "canvas_background_color",
            "partition_foreground_color",
            "partition_background_color",
        ):
            if color_key in props:
                cval = props[color_key]
                if not isinstance(cval, str) or not cval.strip() or not QColor(cval).isValid():
                    return None, f"{color_key} must be a valid color string"
                validated[color_key] = cval
        if "zoom_factor" in props:
            zf = props["zoom_factor"]
            if not _is_finite_number(zf) or not (0.05 <= float(zf) <= 64.0):
                return None, "zoom_factor must be a finite number in [0.05, 64.0]"
            validated["zoom_factor"] = float(zf)
        return validated, None

    @Slot(dict, Future)
    def _on_mcp_set_project_properties(self, props: dict, future: Future) -> None:
        def run() -> dict[str, object]:
            if self.state is None:
                return {"success": False, "error": "No project loaded"}
            validated, error_msg = self._validate_mcp_project_properties(props)
            if error_msg is not None or validated is None:
                return {"success": False, "error": error_msg or "Invalid properties"}

            for key, value in validated.items():
                setattr(self.state, key, value)
            return {"success": True}

        self._dispatch_mcp_future(future, run)

    @Slot(str, dict, Future)
    def _on_mcp_set_layer_embroidery_params(
        self, layer_uuid: str, params: dict, future: Future
    ) -> None:
        """Validates and applies an MCP embroidery parameter update onto the undo stack."""

        def run() -> dict[str, object]:
            layer, err = self._require_layer_for_mcp(layer_uuid)
            if err is not None or layer is None or self.state is None:
                return err or {"success": False, "error": "No project loaded"}
            try:
                updated = _validate_embroidery_param_updates(layer.embroidery_params, params)
            except ValueError as exc:
                return {"success": False, "error": str(exc)}

            self.state.set_layer_embroidery_params(layer, updated)
            return {"success": True, "embroidery_params": asdict(layer.embroidery_params)}

        self._dispatch_mcp_future(future, run)

    def _mcp_get_stitch_plan_summary(self) -> dict[str, object]:
        doc = self.active_document
        if self.state is None or doc is None:
            return {"success": False, "error": "No project loaded"}

        plan = self._flush_active_stitch_plan()
        if plan is None:
            return {"success": False, "error": "No project loaded"}
        stats = plan.compute_stats()
        coalesced = plan.coalesced_export_blocks()
        warnings = collect_stitch_plan_warnings(plan, stats=stats, hoop_size_mm=plan.hoop_size_mm)
        blocks = [
            {
                "index": idx,
                "color_hex": blk.color_hex,
                "thread_name": blk.thread.name,
                "stitch_count": blk.needle_stitch_count,
            }
            for idx, blk in enumerate(coalesced)
        ]
        return {
            "success": True,
            "total_stitches": stats.total_stitches,
            "total_trims": stats.total_trims,
            "total_jumps": stats.total_jumps,
            "color_changes": stats.color_changes,
            "color_stops": len(coalesced),
            "total_thread_length_mm": round(stats.total_thread_length_mm, 3),
            "estimated_duration_sec": round(stats.estimated_duration_sec, 3),
            "bounds_mm": list(stats.bounds_mm) if stats.bounds_mm is not None else None,
            "exceeds_hoop": stats.exceeds_hoop,
            "hoop_size_mm": list(plan.hoop_size_mm),
            "warnings": warnings,
            "blocks": blocks,
        }

    @Slot(Future)
    def _on_mcp_get_stitch_plan_summary(self, future: Future) -> None:
        """Flushes digitization and returns stitch statistics, warnings, and color blocks."""
        self._dispatch_mcp_future(future, self._mcp_get_stitch_plan_summary)

    @Slot(str, str, bool, Future)
    def _on_mcp_export_embroidery(
        self, filepath: str, origin_mode: str, snap_to_pec: bool, future: Future
    ) -> None:
        """Validates MCP export arguments, flushes digitization, and writes a stitch file."""

        def run() -> dict[str, object]:
            doc = self.active_document
            if self.state is None or doc is None:
                return {"success": False, "error": "No project loaded"}
            if not isinstance(filepath, str):
                return {"success": False, "error": "Invalid export file path"}
            try:
                _, ext = _validate_output_path(filepath)
            except EmbroideryExportError as exc:
                return {"success": False, "error": str(exc)}

            if not isinstance(origin_mode, str) or origin_mode not in VALID_ORIGIN_MODES:
                return {
                    "success": False,
                    "error": (
                        f"Invalid origin_mode {origin_mode!r}; expected 'design_center' or "
                        "'hoop_center'"
                    ),
                }
            if not isinstance(snap_to_pec, bool):
                return {"success": False, "error": "snap_to_pec must be a boolean"}

            plan = self._flush_active_stitch_plan()
            if plan is None:
                return {"success": False, "error": "No project loaded"}

            abs_path = os.path.abspath(filepath)
            try:
                self.state.export_to_embroidery(
                    abs_path,
                    stitch_plan=plan,
                    origin_mode=origin_mode,
                    snap_to_pec=snap_to_pec,
                    remember_settings=False,
                )
            except (EmbroideryExportError, OSError, ValueError) as exc:
                return {"success": False, "error": str(exc)}

            resolved_plan = EmbroideryExporter().resolve_export_plan(plan, snap_to_pec=snap_to_pec)
            stats = resolved_plan.compute_stats()
            warnings = collect_stitch_plan_warnings(
                resolved_plan,
                stats=stats,
                hoop_size_mm=resolved_plan.hoop_size_mm,
            )
            return {
                "success": True,
                "filepath": abs_path,
                "format": ext,
                "origin_mode": origin_mode,
                "snap_to_pec": snap_to_pec,
                "total_stitches": stats.total_stitches,
                "color_changes": stats.color_changes,
                "exceeds_hoop": stats.exceeds_hoop,
                "warnings": warnings,
            }

        self._dispatch_mcp_future(future, run)

    @Slot(str, object, bool, Future)
    def _on_mcp_render_stitch_preview(
        self, view_mode: str, max_stitches: object, show_hoop: bool, future: Future
    ) -> None:
        """Renders the active project in the requested view mode to a Base64 PNG."""

        def run() -> dict[str, object]:
            doc = self.active_document
            if self.state is None or doc is None:
                return {"success": False, "error": "No project loaded"}

            mode_map = {
                "pixel": ViewMode.PIXEL,
                "realistic": ViewMode.REALISTIC_STITCH,
                "technical": ViewMode.TECHNICAL_STITCH,
            }
            if not isinstance(view_mode, str) or view_mode not in mode_map:
                return {
                    "success": False,
                    "error": "view_mode must be one of 'pixel', 'realistic', 'technical'",
                }
            if max_stitches is not None and (not _is_strict_int(max_stitches) or max_stitches < 0):
                return {"success": False, "error": "max_stitches must be None or an integer >= 0"}
            if not isinstance(show_hoop, bool):
                return {"success": False, "error": "show_hoop must be a boolean"}

            target_mode = mode_map[view_mode]
            # Flush background stitch computation synchronously before offscreen render
            # because MCP image captures cannot wait for a deferred canvas repaint.
            if target_mode != ViewMode.PIXEL:
                self._flush_active_stitch_plan()

            qimage = doc.canvas.render_stitch_preview_qimage(
                target_mode,
                max_stitches=max_stitches,
                show_hoop=show_hoop,
            )
            if qimage is None or qimage.isNull():
                return {"success": False, "error": "Failed to render preview image"}

            return {
                "success": True,
                "view_mode": view_mode,
                "max_stitches": max_stitches,
                "width": qimage.width(),
                "height": qimage.height(),
                "image_base64": qimage_to_base64_string(qimage, "PNG") or "",
            }

        self._dispatch_mcp_future(future, run)


class ParseImageWorkerSignals(QObject):
    """Qt signals emitted when background image parsing succeeds or fails."""

    finished = Signal(dict)
    error = Signal(str)


class ParseImageWorker(QRunnable):
    """Background runnable that segments a layer QImage into color partitions."""

    def __init__(self, image: QImage, bg_color: QColor | None):
        """Initializes the instance.

        Args:
            image: Layer bitmap image to partition.
            bg_color: Canvas background color treated as transparent, or `None`.
        """
        super().__init__()
        self.image = image
        self.bg_color = bg_color
        self.signals = ParseImageWorkerSignals()

    @override
    def run(self) -> None:
        try:
            parser = ImageParser(self.image, self.bg_color)
            self.signals.finished.emit(parser.partitions)
        except Exception as exc:  # noqa: BLE001
            # Worker runnable must emit errors across threads.
            self.signals.error.emit(str(exc))


def main() -> None:
    """Launches the Pixem main window standalone."""
    app = QApplication(sys.argv)
    app.setApplicationName("Pixem")
    app.setOrganizationName("Retro Moe")
    app.setOrganizationDomain("retro.moe")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
