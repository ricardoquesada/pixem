# Pixem
# Copyright 2025 - Ricardo Quesada

"""Interactive live-preview dialog for embroidery reports and 1:1 scale printing."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, override

from PySide6.QtCore import QPointF, Qt, QTimer, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtPrintSupport import QPrintDialog, QPrinter, QPrintPreviewWidget
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGraphicsView,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from embroidery import (
    DEFAULT_THREAD_PALETTE_ID,
    EmbroideryExporter,
    EmbroideryExportError,
    EmbroideryReportData,
    ReportEstimationConfig,
    ReportOptions,
    StitchPlan,
    build_report_data,
    resolve_thread_palette_id,
)
from preferences import Preferences, get_global_preferences
from report_renderer import EmbroideryReportRenderer, build_page_layout, export_report_pdf
from thread_palette_ui import populate_thread_palette_combo, prompt_import_gpl_palette
from viewport_zoom import ViewportZoomController

_PREVIEW_DEBOUNCE_MS = 120
_LEFT_PANE_MIN_WIDTH = 310
_UNSAFE_FILENAME_CHARS_RE = re.compile(r'[\\/:*?"<>|]+')


def _data_cache_key(options: ReportOptions) -> tuple[Any, ...]:
    """Return the subset of ``ReportOptions`` that affects ``build_report_data``.

    Layout-only changes (paper size, orientation, enabled sections, and tiling)
    keep the same cache key and reuse ``self._report_data``.
    """
    est = options.estimation
    return (
        options.snap_to_pec,
        options.thread_palette,
        options.origin_mode,
        est.machine_spm,
        est.trim_seconds,
        est.color_change_seconds,
        est.setup_seconds,
        est.upper_thread_factor,
        est.bobbin_thread_factor,
    )


class EmbroideryReportDialog(QDialog):
    """Two-pane interactive dialog for configuring, previewing, printing, and exporting reports."""

    def __init__(
        self,
        plan: StitchPlan,
        project_title: str = "Pixem Design",
        default_origin_mode: str = "design_center",
        default_snap_to_pec: bool = False,
        default_pdf_path: str | None = None,
        preferences: Preferences | None = None,
        parent: QWidget | None = None,
        default_thread_palette: str | None = None,
    ):
        """Initialize the Embroidery Report & 1:1 Scale Printing dialog.

        Args:
            plan: Complete ``StitchPlan`` to render and inspect.
            project_title: Human-readable title displayed in page headers.
            default_origin_mode: Initial origin mode (``"design_center"`` or
                ``"hoop_center"``).
            default_snap_to_pec: Initial thread palette snapping state.
            default_pdf_path: Optional suggested project or PDF file path.
            preferences: Optional ``Preferences`` instance (defaults to global
                singleton when omitted, enabling hermetic testing).
            parent: Optional parent widget.
            default_thread_palette: Initial thread palette identifier, or None to
                fall back to ``preferences.get_thread_palette()``.
        """
        super().__init__(parent)
        self.setWindowTitle(self.tr("Embroidery Report & 1:1 Scale Print"))
        self.resize(1120, 760)
        self.setMinimumSize(820, 560)

        self._plan = plan
        self._project_title = project_title or self.tr("Pixem Design")
        self._default_pdf_path = default_pdf_path
        self._preferences = preferences if preferences is not None else get_global_preferences()
        self._exporter = EmbroideryExporter()

        self._printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        if not self._printer.isValid():
            # Fallback to PdfFormat on printerless headless environments (e.g., CI).
            self._printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(_PREVIEW_DEBOUNCE_MS)
        self._debounce_timer.timeout.connect(self._refresh_preview)

        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.setInterval(3000)

        self._report_data: EmbroideryReportData | None = None
        self._report_data_key: tuple[Any, ...] | None = None
        self._renderer: EmbroideryReportRenderer | None = None

        saved_settings = self._preferences.get_report_settings()
        resolved_palette = resolve_thread_palette_id(
            default_thread_palette
            if default_thread_palette is not None
            else getattr(
                self._preferences, "get_thread_palette", lambda: DEFAULT_THREAD_PALETTE_ID
            )()
        )
        self._setup_ui(saved_settings, default_origin_mode, default_snap_to_pec, resolved_palette)
        self._feedback_timer.timeout.connect(self._feedback_label.clear)
        self._current_options = self._collect_options()
        self._connect_signals()

        self._sync_section_dependent_controls()
        self._refresh_preview()

    def _setup_ui(
        self,
        saved_settings: dict[str, Any],
        default_origin_mode: str,
        default_snap_to_pec: bool,
        default_thread_palette: str = DEFAULT_THREAD_PALETTE_ID,
    ) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(8, 8, 8, 8)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        root_layout.addWidget(splitter)

        left_container = self._build_left_pane(
            saved_settings,
            default_origin_mode,
            default_snap_to_pec,
            default_thread_palette,
        )
        right_container = self._build_right_pane()

        splitter.addWidget(left_container)
        splitter.addWidget(right_container)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([340, 760])

    def _build_left_pane(
        self,
        saved_settings: dict[str, Any],
        default_origin_mode: str,
        default_snap_to_pec: bool,
        default_thread_palette: str = DEFAULT_THREAD_PALETTE_ID,
    ) -> QWidget:
        left_container = QWidget(self)
        left_container.setMinimumWidth(_LEFT_PANE_MIN_WIDTH)
        left_layout = QVBoxLayout(left_container)
        left_layout.setContentsMargins(0, 0, 4, 0)
        left_layout.setSpacing(8)

        scroll_area = QScrollArea(left_container)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)

        controls_widget = QWidget(scroll_area)
        controls_layout = QVBoxLayout(controls_widget)
        controls_layout.setContentsMargins(2, 2, 6, 2)
        controls_layout.setSpacing(10)

        controls_layout.addWidget(self._build_page_setup_group(saved_settings))
        controls_layout.addWidget(self._build_sections_group(saved_settings))
        controls_layout.addWidget(
            self._build_rendering_group(
                saved_settings,
                default_origin_mode,
                default_snap_to_pec,
                default_thread_palette,
            )
        )
        controls_layout.addWidget(self._build_estimation_group(saved_settings))
        controls_layout.addStretch(1)

        scroll_area.setWidget(controls_widget)
        left_layout.addWidget(scroll_area, 1)

        self._feedback_label = QLabel(self)
        self._feedback_label.setWordWrap(True)
        self._feedback_label.setStyleSheet("color: #2563eb; font-size: 11px;")
        left_layout.addWidget(self._feedback_label)

        left_layout.addLayout(self._build_action_buttons())
        return left_container

    def _build_page_setup_group(self, saved_settings: dict[str, Any]) -> QGroupBox:
        group = QGroupBox(self.tr("Page Setup"), self)
        form = QFormLayout(group)

        self._paper_combo = QComboBox(group)
        self._paper_combo.addItem(self.tr("Letter (8.5 × 11 in)"), "letter")
        self._paper_combo.addItem(self.tr("A4 (210 × 297 mm)"), "a4")
        paper_idx = self._paper_combo.findData(saved_settings.get("paper_size", "letter"))
        if paper_idx >= 0:
            self._paper_combo.setCurrentIndex(paper_idx)
        form.addRow(self.tr("Paper Size:"), self._paper_combo)

        self._orientation_combo = QComboBox(group)
        self._orientation_combo.addItem(self.tr("Portrait"), "portrait")
        self._orientation_combo.addItem(self.tr("Landscape"), "landscape")
        orient_idx = self._orientation_combo.findData(saved_settings.get("orientation", "portrait"))
        if orient_idx >= 0:
            self._orientation_combo.setCurrentIndex(orient_idx)
        form.addRow(self.tr("Orientation:"), self._orientation_combo)
        return group

    def _build_sections_group(self, saved_settings: dict[str, Any]) -> QGroupBox:
        group = QGroupBox(self.tr("Report Sections"), self)
        layout = QVBoxLayout(group)
        layout.setSpacing(6)

        self._overview_cb = QCheckBox(self.tr("Job Overview"), group)
        self._overview_cb.setChecked(bool(saved_settings.get("include_overview", True)))
        layout.addWidget(self._overview_cb)

        self._color_sequence_cb = QCheckBox(self.tr("Color Sequence"), group)
        self._color_sequence_cb.setChecked(bool(saved_settings.get("include_color_sequence", True)))
        layout.addWidget(self._color_sequence_cb)

        self._scale_template_cb = QCheckBox(self.tr("1:1 Placement Template"), group)
        self._scale_template_cb.setChecked(bool(saved_settings.get("include_scale_template", True)))
        layout.addWidget(self._scale_template_cb)

        template_sub_form = QFormLayout()
        template_sub_form.setContentsMargins(18, 2, 0, 0)

        self._include_hoop_cb = QCheckBox(self.tr("Include Hoop Outline"), group)
        self._include_hoop_cb.setChecked(bool(saved_settings.get("include_hoop_in_template", True)))
        template_sub_form.addRow(self._include_hoop_cb)

        self._auto_rotate_cb = QCheckBox(self.tr("Auto-Rotate to Fit"), group)
        self._auto_rotate_cb.setChecked(bool(saved_settings.get("auto_rotate_template", True)))
        template_sub_form.addRow(self._auto_rotate_cb)

        self._tile_overlap_spin = QDoubleSpinBox(group)
        self._tile_overlap_spin.setRange(0.0, 30.0)
        self._tile_overlap_spin.setSingleStep(1.0)
        self._tile_overlap_spin.setDecimals(1)
        self._tile_overlap_spin.setSuffix(self.tr(" mm"))
        self._tile_overlap_spin.setValue(float(saved_settings.get("tile_overlap_mm", 10.0)))
        template_sub_form.addRow(self.tr("Tile Overlap:"), self._tile_overlap_spin)

        layout.addLayout(template_sub_form)
        return group

    def _build_rendering_group(
        self,
        saved_settings: dict[str, Any],
        default_origin_mode: str,
        default_snap_to_pec: bool,
        default_thread_palette: str = DEFAULT_THREAD_PALETTE_ID,
    ) -> QGroupBox:
        group = QGroupBox(self.tr("Rendering & Thread Palette"), self)
        form = QFormLayout(group)

        self._render_style_combo = QComboBox(group)
        self._render_style_combo.addItem(self.tr("Realistic Thread"), "realistic")
        self._render_style_combo.addItem(self.tr("Technical Vectors"), "technical")
        style_idx = self._render_style_combo.findData(
            saved_settings.get("render_style", "realistic")
        )
        if style_idx >= 0:
            self._render_style_combo.setCurrentIndex(style_idx)
        form.addRow(self.tr("Render Style:"), self._render_style_combo)

        self._show_jumps_cb = QCheckBox(self.tr("Show Jump Stitches"), group)
        self._show_jumps_cb.setChecked(bool(saved_settings.get("show_jump_stitches", False)))
        form.addRow(self._show_jumps_cb)

        self._show_ghost_cb = QCheckBox(
            self.tr("Show Design Silhouette in Swatch Previews"),
            group,
        )
        self._show_ghost_cb.setChecked(bool(saved_settings.get("show_ghost_silhouette", True)))
        form.addRow(self._show_ghost_cb)

        palette_row = QHBoxLayout()
        self._palette_combo = QComboBox(group)
        populate_thread_palette_combo(self._palette_combo, default_thread_palette)
        self._import_palette_btn = QPushButton(self.tr("Import .gpl..."), group)
        self._import_palette_btn.clicked.connect(self._on_import_palette_clicked)
        palette_row.addWidget(self._palette_combo, 1)
        palette_row.addWidget(self._import_palette_btn)
        form.addRow(self.tr("Thread Palette:"), palette_row)

        self._snap_pec_cb = QCheckBox(self.tr("Snap Colors to Selected Palette"), group)
        self._snap_pec_cb.setChecked(bool(default_snap_to_pec))
        form.addRow(self._snap_pec_cb)

        self._origin_combo = QComboBox(group)
        self._origin_combo.addItem(self.tr("Design Center"), "design_center")
        self._origin_combo.addItem(self.tr("Hoop Center"), "hoop_center")
        origin_idx = self._origin_combo.findData(default_origin_mode)
        if origin_idx >= 0:
            self._origin_combo.setCurrentIndex(origin_idx)
        form.addRow(self.tr("Origin Alignment:"), self._origin_combo)
        return group

    def _build_estimation_group(self, saved_settings: dict[str, Any]) -> QGroupBox:
        group = QGroupBox(self.tr("Estimation Settings"), self)
        form = QFormLayout(group)

        self._machine_spm_spin = QSpinBox(group)
        self._machine_spm_spin.setRange(100, 2000)
        self._machine_spm_spin.setSingleStep(50)
        self._machine_spm_spin.setSuffix(self.tr(" SPM"))
        self._machine_spm_spin.setValue(int(saved_settings.get("machine_spm", 700)))
        form.addRow(self.tr("Machine Speed:"), self._machine_spm_spin)

        self._trim_seconds_spin = QDoubleSpinBox(group)
        self._trim_seconds_spin.setRange(0.0, 120.0)
        self._trim_seconds_spin.setSingleStep(0.5)
        self._trim_seconds_spin.setDecimals(1)
        self._trim_seconds_spin.setSuffix(self.tr(" s"))
        self._trim_seconds_spin.setValue(float(saved_settings.get("trim_seconds", 10.0)))
        form.addRow(self.tr("Trim Time:"), self._trim_seconds_spin)

        self._color_change_seconds_spin = QDoubleSpinBox(group)
        self._color_change_seconds_spin.setRange(0.0, 300.0)
        self._color_change_seconds_spin.setSingleStep(0.5)
        self._color_change_seconds_spin.setDecimals(1)
        self._color_change_seconds_spin.setSuffix(self.tr(" s"))
        self._color_change_seconds_spin.setValue(
            float(saved_settings.get("color_change_seconds", 10.0))
        )
        form.addRow(self.tr("Color Change:"), self._color_change_seconds_spin)

        self._setup_seconds_spin = QDoubleSpinBox(group)
        self._setup_seconds_spin.setRange(0.0, 3600.0)
        self._setup_seconds_spin.setSingleStep(5.0)
        self._setup_seconds_spin.setDecimals(1)
        self._setup_seconds_spin.setSuffix(self.tr(" s"))
        self._setup_seconds_spin.setValue(float(saved_settings.get("setup_seconds", 0.0)))
        form.addRow(self.tr("Setup Overhead:"), self._setup_seconds_spin)

        self._upper_factor_spin = QDoubleSpinBox(group)
        self._upper_factor_spin.setRange(1.0, 10.0)
        self._upper_factor_spin.setSingleStep(0.1)
        self._upper_factor_spin.setDecimals(2)
        self._upper_factor_spin.setSuffix("×")
        self._upper_factor_spin.setValue(float(saved_settings.get("upper_thread_factor", 2.0)))
        form.addRow(self.tr("Upper Thread Multiplier:"), self._upper_factor_spin)

        self._bobbin_factor_spin = QDoubleSpinBox(group)
        self._bobbin_factor_spin.setRange(0.5, 10.0)
        self._bobbin_factor_spin.setSingleStep(0.1)
        self._bobbin_factor_spin.setDecimals(2)
        self._bobbin_factor_spin.setSuffix("×")
        self._bobbin_factor_spin.setValue(float(saved_settings.get("bobbin_thread_factor", 1.0)))
        form.addRow(self.tr("Bobbin Thread Multiplier:"), self._bobbin_factor_spin)
        return group

    def _build_action_buttons(self) -> QVBoxLayout:
        buttons_layout = QVBoxLayout()
        buttons_layout.setSpacing(6)

        row_top = QHBoxLayout()
        self._save_defaults_btn = QPushButton(self.tr("Save as Defaults"), self)
        self._export_pdf_btn = QPushButton(self.tr("Export PDF..."), self)
        row_top.addWidget(self._save_defaults_btn)
        row_top.addWidget(self._export_pdf_btn)
        buttons_layout.addLayout(row_top)

        row_bottom = QHBoxLayout()
        self._print_btn = QPushButton(self.tr("Print..."), self)
        self._print_btn.setDefault(True)
        self._close_btn = QPushButton(self.tr("Close"), self)
        row_bottom.addWidget(self._print_btn)
        row_bottom.addWidget(self._close_btn)
        buttons_layout.addLayout(row_bottom)

        return buttons_layout

    def _build_right_pane(self) -> QWidget:
        right_container = QWidget(self)
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(4, 0, 0, 0)
        right_layout.setSpacing(6)

        toolbar_layout = QHBoxLayout()
        toolbar_layout.setSpacing(6)

        self._prev_page_btn = QPushButton(self.tr("Prev"), right_container)
        self._page_label = QLabel(self.tr("Page 0 / 0"), right_container)
        self._next_page_btn = QPushButton(self.tr("Next"), right_container)

        self._zoom_fit_btn = QPushButton(self.tr("Zoom Fit"), right_container)
        self._zoom_100_btn = QPushButton(self.tr("100%"), right_container)
        self._zoom_in_btn = QPushButton(self.tr("Zoom In"), right_container)
        self._zoom_out_btn = QPushButton(self.tr("Zoom Out"), right_container)

        toolbar_layout.addWidget(self._prev_page_btn)
        toolbar_layout.addWidget(self._page_label)
        toolbar_layout.addWidget(self._next_page_btn)
        toolbar_layout.addStretch(1)
        toolbar_layout.addWidget(self._zoom_fit_btn)
        toolbar_layout.addWidget(self._zoom_100_btn)
        toolbar_layout.addWidget(self._zoom_in_btn)
        toolbar_layout.addWidget(self._zoom_out_btn)

        right_layout.addLayout(toolbar_layout)

        self._preview = QPrintPreviewWidget(self._printer, right_container)
        self._preview.setSinglePageViewMode()
        self._preview.fitInView()
        right_layout.addWidget(self._preview, 1)

        self._preview_view = self._preview.findChild(QGraphicsView)
        self._zoom_controller = ViewportZoomController(parent=self)
        if self._preview_view is not None:
            self._zoom_controller.set_viewport(self._preview_view.viewport())
        self._zoom_controller.zoom_by.connect(self._on_preview_zoom_by)
        self._zoom_controller.smart_zoom_requested.connect(self._on_preview_smart_zoom)
        self._zoom_controller.attach(self._preview)
        if self._preview_view is not None:
            self._zoom_controller.attach(self._preview_view.viewport())

        return right_container

    @Slot(float, object, bool)
    def _on_preview_zoom_by(
        self,
        multiplier: float,
        _anchor_vp_pos: QPointF | None,
        _interactive: bool,
    ) -> None:
        if not math.isfinite(multiplier) or multiplier <= 0.0:
            return
        new_zoom = max(0.1, min(8.0, float(self._preview.zoomFactor()) * multiplier))
        if self._preview_view is not None:
            prev_anchor = self._preview_view.transformationAnchor()
            self._preview_view.setTransformationAnchor(
                QGraphicsView.ViewportAnchor.AnchorUnderMouse
            )
            try:
                self._preview.setZoomFactor(new_zoom)
            finally:
                self._preview_view.setTransformationAnchor(prev_anchor)
        else:
            self._preview.setZoomFactor(new_zoom)

    @Slot(object)
    def _on_preview_smart_zoom(self, _anchor_vp_pos: QPointF | None = None) -> None:
        if self._preview.zoomMode() == QPrintPreviewWidget.ZoomMode.FitInView:
            self._preview.setZoomFactor(1.0)
        else:
            self._preview.fitInView()

    def _connect_signals(self) -> None:
        combos = (
            self._paper_combo,
            self._orientation_combo,
            self._render_style_combo,
            self._palette_combo,
            self._origin_combo,
        )
        for combo in combos:
            combo.currentIndexChanged.connect(self._schedule_preview_refresh)

        checkboxes = (
            self._overview_cb,
            self._color_sequence_cb,
            self._scale_template_cb,
            self._include_hoop_cb,
            self._auto_rotate_cb,
            self._show_jumps_cb,
            self._show_ghost_cb,
            self._snap_pec_cb,
        )
        for cb in checkboxes:
            cb.toggled.connect(self._on_control_toggled)

        spinboxes = (
            self._tile_overlap_spin,
            self._machine_spm_spin,
            self._trim_seconds_spin,
            self._color_change_seconds_spin,
            self._setup_seconds_spin,
            self._upper_factor_spin,
            self._bobbin_factor_spin,
        )
        for spin in spinboxes:
            spin.valueChanged.connect(self._schedule_preview_refresh)

        self._save_defaults_btn.clicked.connect(self._on_save_defaults_clicked)
        self._export_pdf_btn.clicked.connect(self._on_export_pdf_clicked)
        self._print_btn.clicked.connect(self._on_print_clicked)
        self._close_btn.clicked.connect(self.accept)

        self._prev_page_btn.clicked.connect(self._on_prev_page)
        self._next_page_btn.clicked.connect(self._on_next_page)
        self._zoom_fit_btn.clicked.connect(self._preview.fitInView)
        self._zoom_100_btn.clicked.connect(lambda: self._preview.setZoomFactor(1.0))
        self._zoom_in_btn.clicked.connect(lambda: self._preview.zoomIn())
        self._zoom_out_btn.clicked.connect(lambda: self._preview.zoomOut())

        self._preview.paintRequested.connect(self._on_paint_requested)
        self._preview.previewChanged.connect(self._sync_navigation_controls)

    @Slot()
    def _on_control_toggled(self, _checked: bool = False) -> None:
        self._sync_section_dependent_controls()
        self._schedule_preview_refresh()

    @Slot()
    def _schedule_preview_refresh(self, *_args: object) -> None:
        self._debounce_timer.start()

    def _sync_section_dependent_controls(self) -> None:
        template_enabled = self._scale_template_cb.isChecked()
        self._include_hoop_cb.setEnabled(template_enabled)
        self._auto_rotate_cb.setEnabled(template_enabled)
        self._tile_overlap_spin.setEnabled(template_enabled)

        color_seq_enabled = self._color_sequence_cb.isChecked()
        self._show_ghost_cb.setEnabled(color_seq_enabled)

        self._sync_action_buttons()

    def _sync_action_buttons(self) -> None:
        has_sections = (
            self._overview_cb.isChecked()
            or self._color_sequence_cb.isChecked()
            or self._scale_template_cb.isChecked()
        )
        self._export_pdf_btn.setEnabled(has_sections)
        self._print_btn.setEnabled(has_sections)

    def _collect_options(self) -> ReportOptions:
        estimation = ReportEstimationConfig(
            machine_spm=int(self._machine_spm_spin.value()),
            trim_seconds=float(self._trim_seconds_spin.value()),
            color_change_seconds=float(self._color_change_seconds_spin.value()),
            setup_seconds=float(self._setup_seconds_spin.value()),
            upper_thread_factor=float(self._upper_factor_spin.value()),
            bobbin_thread_factor=float(self._bobbin_factor_spin.value()),
        )
        return ReportOptions(
            project_title=self._project_title,
            paper_size=str(self._paper_combo.currentData()),
            orientation=str(self._orientation_combo.currentData()),
            include_overview=self._overview_cb.isChecked(),
            include_color_sequence=self._color_sequence_cb.isChecked(),
            include_scale_template=self._scale_template_cb.isChecked(),
            render_style=str(self._render_style_combo.currentData()),
            show_jump_stitches=self._show_jumps_cb.isChecked(),
            show_ghost_silhouette=self._show_ghost_cb.isChecked(),
            include_hoop_in_template=self._include_hoop_cb.isChecked(),
            auto_rotate_template=self._auto_rotate_cb.isChecked(),
            tile_overlap_mm=float(self._tile_overlap_spin.value()),
            origin_mode=str(self._origin_combo.currentData()),
            snap_to_pec=self._snap_pec_cb.isChecked(),
            thread_palette=resolve_thread_palette_id(self._palette_combo.currentData()),
            estimation=estimation,
        )

    @Slot()
    def _on_import_palette_clicked(self) -> None:
        imported = prompt_import_gpl_palette(self, self._preferences)
        if imported is None:
            return
        populate_thread_palette_combo(self._palette_combo, imported.palette_id)
        self._schedule_preview_refresh()

    def _get_renderer(
        self, data: EmbroideryReportData, options: ReportOptions
    ) -> EmbroideryReportRenderer:
        if self._renderer is None:
            self._renderer = EmbroideryReportRenderer(data, options)
        else:
            self._renderer.update_context(data, options)
        return self._renderer

    def _ensure_report_data(self) -> EmbroideryReportData:
        options = self._collect_options()
        self._current_options = options
        key = _data_cache_key(options)
        if self._report_data is None or key != self._report_data_key:
            self._report_data = build_report_data(
                self._plan,
                options,
                exporter=self._exporter,
            )
            self._report_data_key = key
        return self._report_data

    @Slot()
    def _refresh_preview(self) -> None:
        self._ensure_report_data()
        self._sync_action_buttons()
        self._printer.setPageLayout(
            build_page_layout(
                self._current_options.paper_size,
                self._current_options.orientation,
            )
        )
        # Clear any prior QPrintDialog PageRange selection before updating live preview.
        self._printer.setPrintRange(QPrinter.PrintRange.AllPages)
        self._preview.updatePreview()
        self._sync_navigation_controls()

    @Slot(QPrinter)
    def _on_paint_requested(self, printer: QPrinter) -> None:
        data = self._ensure_report_data()
        self._get_renderer(data, self._current_options).render(printer)

    @Slot()
    def _sync_navigation_controls(self) -> None:
        count = self._preview.pageCount()
        current = self._preview.currentPage() if count > 0 else 0
        self._page_label.setText(self.tr("Page {} / {}").format(current, count))
        self._prev_page_btn.setEnabled(count > 0 and current > 1)
        self._next_page_btn.setEnabled(count > 0 and current < count)

    @Slot()
    def _on_prev_page(self) -> None:
        current = self._preview.currentPage()
        if current > 1:
            self._preview.setCurrentPage(current - 1)
            self._sync_navigation_controls()

    @Slot()
    def _on_next_page(self) -> None:
        current = self._preview.currentPage()
        count = self._preview.pageCount()
        if current < count:
            self._preview.setCurrentPage(current + 1)
            self._sync_navigation_controls()

    def _show_feedback(self, message: str) -> None:
        """Display a transient confirmation message above the dialog action buttons."""
        self._feedback_label.setText(message)
        self._feedback_timer.start()

    @Slot()
    def _on_save_defaults_clicked(self) -> None:
        options = self._collect_options()
        est = options.estimation
        self._preferences.set_report_settings(
            {
                "paper_size": options.paper_size,
                "orientation": options.orientation,
                "include_overview": options.include_overview,
                "include_color_sequence": options.include_color_sequence,
                "include_scale_template": options.include_scale_template,
                "render_style": options.render_style,
                "show_jump_stitches": options.show_jump_stitches,
                "show_ghost_silhouette": options.show_ghost_silhouette,
                "include_hoop_in_template": options.include_hoop_in_template,
                "auto_rotate_template": options.auto_rotate_template,
                "tile_overlap_mm": options.tile_overlap_mm,
                "machine_spm": est.machine_spm,
                "trim_seconds": est.trim_seconds,
                "color_change_seconds": est.color_change_seconds,
                "setup_seconds": est.setup_seconds,
                "upper_thread_factor": est.upper_thread_factor,
                "bobbin_thread_factor": est.bobbin_thread_factor,
            }
        )
        self._show_feedback(self.tr("Defaults saved."))

    def _default_pdf_save_path(self) -> str:
        if self._default_pdf_path:
            path = Path(self._default_pdf_path)
            if path.suffix.lower() == ".pdf":
                return str(path)
            stem = path.stem or "pixem_design"
            return str(path.with_name(f"{stem}_report.pdf"))

        safe_title = (
            _UNSAFE_FILENAME_CHARS_RE.sub("_", self._project_title).strip() or "pixem_design"
        )
        return f"{safe_title}_report.pdf"

    @Slot()
    def _on_export_pdf_clicked(self) -> None:
        # Flush pending 120 ms debounce updates so the exported PDF matches the UI controls.
        if self._debounce_timer.isActive():
            self._debounce_timer.stop()
            self._refresh_preview()
        data = self._ensure_report_data()
        options = self._current_options

        suggested = self._default_pdf_save_path()
        filepath, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("Export Embroidery Report PDF"),
            suggested,
            self.tr("PDF Files (*.pdf)"),
        )
        if not filepath:
            return
        if not filepath.lower().endswith(".pdf"):
            filepath = f"{filepath}.pdf"

        try:
            export_report_pdf(filepath, data, options)
        except EmbroideryExportError as exc:
            QMessageBox.warning(self, self.tr("PDF Export Failed"), str(exc))
        except OSError as exc:
            QMessageBox.critical(
                self,
                self.tr("PDF Export Error"),
                self.tr("Could not write PDF report:\n{}").format(exc),
            )
        else:
            self._show_feedback(self.tr("Exported PDF to {}.").format(Path(filepath).name))

    @Slot()
    def _on_print_clicked(self) -> None:
        # Flush pending 120 ms debounce updates before opening the OS print dialog.
        if self._debounce_timer.isActive():
            self._debounce_timer.stop()
            self._refresh_preview()
        data = self._ensure_report_data()
        options = self._current_options

        self._printer.setPageLayout(build_page_layout(options.paper_size, options.orientation))
        self._printer.setDocName(options.project_title)

        prev_output_filename = self._printer.outputFileName()
        prev_output_format = self._printer.outputFormat()
        print_dialog = QPrintDialog(self._printer, self)
        print_dialog.setMinMax(1, max(1, self._preview.pageCount()))
        if print_dialog.exec() != QDialog.DialogCode.Accepted:
            self._printer.setOutputFileName(prev_output_filename)
            self._printer.setOutputFormat(prev_output_format)
            return

        try:
            self._get_renderer(data, options).render(self._printer)
        except EmbroideryExportError as exc:
            QMessageBox.warning(self, self.tr("Print Failed"), str(exc))
        except (OSError, RuntimeError, ValueError) as exc:
            QMessageBox.critical(
                self,
                self.tr("Print Error"),
                self.tr("Could not print embroidery report:\n{}").format(exc),
            )
        finally:
            self._printer.setPrintRange(QPrinter.PrintRange.AllPages)
            self._printer.setOutputFileName(prev_output_filename)
            self._printer.setOutputFormat(prev_output_format)
            self._preview.updatePreview()
            self._sync_navigation_controls()

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        """Stop any pending preview/feedback timers before closing the dialog."""
        # Prevent delayed timer callbacks after dialog teardown in headless tests.
        self._debounce_timer.stop()
        self._feedback_timer.stop()
        super().closeEvent(event)

    @override
    def done(self, result: int) -> None:
        """Stop any pending preview/feedback timers when finishing the dialog."""
        self._debounce_timer.stop()
        self._feedback_timer.stop()
        super().done(result)
