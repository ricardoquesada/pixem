# Pixem
# Copyright 2024 Ricardo Quesada

"""
The main window of the Pixem application.

This module contains the `MainWindow` class, which is the main entry point for the Pixem
application's user interface. It sets up the menu bar, toolbars, docks, and the central
canvas widget. It also handles all the user interactions and connects them to the
application's state.
"""

import copy
import logging
import math
import os.path
import re
import sys
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from coloraide import Color
from PySide6.QtCore import (
    QObject,
    QPointF,
    QRunnable,
    QSize,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QColor,
    QGuiApplication,
    QIcon,
    QImage,
    QKeySequence,
    QPixmap,
    QUndoGroup,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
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
    QMessageBox,
    QSlider,
    QSpinBox,
    QStatusBar,
    QStyle,
    QTabWidget,
    QToolBar,
    QUndoView,
    QWidget,
)

from about_dialog import AboutDialog
from canvas import Canvas, ViewMode
from deselectable_list_widget import DeselectableListWidget
from document import Document
from embroidery import (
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
from image_utils import create_icon_from_svg, qimage_to_base64_string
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
from partition import Partition
from partition_dialog import PartitionDialog
from pixel_editor_dialog import PixelEditorDialog
from preference_dialog import PreferenceDialog
from preferences import get_global_preferences
from state import State
from state_properties import StateProperties, StatePropertyFlags

logger = logging.getLogger(__name__)

ICON_SIZE = 22

# FIXME: Move to a better place
# Matches "100%", which is the default zoom factor in a new state
DEFAULT_ZOOM_FACTOR_IDX = 3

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
def block_signals(objs: QObject | tuple[QObject]):
    """
    Context manager to temporarily block signals for QObjects.

    This is useful to avoid triggering slots when updating widget values programmatically,
    preventing circular updates or unnecessary processing.

    Args:
        objs: A single QObject or an iterable of QObjects for which signals should be blocked.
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
    """
    The main window of the application.

    It orchestrates the UI components, including the canvas, docks for layers,
    partitions, properties, and handles user actions through menus and toolbars.
    It also manages the application's state, including loading and saving projects.
    """

    def __init__(self, filename: str | None = None):
        """Initializes the MainWindow, sets up the UI, and loads settings."""
        super().__init__()

        self._undo_group = QUndoGroup(self)
        self._connected_doc = None
        self._active_workers = set()
        self._last_stack_indexes = {}
        self._setup_ui()

        self._save_default_settings()
        self._load_settings()

        if filename:
            self.open_file(filename)
        else:
            open_on_startup = get_global_preferences().get_open_file_on_startup()
            if open_on_startup:
                # Try to open "open files" from previous session
                files = get_global_preferences().get_open_files()

                for f in files:
                    if os.path.exists(f):
                        self._open_filename(f)

                # Restore active file
                active_file = get_global_preferences().get_active_file()
                if active_file:
                    for i in range(self._tab_widget.count()):
                        doc = self._tab_widget.widget(i)
                        if isinstance(doc, Document) and doc.state.project_filename == active_file:
                            self._tab_widget.setCurrentIndex(i)
                            break

        self._update_window_title()

    def _setup_ui(self):
        """Sets up all the UI components of the main window."""
        self._setup_menu()
        self._setup_toolbar()

        self._setup_central_widget()

        self._setup_layers_dock()
        self._setup_partitions_dock()
        self._setup_property_dock()
        self._setup_embroidery_params_dock()
        self._setup_undo_dock()

        # Insert all docks in Menu. Docks and menu should have been already initialized.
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

    def _setup_menu(self):
        """Creates and configures the main menu bar and its actions."""
        menu_bar = self.menuBar()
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

        self._export_action = QAction(self.tr("Export Embroidery..."), self)
        self._export_action.setShortcut(QKeySequence("Ctrl+E"))
        self._export_action.triggered.connect(self._on_export_embroidery)
        file_menu.addAction(self._export_action)

        self._export_as_action = QAction(self.tr("Export Embroidery As..."), self)
        self._export_as_action.setShortcut(QKeySequence("Ctrl+Shift+E"))
        self._export_as_action.triggered.connect(self._on_export_embroidery_as)
        file_menu.addAction(self._export_as_action)

        self._export_to_png_as_action = QAction(self.tr("Export to PNG As..."), self)
        self._export_to_png_as_action.triggered.connect(self._on_export_to_png_as)
        file_menu.addAction(self._export_to_png_as_action)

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

        icon = create_icon_from_svg(":/icons/svg/actions/object-select-symbolic.svg")
        self._canvas_mode_move_action = QAction(icon, self.tr("Select Mode"), self)
        self._canvas_mode_move_action.setCheckable(True)
        self._canvas_mode_move_action.setChecked(True)
        self._canvas_mode_move_action.triggered.connect(self._on_canvas_mode_move)
        edit_menu.addAction(self._canvas_mode_move_action)

        icon = create_icon_from_svg(":/icons/svg/actions/draw-freehand-symbolic.svg")
        self._edit_layer_pixels_action = QAction(icon, self.tr("Edit Layer Pixels"), self)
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

        self._view_menu = QMenu("&View", self)
        menu_bar.addMenu(self._view_menu)
        self._zoom_in_action = QAction(QIcon.fromTheme("zoom-in"), self.tr("Zoom In"), self)
        self._zoom_in_action.setShortcut(QKeySequence.StandardKey.ZoomIn)  # Ctrl++
        self._zoom_in_action.triggered.connect(self._on_zoom_in)
        self._view_menu.addAction(self._zoom_in_action)

        self._zoom_out_action = QAction(QIcon.fromTheme("zoom-out"), self.tr("Zoom Out"), self)
        self._zoom_out_action.setShortcut(QKeySequence.StandardKey.ZoomOut)  # Ctrl+-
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

        self._pixel_view_action = QAction(self.tr("Pixel View"), self)
        self._pixel_view_action.setCheckable(True)
        self._pixel_view_action.setChecked(True)
        self._pixel_view_action.setData(ViewMode.PIXEL)
        self._pixel_view_action.setShortcut(QKeySequence("Ctrl+1"))
        self._view_mode_action_group.addAction(self._pixel_view_action)
        self._view_menu.addAction(self._pixel_view_action)

        self._realistic_stitch_view_action = QAction(self.tr("Realistic Stitch View"), self)
        self._realistic_stitch_view_action.setCheckable(True)
        self._realistic_stitch_view_action.setData(ViewMode.REALISTIC_STITCH)
        self._realistic_stitch_view_action.setShortcut(QKeySequence("Ctrl+2"))
        self._view_mode_action_group.addAction(self._realistic_stitch_view_action)
        self._view_menu.addAction(self._realistic_stitch_view_action)

        self._technical_stitch_view_action = QAction(self.tr("Technical Stitch View"), self)
        self._technical_stitch_view_action.setCheckable(True)
        self._technical_stitch_view_action.setData(ViewMode.TECHNICAL_STITCH)
        self._technical_stitch_view_action.setShortcut(QKeySequence("Ctrl+3"))
        self._view_mode_action_group.addAction(self._technical_stitch_view_action)
        self._view_menu.addAction(self._technical_stitch_view_action)

        self._view_mode_action_group.triggered.connect(self._on_view_mode_action_triggered)

        self._view_menu.addSeparator()

        self._show_jump_stitches_action = QAction(self.tr("Show Jump Stitches"), self)
        self._show_jump_stitches_action.setCheckable(True)
        self._show_jump_stitches_action.setChecked(True)
        self._show_jump_stitches_action.setShortcut(QKeySequence("Ctrl+J"))
        self._show_jump_stitches_action.triggered.connect(self._on_toggle_show_jump_stitches)
        self._view_menu.addAction(self._show_jump_stitches_action)

        self._show_pixel_underlay_action = QAction(self.tr("Show Faint Pixel Underlay"), self)
        self._show_pixel_underlay_action.setCheckable(True)
        self._show_pixel_underlay_action.setChecked(False)
        self._show_pixel_underlay_action.triggered.connect(self._on_toggle_show_pixel_underlay)
        self._view_menu.addAction(self._show_pixel_underlay_action)

        self._show_stitch_player_action = QAction(self.tr("Show Stitch Simulator"), self)
        self._show_stitch_player_action.setCheckable(True)
        self._show_stitch_player_action.setChecked(False)
        self._show_stitch_player_action.setShortcut(QKeySequence("Ctrl+Shift+P"))
        self._show_stitch_player_action.triggered.connect(self._on_toggle_stitch_player)
        self._view_menu.addAction(self._show_stitch_player_action)

        # Bound to K globally so Space stays free for Canvas panning.
        self._play_pause_stitch_action = QAction(self.tr("Play / Pause Stitch Simulation"), self)
        self._play_pause_stitch_action.setShortcut(QKeySequence("K"))
        self._play_pause_stitch_action.triggered.connect(self._on_play_pause_stitch)
        self._view_menu.addAction(self._play_pause_stitch_action)

        self._view_menu.addSeparator()
        # The rest of the "View" actions are added once the docks are finished

        self._show_hoop_separator_action = self._view_menu.addSeparator()

        self._show_hoop_action = QAction(self.tr("&Show hoop size"), self)
        self._show_hoop_action.setCheckable(True)
        self._show_hoop_action.triggered.connect(
            lambda: self._on_show_hoop_size(self._show_hoop_action)
        )
        self._view_menu.addAction(self._show_hoop_action)
        self._show_hoop_action.setChecked(get_global_preferences().get_hoop_visible())

        self._show_grid_action = QAction(QIcon.fromTheme("view-grid"), self.tr("Show &Grid"), self)
        self._show_grid_action.setCheckable(True)
        self._show_grid_action.setShortcut(QKeySequence("Ctrl+G"))
        self._show_grid_action.triggered.connect(self._on_show_grid)
        self._view_menu.addAction(self._show_grid_action)
        self._show_grid_action.setChecked(get_global_preferences().get_grid_visible())

        # Snapping Submenu
        snapping_menu = QMenu(self.tr("Snapping"), self)
        self._view_menu.addMenu(snapping_menu)

        self._snap_to_grid_action = QAction(self.tr("Snap to Grid"), self)
        self._snap_to_grid_action.setCheckable(True)
        self._snap_to_grid_action.triggered.connect(self._on_snap_to_grid)
        snapping_menu.addAction(self._snap_to_grid_action)
        self._snap_to_grid_action.setChecked(get_global_preferences().get_snap_to_grid())

        self._snap_to_hoop_action = QAction(self.tr("Snap to Hoop"), self)
        self._snap_to_hoop_action.setCheckable(True)
        self._snap_to_hoop_action.triggered.connect(self._on_snap_to_hoop)
        snapping_menu.addAction(self._snap_to_hoop_action)
        self._snap_to_hoop_action.setChecked(get_global_preferences().get_snap_to_hoop())

        self._snap_to_layers_action = QAction(self.tr("Snap to Layers"), self)
        self._snap_to_layers_action.setCheckable(True)
        self._snap_to_layers_action.triggered.connect(self._on_snap_to_layers)
        snapping_menu.addAction(self._snap_to_layers_action)
        self._snap_to_layers_action.setChecked(get_global_preferences().get_snap_to_layers())

        # Sync UI actions when preferences change externally (e.g. via Preference Dialog)
        get_global_preferences().grid_visible_changed.connect(self._show_grid_action.setChecked)
        get_global_preferences().snap_to_grid_changed.connect(self._snap_to_grid_action.setChecked)
        get_global_preferences().snap_to_hoop_changed.connect(self._snap_to_hoop_action.setChecked)
        get_global_preferences().snap_to_layers_changed.connect(
            self._snap_to_layers_action.setChecked
        )

        self._view_menu.addSeparator()

        self._reset_layout_action = QAction(self.tr("Reset Layout"), self)
        self._reset_layout_action.triggered.connect(self._on_reset_layout)
        self._view_menu.addAction(self._reset_layout_action)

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
        aligns = [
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
            (LayerAlign.VERTICAL_TOP, "Align Vertical Top", "align-vertical-top-symbolic.svg"),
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
        ]

        self._align_actions = {}

        for i, align in enumerate(aligns):
            path = f":/icons/svg/actions/{align[2]}"
            icon = create_icon_from_svg(path)
            action = QAction(icon, align[1], self)
            action.triggered.connect(self._on_layer_align)
            action.setData(align[0])
            self._align_actions[align[0]] = action
            layer_menu.addAction(action)
            if i == 2:
                layer_menu.addSeparator()

        layer_menu.addSeparator()

        self._fit_to_hoop_action = QAction(self.tr("Fit to Hoop"), self)
        self._fit_to_hoop_action.setShortcut(QKeySequence("Ctrl+Shift+H"))
        self._fit_to_hoop_action.triggered.connect(self._on_layer_fit_to_hoop)
        layer_menu.addAction(self._fit_to_hoop_action)

        partition_menu = QMenu(self.tr("&Partition"), self)
        menu_bar.addMenu(partition_menu)

        self._edit_partition_action = QAction(self.tr("Edit Partition"), self)
        self._edit_partition_action.setShortcut(QKeySequence("Ctrl+P"))
        self._edit_partition_action.triggered.connect(self._on_partition_edit)
        partition_menu.addAction(self._edit_partition_action)

        self._reorder_partitions_action = QAction(self.tr("Reorder Partitions"), self)
        self._reorder_partitions_action.triggered.connect(self._on_partition_reorder)
        partition_menu.addAction(self._reorder_partitions_action)

        self._delete_partition_action = QAction(self.tr("Delete Partition"), self)
        self._delete_partition_action.triggered.connect(self._on_partition_delete)
        partition_menu.addAction(self._delete_partition_action)

        help_menu = QMenu(self.tr("&Help"), self)
        menu_bar.addMenu(help_menu)

        self.about_action = QAction(self.tr("About"), self)
        self.about_action.triggered.connect(self._on_show_about_dialog)
        help_menu.addAction(self.about_action)

    def _setup_toolbar(self):
        """Creates and configures the main toolbar."""
        self._toolbar = QToolBar(self.tr("Tools"))
        self._toolbar.setObjectName("main_window_toolbar")
        self._toolbar.setIconSize(QSize(16, 16))
        self.addToolBar(self._toolbar)

        self._toolbar.addAction(self._open_action)
        self._toolbar.addAction(self._save_action)
        self._toolbar.addSeparator()

        self._toolbar.addAction(self._add_image_layer_action)
        self._toolbar.addAction(self._add_text_layer_action)
        self._toolbar.addSeparator()

        self._toolbar.addAction(self._canvas_mode_move_action)
        self._toolbar.addAction(self._edit_layer_pixels_action)
        self._toolbar.addSeparator()

        # Add Align actions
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

    def _setup_central_widget(self):
        """Creates the central tab widget for managing multiple documents."""
        self._tab_widget = QTabWidget()
        self._tab_widget.setDocumentMode(True)
        self._tab_widget.setTabsClosable(True)
        self._tab_widget.setMovable(True)
        self._tab_widget.tabCloseRequested.connect(self._on_tab_close_requested)
        self._tab_widget.currentChanged.connect(self._on_current_document_changed)

        self.setCentralWidget(self._tab_widget)

    def _setup_layers_dock(self):
        """Creates the dock widget for displaying and managing layers."""
        # Layers Dock
        self._layer_list = QListWidget()
        self._layer_list.setDragDropMode(QListWidget.InternalMove)  # Enable reordering
        self._layer_list.model().rowsMoved.connect(self._on_layer_rows_moved)
        self._layer_list.currentItemChanged.connect(self._on_layer_current_item_changed)
        self._layer_list.itemDoubleClicked.connect(self._on_layer_item_double_clicked)
        self._layers_dock = QDockWidget(self.tr("Layers"), self)
        self._layers_dock.setObjectName("layers_dock")
        self._layers_dock.setWidget(self._layer_list)
        self.addDockWidget(Qt.RightDockWidgetArea, self._layers_dock)

    def _setup_partitions_dock(self):
        """Creates the dock widget for displaying and managing color partitions."""
        # Partitions Dock
        self._partition_list = DeselectableListWidget()
        self._partition_list.setDragDropMode(QListWidget.InternalMove)  # Enable reordering
        self._partition_list.model().rowsMoved.connect(self._on_partition_rows_moved)
        self._partition_list.currentItemChanged.connect(self._on_partition_current_item_changed)
        self._partition_list.itemDoubleClicked.connect(self._on_partition_item_double_clicked)
        self._partitions_dock = QDockWidget(self.tr("Partitions"), self)
        self._partitions_dock.setObjectName("partitions_dock")
        self._partitions_dock.setWidget(self._partition_list)
        self.addDockWidget(Qt.RightDockWidgetArea, self._partitions_dock)

    def _setup_property_dock(self):
        """Creates the dock widget for editing layer properties."""
        # Property Dock
        self._property_editor = QWidget()
        self._property_editor.setObjectName("property_widget")
        self._property_editor.setEnabled(False)
        self._property_layout = QFormLayout(self._property_editor)

        self._name_edit = QLineEdit()
        self._name_edit.editingFinished.connect(self._on_update_layer_property)
        self._property_layout.addRow(self.tr("Name:"), self._name_edit)

        self._position_x_spinbox = QDoubleSpinBox()
        self._position_x_spinbox.setRange(-1000.0, 1000.0)
        self._position_x_spinbox.valueChanged.connect(self._on_update_layer_property)
        self._property_layout.addRow(self.tr("Position X (mm):"), self._position_x_spinbox)

        self._position_y_spinbox = QDoubleSpinBox()
        self._position_y_spinbox.setRange(-1000.0, 1000.0)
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
        self._pixel_width_spinbox.valueChanged.connect(self._on_pixel_width_changed)
        self._property_layout.addRow(self.tr("Pixel Width (mm):"), self._pixel_width_spinbox)

        self._pixel_height_spinbox = QDoubleSpinBox()
        self._pixel_height_spinbox.setMinimum(1.0)
        self._pixel_height_spinbox.valueChanged.connect(self._on_update_layer_property)
        self._property_layout.addRow(self.tr("Pixel Height (mm):"), self._pixel_height_spinbox)

        self._rotation_slider = QSlider(Qt.Horizontal)
        self._rotation_slider.setRange(0, 360)
        self._rotation_slider.setValue(0)
        self._rotation_slider.valueChanged.connect(self._on_update_layer_property)

        self._rotation_spinbox = QSpinBox()
        self._rotation_spinbox.setRange(0, 360)
        self._rotation_spinbox.setValue(0)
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
        self._property_layout.addRow(self.tr("Opacity:"), self._opacity_slider)

        self._property_dock = QDockWidget(self.tr("Layer Properties"), self)
        self._property_dock.setObjectName("property_dock")
        self._property_dock.setWidget(self._property_editor)
        self.addDockWidget(Qt.RightDockWidgetArea, self._property_dock)

    def _setup_embroidery_params_dock(self):
        """Creates the dock widget for editing layer embroidery parameters."""
        # Layer Embroidery Properties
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
        for k, v in fill_items.items():
            self._fill_method_combo.addItem(v, k)
        self._fill_method_combo.currentIndexChanged.connect(self._on_update_embroidery_property)
        self._fill_method_combo.currentIndexChanged.connect(self._update_embroidery_ui_state)
        self._embroidery_params_layout.addRow(self.tr("Fill Method:"), self._fill_method_combo)

        self._row_spacing_spinbox = QDoubleSpinBox()
        self._row_spacing_spinbox.setRange(*EMBROIDERY_FLOAT_BOUNDS["row_spacing_mm"])
        self._row_spacing_spinbox.setSingleStep(0.05)
        self._row_spacing_spinbox.setDecimals(2)
        self._row_spacing_spinbox.setValue(0.25)
        self._embroidery_params_layout.addRow(
            self.tr("Row Spacing (mm):"), self._row_spacing_spinbox
        )

        self._cross_stitch_passes_spinbox = QSpinBox()
        self._cross_stitch_passes_spinbox.setRange(*EMBROIDERY_INT_BOUNDS["cross_stitch_passes"])
        self._cross_stitch_passes_spinbox.setSingleStep(1)
        self._cross_stitch_passes_spinbox.setValue(1)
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

        for key, spinbox in (
            ("pull_compensation_mm", self._pull_compensation_spinbox),
            ("max_stitch_length_mm", self._max_stitch_length_spinbox),
            ("min_jump_stitch_length_mm", self._min_jump_stitch_length_spinbox),
            ("row_spacing_mm", self._row_spacing_spinbox),
        ):
            spinbox.setRange(*EMBROIDERY_FLOAT_BOUNDS[key])
            spinbox.setKeyboardTracking(False)
            spinbox.valueChanged.connect(self._on_update_embroidery_property)

        for key, spinbox in (
            ("cross_stitch_passes", self._cross_stitch_passes_spinbox),
            ("odd_pixel_angle_degrees", self._odd_angle_spinbox),
            ("even_pixel_angle_degrees", self._even_angle_spinbox),
        ):
            spinbox.setRange(*EMBROIDERY_INT_BOUNDS[key])
            spinbox.setKeyboardTracking(False)
            spinbox.valueChanged.connect(self._on_update_embroidery_property)

        self._fill_underlay_checkbox = QCheckBox()
        self._fill_underlay_checkbox.stateChanged.connect(self._on_update_embroidery_property)
        self._embroidery_params_layout.addRow(
            self.tr("Fill Underlay:"), self._fill_underlay_checkbox
        )

        self._embroidery_params_dock = QDockWidget(self.tr("Layer Embroidery Properties"), self)
        self._embroidery_params_dock.setObjectName("layer_embroidery_dock")
        self._embroidery_params_dock.setWidget(self._embroidery_params_editor)
        self.addDockWidget(Qt.RightDockWidgetArea, self._embroidery_params_dock)

    def _setup_undo_dock(self):
        """Creates the dock widget for displaying the undo history."""
        self._undo_dock = QDockWidget(self.tr("Undo List"), self)
        self._undo_dock.setObjectName("undo_dock")
        self._undo_dock.setHidden(True)
        self._undo_dock.setFloating(True)
        self._undo_view = QUndoView()
        self._undo_view.setObjectName("undo_view")
        self._undo_dock.setWidget(self._undo_view)
        self.addDockWidget(Qt.RightDockWidgetArea, self._undo_dock)

    def _setup_statusbar(self):
        """Creates and configures the status bar."""
        # Status Bar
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

    def _update_statusbar(self):
        """Updates the status bar with current project and stitch plan statistics."""
        colors = set()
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

    def _update_stitch_telemetry_label(self) -> None:
        """Refresh stitch-count, duration, dimensions, and hoop warning badge in status bar."""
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

    def _populate_recent_menu(self):
        """Populates the 'Recent Files' menu with a list of recently opened files."""
        self._recent_menu.clear()
        recent_files = get_global_preferences().get_recent_files()
        for file_name in recent_files:
            action = QAction(os.path.basename(file_name), self)
            action.setData(file_name)
            action.triggered.connect(self._on_recent_file)
            self._recent_menu.addAction(action)

        self._recent_menu.addSeparator()
        action = QAction(QIcon.fromTheme("edit-clear"), self.tr("Clear Menu"), self)
        action.triggered.connect(self._on_clear_recent_files)
        self._recent_menu.addAction(action)

        self._recent_menu.setEnabled(len(recent_files) > 0)

    def _update_qactions(self):
        """Enables or disables QActions based on whether a project is open."""
        enabled = self.state is not None

        self._save_action.setEnabled(enabled)
        self._save_as_action.setEnabled(enabled)
        self._close_action.setEnabled(enabled)
        self._export_action.setEnabled(enabled)
        self._export_as_action.setEnabled(enabled)
        self._export_to_png_as_action.setEnabled(enabled)
        self._export_legacy_svg_action.setEnabled(enabled)

        self._add_text_layer_action.setEnabled(enabled)
        self._add_image_layer_action.setEnabled(enabled)
        self._delete_layer_action.setEnabled(enabled)
        self._duplicate_layer_action.setEnabled(enabled)
        self._fit_to_hoop_action.setEnabled(enabled)

        self._edit_partition_action.setEnabled(enabled)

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
            action.setEnabled(enabled)

        # Not really actions, but should be disabled anyway
        self._layer_list.setEnabled(enabled)
        self._partition_list.setEnabled(enabled)
        self._reorder_partitions_action.setEnabled(enabled)
        self._delete_partition_action.setEnabled(enabled)

        # Only enable property editors if a layer is selected
        layer_selected = enabled and self._layer_list.currentItem() is not None
        self._property_editor.setEnabled(layer_selected)
        self._embroidery_params_editor.setEnabled(layer_selected)
        self._flip_horizontal_action.setEnabled(layer_selected)
        self._flip_vertical_action.setEnabled(layer_selected)

        # Only enable Edit Pixels if an ImageLayer is selected
        is_image_layer = False
        if layer_selected and self.state:
            layer = self.state.selected_layer
            is_image_layer = isinstance(layer, ImageLayer)
        self._edit_layer_pixels_action.setEnabled(is_image_layer)

        self._sync_view_mode_actions(self.active_document)

    def _sync_view_mode_actions(self, doc: Document | None) -> None:
        """Sync view-mode and simulator action checked states without emitting signals."""
        view_actions = (
            self._pixel_view_action,
            self._realistic_stitch_view_action,
            self._technical_stitch_view_action,
            self._show_jump_stitches_action,
            self._show_pixel_underlay_action,
            self._show_stitch_player_action,
        )
        with block_signals(view_actions):
            if doc is None:
                self._pixel_view_action.setChecked(True)
                self._show_jump_stitches_action.setChecked(True)
                self._show_pixel_underlay_action.setChecked(False)
                self._show_stitch_player_action.setChecked(False)
                return

            mode = doc.view_mode
            self._pixel_view_action.setChecked(mode == ViewMode.PIXEL)
            self._realistic_stitch_view_action.setChecked(mode == ViewMode.REALISTIC_STITCH)
            self._technical_stitch_view_action.setChecked(mode == ViewMode.TECHNICAL_STITCH)
            self._show_jump_stitches_action.setChecked(doc.show_jump_stitches)
            self._show_pixel_underlay_action.setChecked(doc.show_pixel_underlay_in_stitch_view)
            self._show_stitch_player_action.setChecked(doc.stitch_player_visible)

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
        """
        Updates the main window title.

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

    def _open_filename(self, filename: str) -> None:
        """
        Loads a project from a given filename and creates a new document.

        Args:
            filename: The path to the project file to open.
        """
        try:
            state = State.load_from_filename(filename)
            if state is None:
                logger.warning(f"Failed to load state from filename {filename}")
                QMessageBox.warning(
                    self,
                    self.tr("Error loading project"),
                    self.tr("Failed to load project from {}").format(filename),
                )
                return
            self._create_document(state, filename)
        except Exception:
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

            doc.stitch_cache.plan_updated.disconnect(self._on_stitch_plan_updated)
            doc.stitch_cache.digitization_finished.disconnect(self._on_stitch_digitization_finished)
            doc.stitch_player_visibility_changed.disconnect(
                self._on_document_stitch_player_visibility_changed
            )
        except (RuntimeError, TypeError, ValueError):
            pass

    def _add_layer(self, layer: Layer):
        """
        Adds a layer to the current state.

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

    def _create_layer_list_item(self, layer: Layer) -> QListWidgetItem:
        """Creates a QListWidgetItem for a layer, including its thumbnail icon."""
        item = QListWidgetItem(layer.name)
        item.setData(Qt.UserRole, layer.uuid)
        self._update_layer_list_item_icon(item, layer)
        return item

    def _populate_partitions(self, layer: Layer):
        """
        Populates the partition list widget with partitions from the given layer.

        Args:
            layer: The layer whose partitions are to be displayed.
        """
        # Called from on_layer_item_changed
        with block_signals(self._partition_list):
            self._partition_list.clear()

        if len(layer.partitions) == 0:
            # Sanity check
            layer.selected_partition_uuid = None
            logger.warning(
                f"Failed to select partition, perhaps layer {layer.uuid} has not been analyzed yet"
            )
            return

        selected_partition_idx = -1
        # First: add all items
        for i, (partition_key, partition) in enumerate(layer.partitions.items()):
            item = QListWidgetItem(partition.name)
            item.setData(Qt.UserRole, partition_key)

            # Create a solid color icon swatch
            pixmap = QPixmap(16, 16)
            pixmap.fill(QColor(partition.color))
            item.setIcon(QIcon(pixmap))

            self._partition_list.addItem(item)
            if layer.selected_partition_uuid == partition_key:
                selected_partition_idx = i

        # Second: select the correct one if present
        if selected_partition_idx >= 0:
            with block_signals(self._partition_list):
                self._partition_list.setCurrentRow(selected_partition_idx)

    def _populate_property_editor(self, properties: LayerProperties) -> None:
        """
        Populates the property editor with the properties of the selected layer.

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
        with block_signals(self._opacity_slider):
            self._opacity_slider.setValue(round(properties.opacity * 100))
        with block_signals(self._pixel_aspect_ratio_combo):
            self._pixel_aspect_ratio_combo.setCurrentText(properties.pixel_aspect_ratio_mode)

        # Update UI state based on mode
        self._pixel_height_spinbox.setEnabled(properties.pixel_aspect_ratio_mode == "Freeform")

    def _populate_embroidery_editor(self, embroidery_params: EmbroideryParameters):
        """
        Populates the embroidery editor with parameters from the selected layer.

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
                index = self._fill_method_combo.findData("contour_fill")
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

    def _maybe_abort_operation_if_dirty(self, doc: Document) -> bool:
        """
        Checks if there are unsaved changes in a document and asks the user for confirmation to proceed.

        Returns:
            True if the operation should be aborted, False otherwise.
        """
        # Returns true if it should abort
        if doc and not doc.state.undo_stack.isClean():
            reply = QMessageBox.question(
                self,
                self.tr("Warning"),
                self.tr("Changes will be lost. Continue?"),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply == QMessageBox.No:
                # Yes, abort
                return True
        return False

    def _process_double_click_on_layer(self, layer_uuid: str):
        """
        Handles the logic for a double-click on a layer.

        For a TextLayer, it opens the FontDialog to edit the text properties.

        Args:
            layer_uuid: The UUID of the double-clicked layer.
        """
        layer = self.state.get_layer_for_uuid(layer_uuid)
        if layer is None:
            logger.warning(f"Cannot find layer with UUID {layer_uuid}")
        if isinstance(layer, TextLayer):
            dialog = FontDialog(layer.text, layer.font_name, layer.color_name)
            if dialog.exec() == QDialog.Accepted:
                text, font_name, color_name = dialog.get_data()
                if (
                    text != layer.text
                    or font_name != layer.font_name
                    or color_name != layer.color_name
                ):
                    self.state.update_text_layer(layer, text, font_name, color_name)
        elif isinstance(layer, ImageLayer):
            self._edit_layer_pixels(layer)

    #
    # pyside6 events
    #
    def closeEvent(self, event: QCloseEvent):
        """
        Handles the window close event.

        Checks for unsaved changes before closing, saves settings, and cleans up open documents.

        Args:
            event: The close event.
        """
        # Check all documents for unsaved changes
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

        super().closeEvent(event)

    #
    # Slots (callbacks, events):
    #
    @Slot()
    def _on_new_project(self) -> None:
        """Creates a new project in a new tab."""
        state = State()
        self._create_document(state, None)

    def open_file(self, filename: str):
        """
        Opens a project file or imports an image file as a new project.

        Args:
            filename: The path to the file to open.
        """
        if not filename:
            return

        _, ext = os.path.splitext(filename)
        if ext.lower() == ".pixemproj":
            self._open_filename(filename)
        else:
            # If opening an image, create a new project for it
            state = State()
            doc = self._create_document(state, None)
            layer = ImageLayer(filename)
            layer.name = f"ImageLayer {len(doc.state.layers) + 1}"
            self._parse_layer_asynchronously(
                layer,
                QColor(doc.state.canvas_background_color),
                lambda layer_obj: doc.state.add_layer(layer_obj),
            )

    @Slot()
    def _on_file_open(self) -> None:
        """Slot for opening a project file or importing an image."""
        options = QFileDialog.Options()
        filename, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Open File"),
            "",
            self.tr(
                "All Supported Files (*.pixemproj *.png *.jpg *.bmp );;Pixem project (*.pixemproj);;All files (*)"
            ),
            options=options,
        )
        if filename:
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

    @Slot()
    def _on_save_project(self) -> None:
        """Slot for saving the current project."""
        if self.state is None:
            return
        filename = self.state.project_filename
        if filename is None:
            self._on_save_project_as()
            return
        self.state.save_to_filename(filename)

    @Slot()
    def _on_save_project_as(self) -> None:
        """Slot for saving the current project to a new file."""
        if self.state is None:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, self.tr("Save Project"), "", self.tr("Pixem files (*.pixemproj);;All files (*)")
        )
        if filename:
            _, ext = os.path.splitext(filename)
            if ext != ".pixemproj":
                filename = filename + ".pixemproj"
            self.state.save_to_filename(filename)
            self._update_window_title()

            # Update tab title because filename changed
            index = self._tab_widget.currentIndex()
            if index != -1:
                self._update_tab_title(index)

            get_global_preferences().add_recent_file(filename)
            self._populate_recent_menu()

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
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        filename = self.state.properties.embroidery_export_filename
        if force_save_as or not filename or not os.path.exists(filename):
            filename = self._prompt_embroidery_export_filename(filename)
            if not filename:
                return

        try:
            self.state.export_to_embroidery(
                filename,
                stitch_plan=plan,
                origin_mode=dialog.origin_mode,
                snap_to_pec=dialog.snap_to_pec,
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

        suffix = Path(filename).suffix.lstrip(".").lower()
        if not suffix:
            match = re.search(r"\*\.([a-z0-9]+)", selected_filter or "")
            ext = match.group(1) if match and match.group(1) in SUPPORTED_EXTENSIONS else "pes"
            filename = f"{filename}.{ext}"
        return filename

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
            if ext != ".svg":
                filename = filename + ".svg"
            self.state.export_to_svg(filename)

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

    @Slot(bool)
    def _on_document_stitch_player_visibility_changed(self, _visible: bool) -> None:
        self._sync_view_mode_actions(self.active_document)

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
        if ext != ".png":
            filename = filename + ".png"
        self.state.export_to_png(filename, image)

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
        """
        Slot to toggle the visibility of the embroidery hoop guide.

        Args:
            action: The action that triggered the slot.
        """
        is_checked = action.isChecked()
        get_global_preferences().set_hoop_visible(is_checked)
        if self.canvas:
            self.canvas.on_preferences_updated()
            self.canvas.update()
        self.update()

    @Slot()
    def _on_show_grid(self) -> None:
        """Slot to toggle the visibility of the canvas grid."""
        visible = self._show_grid_action.isChecked()
        get_global_preferences().set_grid_visible(visible)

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

        self.setGeometry(
            QStyle.alignedRect(
                Qt.LayoutDirection.LeftToRight,
                Qt.AlignmentFlag.AlignCenter,
                self.size(),
                QGuiApplication.primaryScreen().geometry(),
            )
        )

    @Slot()
    def _on_preferences(self) -> None:
        """Slot to open the preferences dialog."""
        dialog = PreferenceDialog()
        if dialog.exec() == QDialog.Accepted and self.state:
            # If global preferences changed, we might need to update the canvas if it uses global prefs
            # But Canvas listens to signals, so it should be fine.
            # However, if we want to enforce state hoop size from global (legacy behavior?), we might need logic here.
            # But now State has its own hoop size.
            pass

    @Slot()
    def _on_document_properties(self) -> None:
        """Slot to open the document properties dialog."""
        if self.state is None:
            return
        dialog = PreferenceDialog(self.state)
        dialog.exec()

    @Slot()
    def _on_layer_add_image(self) -> None:
        """Slot to add a new image layer from a file."""
        if self.state is None:
            return
        file_name, _ = QFileDialog.getOpenFileName(
            self, self.tr("Open Image"), "", self.tr("Images (*.png *.jpg *.bmp);;All files (*)")
        )
        if file_name:
            layer = ImageLayer(file_name)
            layer.name = f"ImageLayer {len(self.state.layers) + 1}"
            self._parse_layer_asynchronously(
                layer, QColor(self.state.canvas_background_color), self._add_layer
            )

    @Slot()
    def _on_layer_add_text(self) -> None:
        """Slot to add a new text layer via the FontDialog."""
        if self.state is None:
            return
        dialog = FontDialog()
        if dialog.exec() == QDialog.Accepted:
            text, font_name, color_name = dialog.get_data()
            if len(text) > 0:
                layer = TextLayer(text, font_name, color_name)
                layer.name = f"TextLayer {len(self.state.layers) + 1}"
                self._parse_layer_asynchronously(
                    layer, QColor(self.state.canvas_background_color), self._add_layer
                )

    @Slot()
    def _on_layer_delete(self) -> None:
        """Slot to delete the currently selected layer."""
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
        """
        Slot for when the selected item in the layer list changes.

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

    @Slot()
    def _on_layer_item_double_clicked(self, item: QListWidgetItem):
        """
        Slot for when a layer item is double-clicked.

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
        """
        Slot for when the selected item in the partition list changes.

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

        if self.canvas:
            self.canvas.update()
        self.update()

    @Slot(QListWidgetItem)
    def _on_partition_item_double_clicked(self, current: QListWidgetItem) -> None:
        """
        Slot for when a partition item is double-clicked.

        Args:
            current: The double-clicked list widget item.
        """
        if current is None:
            return
        self._on_partition_edit()

    @Slot()
    def _on_partition_edit(self):
        """Slot to open the partition editor for the selected partition."""
        if self.state is None:
            return
        layer = self.state.selected_layer
        if layer is None:
            return

        partition = layer.selected_partition
        if partition is None:
            return

        dialog = PartitionDialog(layer.image, partition)
        if dialog.exec():
            route = dialog.get_route()
            self.state.update_partition_route(layer, partition, route)
            partition.route = route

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

        new_partitions = {k: v for k, v in sorted_items}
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

    @Slot()
    def _on_pixel_width_changed(self) -> None:
        """Slot for when the pixel width changes."""
        width = self._pixel_width_spinbox.value()
        mode = self._pixel_aspect_ratio_combo.currentText()
        if mode != "Freeform":
            height = width
            if mode == "VGA / NTSC":
                height = width * 1.2
            elif mode == "PAL-N":
                height = width * 0.83

            with block_signals(self._pixel_height_spinbox):
                self._pixel_height_spinbox.setValue(height)

        self._on_update_layer_property()

    @Slot()
    def _on_pixel_aspect_ratio_changed(self) -> None:
        """Slot for when the pixel aspect ratio mode changes."""
        mode = self._pixel_aspect_ratio_combo.currentText()
        width = self._pixel_width_spinbox.value()

        self._pixel_height_spinbox.setEnabled(mode == "Freeform")

        if mode != "Freeform":
            height = width
            if mode == "VGA / NTSC":
                height = width * 1.2
            elif mode == "PAL-N":
                height = width * 0.83

            with block_signals(self._pixel_height_spinbox):
                self._pixel_height_spinbox.setValue(height)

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
        self._cross_stitch_passes_spinbox.setEnabled(fill_method == "cross_stitch")

    @Slot()
    def _on_show_about_dialog(self) -> None:
        """Slot to show the 'About' dialog."""
        dialog = AboutDialog()
        dialog.exec()

    @Slot(QPointF)
    def _on_canvas_position_changed(self, position: QPointF):
        """
        Slot for when the canvas reports a change in a layer's position.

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
        """Updates the status bar with the current cursor position."""
        if x_mm is None or y_mm is None:
            self._cursor_position_label.setText("")
            return
        text = f"X: {x_mm:.1f} mm, Y: {y_mm:.1f} mm"
        if col is not None and row is not None:
            text += f" (Col: {col}, Row: {row})"
        self._cursor_position_label.setText(text)

    @Slot(str)
    def _on_canvas_layer_selection_changed(self, layer_uuid: str):
        """
        Slot for when the canvas reports a change in the selected layer.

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
        """
        Slot for when a layer is double-clicked on the canvas.

        Args:
            layer_uuid: The UUID of the double-clicked layer.
        """
        if self.state is None:
            return
        self._process_double_click_on_layer(layer_uuid)

    @Slot()
    def _on_state_layer_property_changed(self, layer: Layer):
        """
        Slot for when a layer's properties change in the application state.

        Args:
            layer: The layer whose properties have changed.
        """
        if self.state is None:
            logger.warning("Unexpected state. Should not be none")
            return

        if self.state.selected_layer == layer:
            self._populate_property_editor(layer.properties)

            # Update Layer Name. Could have been changed from the editor
            item = self._layer_list.item(self._layer_list.currentRow())
            if item and item.data(Qt.UserRole) == layer.uuid:
                item.setText(layer.name)
        else:
            # It is possible that the changed layer is not the selected one.
            # Probably to an "undo" command.
            pass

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
        """Synchronously flush dirty stitch layers and sync player & status-bar telemetry."""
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
        """
        Slot for when a global state property changes.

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
            else:
                self.canvas.update()

    @Slot()
    def _on_state_layer_added(self, layer: Layer):
        """
        Slot for when a layer is added to the application state.

        Args:
            layer: The newly added layer.
        """
        item = self._create_layer_list_item(layer)

        with block_signals(self._layer_list):
            self._layer_list.addItem(item)

        with block_signals(self._partition_list):
            for partition_key, partition in layer.partitions.items():
                item = QListWidgetItem(partition.name)
                item.setData(Qt.UserRole, partition_key)

                # Create a solid color icon swatch
                pixmap = QPixmap(16, 16)
                pixmap.fill(QColor(partition.color))
                item.setIcon(QIcon(pixmap))

                self._partition_list.addItem(item)

        # Order matters: first layer, then partition
        # Triggers on_layer_item_changed
        self._layer_list.setCurrentRow(len(self.state.layers) - 1)
        # Triggers on_change_partition
        if len(layer.partitions) > 0:
            self._partition_list.setCurrentRow(0)

        self._refresh_active_stitch_plan()
        self._update_statusbar()
        if self.canvas:
            self.canvas.recalculate_fixed_size()
        self.update()

    @Slot()
    def _on_state_layer_removed(self, layer: Layer):
        """
        Slot for when a layer is removed from the application state.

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
            # Triggers "_on_layer_current_item_changed"
            self._layer_list.takeItem(index)
        else:
            logger.warning(f"Failed to delete layer from list {layer.name}")

        # _partition_list should get auto-populated
        # by _on_layer_current_item_changed
        self._refresh_active_stitch_plan()
        self._update_statusbar()
        if self.canvas:
            self.canvas.recalculate_fixed_size()
        self.update()

    @Slot(Layer)
    def _on_state_layer_partitions_changed(self, layer: Layer):
        """
        Slot for when a layer's partitions are reordered.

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
        if self.canvas:
            self.canvas.recalculate_fixed_size()
            self.canvas.update()

    @Slot()
    def _on_state_layers_reordered(self):
        """
        Slot for when layers are reordered in the application state.
        """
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
        """
        Slot for when a partition's route is updated.

        Args:
            layer: The layer containing the partition.
            partition: The partition whose route was updated.
        """
        self._refresh_active_stitch_plan()
        if self.state is None or self.state.selected_layer != layer:
            if self.canvas:
                self.canvas.update()
            return
        # No need to update the list, just the canvas
        if self.canvas:
            self.canvas.update()

    @Slot()
    def _on_state_layer_pixels_changed(self, layer: Layer):
        """
        Slot for when a layer's pixel data has changed.

        Args:
            layer: The layer whose pixels have changed.
        """
        for i in range(self._layer_list.count()):
            item = self._layer_list.item(i)
            if item.data(Qt.UserRole) == layer.uuid:
                self._update_layer_list_item_icon(item, layer)
                break

        item = self._layer_list.currentItem()
        if item and item.data(Qt.UserRole) == layer.uuid:
            self._populate_partitions(layer)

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
        dialog = PixelEditorDialog(layer.image, self)
        if dialog.exec() == QDialog.Accepted:
            new_image = dialog.get_image()
            if new_image != layer.image:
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
        if self._tab_widget.count() == 0:
            return None
        return self._tab_widget.currentWidget()

    @property
    def state(self) -> State | None:
        doc = self.active_document
        return doc.state if doc else None

    @property
    def canvas(self) -> Canvas | None:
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

        return doc

    def _parse_layer_asynchronously(
        self,
        layer,
        background_color,
        callback,
        error_callback: Callable[[str], None] | None = None,
    ):
        """
        Parses a layer's image in a background thread to generate partitions,
        keeping the UI responsive.
        """
        from PySide6.QtCore import Qt, QThreadPool

        self.statusBar().showMessage(self.tr("Analyzing image..."))
        self.setEnabled(False)

        worker = ParseImageWorker(layer.image, background_color)
        self._active_workers.add(worker)

        def on_finished(partitions):
            self._active_workers.discard(worker)
            layer._partitions = partitions
            self.statusBar().clearMessage()
            self.setEnabled(True)
            callback(layer)

        def on_error(err):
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

    def setup_mcp_bridge(self, bridge):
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
        bridge.delete_partition_requested.connect(self._on_mcp_delete_partition)
        bridge.update_layer_partitions_requested.connect(self._on_mcp_update_layer_partitions)
        bridge.undo_requested.connect(self._on_mcp_undo)
        bridge.redo_requested.connect(self._on_mcp_redo)
        bridge.set_project_properties_requested.connect(self._on_mcp_set_project_properties)
        bridge.get_stitch_plan_summary_requested.connect(self._on_mcp_get_stitch_plan_summary)
        bridge.export_embroidery_requested.connect(self._on_mcp_export_embroidery)
        bridge.render_stitch_preview_requested.connect(self._on_mcp_render_stitch_preview)

    @Slot(Future)
    def _on_mcp_get_project_info(self, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return

            layers = []
            for layer in self.state.layers:
                layers.append(
                    {
                        "uuid": layer.uuid,
                        "name": layer.name,
                        "type": "text" if isinstance(layer, TextLayer) else "image",
                        "visible": layer.visible,
                    }
                )
            res = {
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
            future.set_result(res)
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, Future)
    def _on_mcp_get_layer_details(self, layer_uuid: str, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return

            partitions = []
            for p_uuid, partition in layer.partitions.items():
                partitions.append(
                    {
                        "uuid": p_uuid,
                        "name": partition.name,
                        "color": partition.color,
                    }
                )

            res = {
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
            future.set_result(res)
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, Future)
    def _on_mcp_get_layer_image(self, layer_uuid: str, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return

            # TextLayers might not have a raw image in the same way, but they still render to an image.
            # We can serialize layer.image for both ImageLayer and TextLayer.
            base64_data = qimage_to_base64_string(layer.image, "PNG") or ""

            res = {
                "success": True,
                "image_base64": base64_data,
                "width": layer.image.width(),
                "height": layer.image.height(),
            }
            future.set_result(res)
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, str, Future)
    def _on_mcp_get_partition_route(self, layer_uuid: str, partition_uuid: str, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return
            if partition_uuid not in layer.partitions:
                future.set_result(
                    {
                        "success": False,
                        "error": f"Partition {partition_uuid} not found in layer {layer_uuid}",
                    }
                )
                return

            partition = layer.partitions[partition_uuid]
            shapes = []
            for shape in partition.route:
                from shape import Path, Rect

                if isinstance(shape, Rect):
                    shapes.append({"type": "rect", "x": shape.x, "y": shape.y})
                elif isinstance(shape, Path):
                    points = [{"x": p.x, "y": p.y} for p in shape.path]
                    shapes.append({"type": "path", "points": points})

            res = {
                "success": True,
                "shapes": shapes,
            }
            future.set_result(res)
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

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
    ):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return
            if partition_uuid not in layer.partitions:
                future.set_result(
                    {
                        "success": False,
                        "error": f"Partition {partition_uuid} not found in layer {layer_uuid}",
                    }
                )
                return
            partition = layer.partitions[partition_uuid]

            # Convert hex color (e.g., "#ff0000") to integer
            color_str = partition.color.lstrip("#")
            color_int = int(color_str, 16)

            from path_finder import PathFinder
            from shape import Point

            path_finder = PathFinder(layer.image)
            path_nodes = path_finder.find_shortest_pixel_path(
                color_int, (start_x, start_y), (end_x, end_y), use_weights=use_weights
            )

            if not path_nodes:
                future.set_result({"success": False, "error": "No path found"})
                return

            path_nodes = path_finder.remove_redundant_points_from_start_and_end_nodes(path_nodes)
            if simplify:
                points = path_finder.simplify_path_to_points(path_nodes)
            else:
                points = [Point(n[0], n[1]) for n in path_nodes]

            res = {
                "success": True,
                "points": [{"x": p.x, "y": p.y} for p in points],
            }
            future.set_result(res)
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(dict, Future)
    def _on_mcp_add_layer(self, args: dict, future: Future):
        try:
            target_state = self.state
            if target_state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return

            filepath = args.get("filepath")
            text = args.get("text")

            def on_added(layer_obj):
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

            def on_parse_error(err: str) -> None:
                if not future.done():
                    future.set_result({"success": False, "error": f"Failed to parse layer: {err}"})

            if filepath is not None:
                if not isinstance(filepath, str) or not filepath.strip():
                    future.set_result({"success": False, "error": "Invalid image file path"})
                    return
                image = QImage(filepath)
                if image.isNull():
                    future.set_result(
                        {"success": False, "error": f"Failed to load image from {filepath}"}
                    )
                    return
                layer = ImageLayer(filepath)
                layer.name = os.path.basename(filepath) or "Image Layer"
                self._parse_layer_asynchronously(
                    layer,
                    QColor(target_state.canvas_background_color),
                    on_added,
                    error_callback=on_parse_error,
                )
            elif text is not None:
                if not isinstance(text, str) or not text:
                    future.set_result(
                        {"success": False, "error": "text must be a non-empty string"}
                    )
                    return
                font_name = args.get("font_name") or ":/fonts/petscii-charset.bin"
                color_name = args.get("color_name") or "#000000"
                if not isinstance(font_name, str) or not font_name.strip():
                    future.set_result({"success": False, "error": "Invalid font_name"})
                    return
                if not isinstance(color_name, str) or not QColor(color_name).isValid():
                    future.set_result({"success": False, "error": f"Invalid color {color_name!r}"})
                    return
                try:
                    layer = TextLayer(text, font_name, color_name)
                except (OSError, TypeError, ValueError) as exc:
                    future.set_result({"success": False, "error": str(exc)})
                    return
                self._parse_layer_asynchronously(
                    layer,
                    QColor(target_state.canvas_background_color),
                    on_added,
                    error_callback=on_parse_error,
                )
            else:
                future.set_result(
                    {"success": False, "error": "Must provide either 'filepath' or 'text'"}
                )
        except Exception as e:  # noqa: BLE001
            if not future.done():
                future.set_exception(e)

    @Slot(str, Future)
    def _on_mcp_delete_layer(self, layer_uuid: str, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return
            self.state.delete_layer(layer)
            future.set_result({"success": True})
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, Future)
    def _on_mcp_duplicate_layer(self, layer_uuid: str, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return
            self.state.duplicate_layer(layer)
            new_layer_uuid = self.state.selected_layer_uuid
            future.set_result({"success": True, "layer_uuid": new_layer_uuid})
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, Future)
    def _on_mcp_fit_layer_to_hoop(self, layer_uuid: str, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return
            self.state.fit_layer_to_hoop(layer)
            future.set_result({"success": True})
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, dict, Future)
    def _on_mcp_set_layer_properties(self, layer_uuid: str, props: dict, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return

            new_props = copy.deepcopy(layer.properties)

            if "position" in props:
                pos = props["position"]
                if (
                    not isinstance(pos, (list, tuple))
                    or len(pos) != 2
                    or not all(_is_finite_number(v) for v in pos)
                ):
                    future.set_result(
                        {
                            "success": False,
                            "error": "position must be a 2-tuple of finite numbers",
                        }
                    )
                    return
                new_props.position = (float(pos[0]), float(pos[1]))
            if "rotation" in props:
                rot = props["rotation"]
                if not _is_strict_int(rot) or not (0 <= rot <= 360):
                    future.set_result(
                        {"success": False, "error": "rotation must be an integer in [0, 360]"}
                    )
                    return
                new_props.rotation = rot
            if "opacity" in props:
                op = props["opacity"]
                if not _is_finite_number(op) or not (0.0 <= float(op) <= 1.0):
                    future.set_result(
                        {"success": False, "error": "opacity must be a finite number in [0.0, 1.0]"}
                    )
                    return
                new_props.opacity = float(op)
            if "visible" in props:
                vis = props["visible"]
                if not isinstance(vis, bool):
                    future.set_result({"success": False, "error": "visible must be a boolean"})
                    return
                new_props.visible = vis
            if "name" in props:
                name = props["name"]
                if not isinstance(name, str):
                    future.set_result({"success": False, "error": "name must be a string"})
                    return
                new_props.name = name
            if "pixel_size" in props:
                ps = props["pixel_size"]
                if (
                    not isinstance(ps, (list, tuple))
                    or len(ps) != 2
                    or not all(_is_finite_number(v) and float(v) > 0.0 for v in ps)
                ):
                    future.set_result(
                        {
                            "success": False,
                            "error": "pixel_size must be a 2-tuple of finite numbers > 0.0",
                        }
                    )
                    return
                new_props.pixel_size = (float(ps[0]), float(ps[1]))
            if "pixel_aspect_ratio_mode" in props:
                mode = props["pixel_aspect_ratio_mode"]
                if not isinstance(mode, str) or mode not in VALID_PIXEL_ASPECT_RATIO_MODES:
                    allowed = ", ".join(sorted(VALID_PIXEL_ASPECT_RATIO_MODES))
                    future.set_result(
                        {
                            "success": False,
                            "error": f"pixel_aspect_ratio_mode must be one of: {allowed}",
                        }
                    )
                    return
                new_props.pixel_aspect_ratio_mode = mode

            self.state.set_layer_properties(layer, new_props)
            future.set_result({"success": True})
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, str, list, Future)
    def _on_mcp_set_partition_route(
        self, layer_uuid: str, partition_uuid: str, route_list: list, future: Future
    ):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return
            if partition_uuid not in layer.partitions:
                future.set_result(
                    {
                        "success": False,
                        "error": f"Partition {partition_uuid} not found in layer {layer_uuid}",
                    }
                )
                return
            partition = layer.partitions[partition_uuid]
            if not isinstance(route_list, list):
                future.set_result({"success": False, "error": "route must be a list"})
                return

            from shape import Path, Point, Rect

            shapes = []
            for idx, shape_dict in enumerate(route_list):
                if not isinstance(shape_dict, dict):
                    future.set_result(
                        {"success": False, "error": f"Route item at index {idx} must be a dict"}
                    )
                    return
                t = shape_dict.get("type")
                if t == "rect":
                    rx = shape_dict.get("x")
                    ry = shape_dict.get("y")
                    if not (_is_strict_int(rx) and _is_strict_int(ry)):
                        future.set_result(
                            {
                                "success": False,
                                "error": (
                                    f"Rect at index {idx} must have integer 'x' and 'y' coordinates"
                                ),
                            }
                        )
                        return
                    shapes.append(Rect(rx, ry))
                elif t == "path":
                    raw_points = shape_dict.get("points")
                    if not isinstance(raw_points, list) or len(raw_points) < 1:
                        future.set_result(
                            {
                                "success": False,
                                "error": (
                                    f"Path at index {idx} must contain a non-empty 'points' list"
                                ),
                            }
                        )
                        return
                    points = []
                    for pt_idx, pt in enumerate(raw_points):
                        if not isinstance(pt, dict):
                            future.set_result(
                                {
                                    "success": False,
                                    "error": f"Path point {pt_idx} at index {idx} must be a dict",
                                }
                            )
                            return
                        px = pt.get("x")
                        py = pt.get("y")
                        if not (_is_finite_number(px) and _is_finite_number(py)):
                            future.set_result(
                                {
                                    "success": False,
                                    "error": (
                                        f"Path point {pt_idx} at index {idx} must have finite "
                                        "'x' and 'y' coordinates"
                                    ),
                                }
                            )
                            return
                        points.append(Point(px, py))
                    shapes.append(Path(points))
                else:
                    future.set_result({"success": False, "error": f"Unknown shape type: {t}"})
                    return

            self.state.update_partition_route(layer, partition, shapes)
            future.set_result({"success": True})
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, str, Future)
    def _on_mcp_delete_partition(self, layer_uuid: str, partition_uuid: str, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return
            if partition_uuid not in layer.partitions:
                future.set_result(
                    {"success": False, "error": f"Partition {partition_uuid} not found"}
                )
                return
            partition = layer.partitions[partition_uuid]
            self.state.delete_partition(layer, partition)
            future.set_result({"success": True})
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, list, Future)
    def _on_mcp_update_layer_partitions(
        self, layer_uuid: str, partition_uuids: list, future: Future
    ):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return

            new_partitions = {}
            for p_uuid in partition_uuids:
                if p_uuid not in layer.partitions:
                    future.set_result(
                        {"success": False, "error": f"Partition {p_uuid} not found in layer"}
                    )
                    return
                new_partitions[p_uuid] = layer.partitions[p_uuid]

            self.state.update_layer_partitions(layer, new_partitions)
            future.set_result({"success": True})
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(Future)
    def _on_mcp_undo(self, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            self.state.undo_stack.undo()
            future.set_result({"success": True})
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(Future)
    def _on_mcp_redo(self, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            self.state.undo_stack.redo()
            future.set_result({"success": True})
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(int)
    def _on_undo_stack_index_changed(self, index: int):
        from PySide6.QtGui import QUndoStack

        stack = self.sender()
        if not isinstance(stack, QUndoStack):
            return

        last_index = self._last_stack_indexes.get(stack, 0)
        self._last_stack_indexes[stack] = index

        # Only show if it's the active stack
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

    @Slot(dict, Future)
    def _on_mcp_set_project_properties(self, props: dict, future: Future):
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return

            validated: dict[str, object] = {}
            if "hoop_size" in props:
                hs = props["hoop_size"]
                if (
                    not isinstance(hs, (list, tuple))
                    or len(hs) != 2
                    or not all(_is_finite_number(v) and 0.1 < float(v) <= 5000.0 for v in hs)
                ):
                    future.set_result(
                        {
                            "success": False,
                            "error": "hoop_size must be a 2-tuple of finite numbers in (0.1, 5000.0]",
                        }
                    )
                    return
                validated["hoop_size"] = (float(hs[0]), float(hs[1]))
            if "hoop_visible" in props:
                hv = props["hoop_visible"]
                if not isinstance(hv, bool):
                    future.set_result({"success": False, "error": "hoop_visible must be a boolean"})
                    return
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
                        future.set_result(
                            {
                                "success": False,
                                "error": f"{color_key} must be a valid color string",
                            }
                        )
                        return
                    validated[color_key] = cval
            if "zoom_factor" in props:
                zf = props["zoom_factor"]
                if not _is_finite_number(zf) or not (0.05 <= float(zf) <= 64.0):
                    future.set_result(
                        {
                            "success": False,
                            "error": "zoom_factor must be a finite number in [0.05, 64.0]",
                        }
                    )
                    return
                validated["zoom_factor"] = float(zf)

            if "hoop_size" in validated:
                self.state.hoop_size = validated["hoop_size"]
            if "hoop_visible" in validated:
                self.state.hoop_visible = validated["hoop_visible"]
            if "hoop_color" in validated:
                self.state.hoop_color = validated["hoop_color"]
            if "canvas_background_color" in validated:
                self.state.canvas_background_color = validated["canvas_background_color"]
            if "partition_foreground_color" in validated:
                self.state.partition_foreground_color = validated["partition_foreground_color"]
            if "partition_background_color" in validated:
                self.state.partition_background_color = validated["partition_background_color"]
            if "zoom_factor" in validated:
                self.state.zoom_factor = validated["zoom_factor"]

            future.set_result({"success": True})
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, dict, Future)
    def _on_mcp_set_layer_embroidery_params(
        self, layer_uuid: str, params: dict, future: Future
    ) -> None:
        """Validate and apply an MCP embroidery parameter update onto the undo stack.

        Args:
            layer_uuid: Target layer UUID string.
            params: Partial dict of validated embroidery parameter overrides.
            future: Concurrent future resolved with the updated parameters or error.
        """
        try:
            if self.state is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            layer = self.state.get_layer_for_uuid(layer_uuid)
            if layer is None:
                future.set_result({"success": False, "error": f"Layer {layer_uuid} not found"})
                return

            try:
                updated = _validate_embroidery_param_updates(layer.embroidery_params, params)
            except ValueError as exc:
                future.set_result({"success": False, "error": str(exc)})
                return

            self.state.set_layer_embroidery_params(layer, updated)
            future.set_result(
                {"success": True, "embroidery_params": asdict(layer.embroidery_params)}
            )
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(Future)
    def _on_mcp_get_stitch_plan_summary(self, future: Future) -> None:
        """Flush digitization and return stitch statistics, warnings, and color blocks.

        Args:
            future: Concurrent future resolved with the serialized plan summary dict.
        """
        try:
            doc = self.active_document
            if self.state is None or doc is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return

            plan = self._flush_active_stitch_plan()
            if plan is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            stats = plan.compute_stats()
            coalesced = plan.coalesced_export_blocks()
            warnings = collect_stitch_plan_warnings(
                plan, stats=stats, hoop_size_mm=plan.hoop_size_mm
            )
            blocks = [
                {
                    "index": idx,
                    "color_hex": blk.color_hex,
                    "thread_name": blk.thread.name,
                    "stitch_count": blk.needle_stitch_count,
                }
                for idx, blk in enumerate(coalesced)
            ]
            future.set_result(
                {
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
            )
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, str, bool, Future)
    def _on_mcp_export_embroidery(
        self, filepath: str, origin_mode: str, snap_to_pec: bool, future: Future
    ) -> None:
        """Validate MCP export arguments, flush digitization, and write a stitch file.

        Args:
            filepath: Destination stitch file path with a supported extension.
            origin_mode: Export origin convention (``"design_center"`` or ``"hoop_center"``).
            snap_to_pec: Whether to quantize exported thread colors to the Brother PEC palette.
            future: Concurrent future resolved with export summary metadata or error.
        """
        try:
            doc = self.active_document
            if self.state is None or doc is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return

            # Validate path safety, extension, and parent directory via shared exporter guard.
            if not isinstance(filepath, str):
                future.set_result({"success": False, "error": "Invalid export file path"})
                return
            try:
                _, ext = _validate_output_path(filepath)
            except EmbroideryExportError as exc:
                future.set_result({"success": False, "error": str(exc)})
                return
            abs_path = os.path.abspath(filepath)

            if not isinstance(origin_mode, str) or origin_mode not in VALID_ORIGIN_MODES:
                future.set_result(
                    {
                        "success": False,
                        "error": (
                            f"Invalid origin_mode {origin_mode!r}; expected 'design_center' or "
                            "'hoop_center'"
                        ),
                    }
                )
                return

            if not isinstance(snap_to_pec, bool):
                future.set_result({"success": False, "error": "snap_to_pec must be a boolean"})
                return

            plan = self._flush_active_stitch_plan()
            if plan is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return
            try:
                self.state.export_to_embroidery(
                    abs_path,
                    stitch_plan=plan,
                    origin_mode=origin_mode,
                    snap_to_pec=snap_to_pec,
                    remember_settings=False,
                )
            except (EmbroideryExportError, OSError, ValueError) as exc:
                future.set_result({"success": False, "error": str(exc)})
                return

            resolved_plan = EmbroideryExporter().resolve_export_plan(plan, snap_to_pec=snap_to_pec)
            stats = resolved_plan.compute_stats()
            warnings = collect_stitch_plan_warnings(
                resolved_plan,
                stats=stats,
                hoop_size_mm=resolved_plan.hoop_size_mm,
            )
            future.set_result(
                {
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
            )
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)

    @Slot(str, object, bool, Future)
    def _on_mcp_render_stitch_preview(
        self, view_mode: str, max_stitches: object, show_hoop: bool, future: Future
    ) -> None:
        """Render the active project in the requested view mode to a Base64 PNG.

        Args:
            view_mode: Render mode string (``"pixel"``, ``"realistic"``, or ``"technical"``).
            max_stitches: Optional non-negative stitch limit for partial playback preview.
            show_hoop: Whether to draw the embroidery hoop outline in the preview.
            future: Concurrent future resolved with PNG dimensions and Base64 payload.
        """
        try:
            doc = self.active_document
            if self.state is None or doc is None:
                future.set_result({"success": False, "error": "No project loaded"})
                return

            mode_map = {
                "pixel": ViewMode.PIXEL,
                "realistic": ViewMode.REALISTIC_STITCH,
                "technical": ViewMode.TECHNICAL_STITCH,
            }
            if not isinstance(view_mode, str) or view_mode not in mode_map:
                future.set_result(
                    {
                        "success": False,
                        "error": "view_mode must be one of 'pixel', 'realistic', 'technical'",
                    }
                )
                return

            if max_stitches is not None and (not _is_strict_int(max_stitches) or max_stitches < 0):
                future.set_result(
                    {"success": False, "error": "max_stitches must be None or an integer >= 0"}
                )
                return

            if not isinstance(show_hoop, bool):
                future.set_result({"success": False, "error": "show_hoop must be a boolean"})
                return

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
                future.set_result({"success": False, "error": "Failed to render preview image"})
                return

            future.set_result(
                {
                    "success": True,
                    "view_mode": view_mode,
                    "max_stitches": max_stitches,
                    "width": qimage.width(),
                    "height": qimage.height(),
                    "image_base64": qimage_to_base64_string(qimage, "PNG") or "",
                }
            )
        except Exception as e:  # noqa: BLE001
            future.set_exception(e)


class ParseImageWorkerSignals(QObject):
    finished = Signal(dict)
    error = Signal(str)


class ParseImageWorker(QRunnable):
    def __init__(self, image: QImage, bg_color: QColor | None):
        super().__init__()
        self.image = image
        self.bg_color = bg_color
        self.signals = ParseImageWorkerSignals()

    def run(self):
        try:
            from image_parser import ImageParser

            parser = ImageParser(self.image, self.bg_color)
            self.signals.finished.emit(parser.partitions)
        except Exception as e:  # noqa: BLE001
            self.signals.error.emit(str(e))


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setApplicationName("Pixem")
    app.setOrganizationName("Retro Moe")
    app.setOrganizationDomain("retro.moe")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
