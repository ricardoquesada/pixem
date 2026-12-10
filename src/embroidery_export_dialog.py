"""Pre-export confirmation and options dialog for machine embroidery export.

Displays stitch telemetry, non-blocking hoop and color-stop warnings, coordinate
origin selection, thread palette selection, and palette snapping before writing
machine files.
"""

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from embroidery.exporter import EmbroideryExporter
from embroidery.model import (
    PES_MAX_COLOR_STOPS,
    StitchPlan,
    collect_stitch_plan_warnings,
)
from embroidery.threads import DEFAULT_THREAD_PALETTE_ID, resolve_thread_palette_id
from preferences import Preferences, get_global_preferences
from thread_palette_ui import populate_thread_palette_combo, prompt_import_gpl_palette

__all__ = [
    "PES_MAX_COLOR_STOPS",
    "EmbroideryExportOptionsDialog",
]


class EmbroideryExportOptionsDialog(QDialog):
    """Modal options dialog showing telemetry, warnings, origin, and palette controls."""

    def __init__(
        self,
        plan: StitchPlan,
        hoop_size_mm: tuple[float, float],
        default_origin_mode: str = "design_center",
        default_snap_to_pec: bool = False,
        default_thread_palette: str = DEFAULT_THREAD_PALETTE_ID,
        preferences: Preferences | None = None,
        parent: QWidget | None = None,
    ):
        """Initialize the pre-export options dialog.

        Args:
            plan: Complete ``StitchPlan`` used to populate summary telemetry.
            hoop_size_mm: Active hoop dimensions ``(width_mm, height_mm)``.
            default_origin_mode: Initial origin mode (``"design_center"`` or
                ``"hoop_center"``).
            default_snap_to_pec: Initial state of the palette snapping checkbox.
            default_thread_palette: Initial embroidery thread palette identifier.
            preferences: Optional ``Preferences`` instance for custom palette import,
                or ``None`` to use ``get_global_preferences()``.
            parent: Optional parent widget, or ``None``.
        """
        super().__init__(parent)
        self.setWindowTitle(self.tr("Embroidery Export Options"))
        self.setMinimumWidth(460)

        self._plan = plan
        self._hoop_size_mm = hoop_size_mm
        self._preferences = preferences if preferences is not None else get_global_preferences()
        self._exporter = EmbroideryExporter()
        self._stats = plan.compute_stats()
        self._warnings: list[str] = []

        self._setup_ui(default_origin_mode, default_snap_to_pec, default_thread_palette)

    def _setup_ui(
        self,
        default_origin_mode: str,
        default_snap_to_pec: bool,
        default_thread_palette: str,
    ) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(10)

        # 1. Stitch telemetry summary
        summary_group = QGroupBox(self.tr("Stitch Summary"))
        summary_layout = QFormLayout(summary_group)

        self._total_stitches_label = QLabel()
        self._color_stops_label = QLabel()
        self._trims_jumps_label = QLabel()
        self._dimensions_label = QLabel()
        self._duration_label = QLabel()

        summary_layout.addRow(self.tr("Total Stitches:"), self._total_stitches_label)
        summary_layout.addRow(self.tr("Color Stops:"), self._color_stops_label)
        summary_layout.addRow(self.tr("Trims / Jumps:"), self._trims_jumps_label)
        summary_layout.addRow(self.tr("Dimensions:"), self._dimensions_label)
        summary_layout.addRow(self.tr("Estimated Time:"), self._duration_label)
        root.addWidget(summary_group)

        # 2. Export options
        options_group = QGroupBox(self.tr("Export Settings"))
        options_layout = QFormLayout(options_group)

        self._origin_combo = QComboBox()
        self._origin_combo.addItem(self.tr("Design Center (Recommended)"), "design_center")
        self._origin_combo.addItem(self.tr("Hoop / Canvas Center"), "hoop_center")
        origin_idx = self._origin_combo.findData(default_origin_mode)
        if origin_idx >= 0:
            self._origin_combo.setCurrentIndex(origin_idx)
        options_layout.addRow(self.tr("Origin Alignment:"), self._origin_combo)

        palette_row = QHBoxLayout()
        self._palette_combo = QComboBox()
        populate_thread_palette_combo(self._palette_combo, default_thread_palette)
        self._palette_combo.currentIndexChanged.connect(lambda _idx=0: self._refresh_summary())
        self._import_palette_btn = QPushButton(self.tr("Import .gpl..."))
        self._import_palette_btn.clicked.connect(self._on_import_palette_clicked)
        palette_row.addWidget(self._palette_combo, 1)
        palette_row.addWidget(self._import_palette_btn)
        options_layout.addRow(self.tr("Thread Palette:"), palette_row)

        self._snap_pec_checkbox = QCheckBox(self.tr("Snap thread colors to selected palette"))
        self._snap_pec_checkbox.setChecked(bool(default_snap_to_pec))
        self._snap_pec_checkbox.setToolTip(
            self.tr(
                "When unchecked, preserves exact partition RGB thread colors while tagging "
                "nearest catalog metadata from the selected palette. When checked, quantizes "
                "threads to the nearest palette catalog color and merges identical adjacent stops."
            )
        )
        self._snap_pec_checkbox.toggled.connect(lambda _checked=False: self._refresh_summary())
        options_layout.addRow(self.tr("Color Snapping:"), self._snap_pec_checkbox)
        root.addWidget(options_group)

        # 3. Non-blocking warning banner
        self._warnings_label = QLabel()
        self._warnings_label.setWordWrap(True)
        self._warnings_label.setTextFormat(Qt.TextFormat.PlainText)
        self._warnings_label.setStyleSheet(
            "QLabel { background-color: #fff3cd; color: #664d03; "
            "border: 1px solid #ffecb5; border-radius: 4px; padding: 8px; }"
        )
        root.addWidget(self._warnings_label)

        # 4. Standard buttons
        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self._ok_btn = button_box.button(QDialogButtonBox.StandardButton.Ok)
        if self._ok_btn is not None:
            self._ok_btn.setText(self.tr("Export..."))
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        root.addWidget(button_box)

        self._refresh_summary()

    def _on_import_palette_clicked(self) -> None:
        imported = prompt_import_gpl_palette(self, self._preferences)
        if imported is None:
            return
        populate_thread_palette_combo(self._palette_combo, imported.palette_id)
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        """Recompute telemetry and warnings for the current palette and snap settings."""
        resolved_plan = self._exporter.resolve_export_plan(
            self._plan,
            snap_to_pec=self.snap_to_pec,
            thread_palette=self.thread_palette,
        )
        stats = resolved_plan.compute_stats()
        self._stats = stats
        self._warnings = collect_stitch_plan_warnings(
            resolved_plan,
            stats=stats,
            hoop_size_mm=self._hoop_size_mm,
        )

        color_stops = stats.color_changes + (1 if stats.total_stitches > 0 else 0)
        if stats.bounds_mm is not None:
            min_x, min_y, max_x, max_y = stats.bounds_mm
            dims_text = f"{(max_x - min_x):.1f} x {(max_y - min_y):.1f} mm"
        else:
            dims_text = "0.0 x 0.0 mm"

        duration_sec = stats.estimated_duration_sec
        if duration_sec <= 0:
            duration_text = "0 s"
        elif duration_sec < 60:
            duration_text = f"~{round(duration_sec)} s"
        else:
            duration_text = f"~{max(1, round(duration_sec / 60.0))} min"

        self._total_stitches_label.setText(f"{stats.total_stitches:,}")
        self._color_stops_label.setText(f"{color_stops} ({stats.color_changes} changes)")
        self._trims_jumps_label.setText(
            f"{stats.total_trims:,} trims · {stats.total_jumps:,} jumps"
        )
        self._dimensions_label.setText(
            f"{dims_text}  (Hoop: {self._hoop_size_mm[0]:.0f} x {self._hoop_size_mm[1]:.0f} mm)"
        )
        self._duration_label.setText(duration_text)

        display_warnings = list(self._warnings)
        if stats.total_stitches <= 0:
            empty_msg = self.tr("Design contains zero stitches and cannot be exported.")
            if empty_msg not in display_warnings:
                display_warnings.insert(0, empty_msg)

        if display_warnings:
            self._warnings_label.setText("\n".join(f"• {msg}" for msg in display_warnings))
            self._warnings_label.setVisible(True)
        else:
            self._warnings_label.setVisible(False)

        if self._ok_btn is not None:
            self._ok_btn.setEnabled(stats.total_stitches > 0)

    @property
    def origin_mode(self) -> str:
        """Selected stitch coordinate origin mode ('design_center' or 'hoop_center')."""
        return str(self._origin_combo.currentData())

    @property
    def snap_to_pec(self) -> bool:
        """True if colors should be snapped to the selected palette instead of exact hex."""
        return self._snap_pec_checkbox.isChecked()

    @property
    def thread_palette(self) -> str:
        """Selected embroidery thread palette identifier."""
        return resolve_thread_palette_id(self._palette_combo.currentData())

    @property
    def warnings(self) -> Sequence[str]:
        """Non-blocking warnings displayed in this dialog."""
        return list(self._warnings)
