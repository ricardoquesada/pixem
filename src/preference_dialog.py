# Pixem
# Copyright 2025 - Ricardo Quesada
"""Dialog for editing global preferences or document-level properties."""

import functools
import logging
import math
import sys
from dataclasses import dataclass
from enum import IntEnum, auto
from typing import TYPE_CHECKING, override

from PySide6.QtCore import Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
)

from embroidery.fabrics import (
    CUSTOM_FABRIC_PRESET_ID,
    FABRIC_PRESETS,
    resolve_fabric_preset_id,
)
from embroidery.threads import (
    DEFAULT_THREAD_PALETTE_ID,
    get_thread_palette,
    has_thread_palette,
    resolve_thread_palette_id,
)
from image_utils import contrast_text_color
from preferences import Preferences, get_global_preferences
from thread_palette_ui import populate_thread_palette_combo, prompt_import_gpl_palette

if TYPE_CHECKING:
    from state import State

logger = logging.getLogger(__name__)

_MM_PER_INCH = 25.4


class ColorType(IntEnum):
    """Configurable UI color targets managed by the preference dialog."""

    PARTITION_FOREGROUND = auto()
    PARTITION_BACKGROUND = auto()
    CANVAS_BACKGROUND = auto()
    HOOP_FOREGROUND = auto()
    CANVAS_HANDLES = auto()
    BASTING_BOX = auto()


@dataclass
class _ColorEntry:
    """Pairs a color value with the widgets displaying it.

    Attributes:
        color: Currently selected QColor value.
        label: Label widget next to the color button, if constructed.
        button: Push button that opens the color picker, if constructed.
    """

    color: QColor
    label: QLabel | None = None
    button: QPushButton | None = None


def _configure_custom_spinbox(spinbox: QDoubleSpinBox, value: float, *, use_mm: bool) -> None:
    """Configures range, precision, suffix, and value on a hoop dimension spinbox."""
    if use_mm:
        spinbox.setRange(1.0, 2540.0)
        spinbox.setDecimals(1)
        spinbox.setSingleStep(1.0)
        spinbox.setSuffix(" mm")
    else:
        spinbox.setRange(0.1, 100.0)
        spinbox.setDecimals(3)
        spinbox.setSingleStep(0.1)
        spinbox.setSuffix(" in")
    spinbox.setValue(value)


class PreferenceDialog(QDialog):
    """Modal dialog for configuring application or project settings."""

    def __init__(self, settings: "Preferences | State | None" = None):
        """Initializes the instance.

        Args:
            settings: Target settings object (`State` for document properties) or `None` to edit
                global application preferences.
        """
        super().__init__()

        if settings is None:
            self._settings: Preferences | State = get_global_preferences()
            self._is_global = True
        else:
            self._settings = settings
            self._is_global = False

        self._colors = self._init_colors()
        self.setWindowTitle(
            self.tr("Preferences") if self._is_global else self.tr("Document Properties")
        )

        hoop_group_box = self._build_hoop_group()
        canvas_color_group = self._build_canvas_color_group()
        partition_group = self._build_partition_group()
        thread_palette_group = self._build_thread_palette_group()

        self._open_file_startup_checkbox = QCheckBox(self.tr("Open the latest file on startup"))
        if not self._is_global:
            self._open_file_startup_checkbox.setVisible(False)

        if self._is_global:
            self._grid_group_box = self._build_grid_group()
        else:
            self._digitizing_basting_group = self._build_digitizing_basting_group()

        self._button_box = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel | QDialogButtonBox.Apply
        )
        self._button_box.accepted.connect(self.accept)
        self._button_box.rejected.connect(self.reject)
        self._button_box.clicked.connect(self._on_buttonbox_button_clicked)

        main_layout = QVBoxLayout()
        main_layout.addWidget(hoop_group_box)
        main_layout.addWidget(canvas_color_group)
        main_layout.addWidget(partition_group)
        main_layout.addWidget(thread_palette_group)
        if self._is_global:
            main_layout.addWidget(self._grid_group_box)
            main_layout.addWidget(self._open_file_startup_checkbox)
        else:
            main_layout.addWidget(self._digitizing_basting_group)
        main_layout.addWidget(self._button_box)
        self.setLayout(main_layout)

        self._hoop_presets: tuple[tuple[tuple[float, float], QRadioButton], ...] = (
            ((1, 2.5), self._hoop_1_25_radio),
            ((2.5, 1), self._hoop_25_1_radio),
            ((4, 4), self._hoop_4_4_radio),
            ((5, 7), self._hoop_5_7_radio),
            ((7, 5), self._hoop_7_5_radio),
            ((6, 10), self._hoop_6_10_radio),
            ((10, 6), self._hoop_10_6_radio),
        )
        self._populate_initial_values()

    def _init_colors(self) -> dict[ColorType, _ColorEntry]:
        return {
            ColorType.PARTITION_FOREGROUND: _ColorEntry(
                QColor(self._settings.get_partition_foreground_color_name())
            ),
            ColorType.PARTITION_BACKGROUND: _ColorEntry(
                QColor(self._settings.get_partition_background_color_name())
            ),
            ColorType.CANVAS_BACKGROUND: _ColorEntry(
                QColor(self._settings.get_canvas_background_color_name())
            ),
            ColorType.HOOP_FOREGROUND: _ColorEntry(QColor(self._settings.get_hoop_color_name())),
            ColorType.CANVAS_HANDLES: _ColorEntry(
                QColor(get_global_preferences().get_canvas_handle_color_name())
            ),
            ColorType.BASTING_BOX: _ColorEntry(
                QColor(getattr(self._settings, "basting_box_color", "#808080"))
            ),
        }

    def _create_color_row(self, label_text: str, color_type: ColorType) -> QHBoxLayout:
        row_layout = QHBoxLayout()
        label = QLabel(label_text)
        button = QPushButton()
        button.clicked.connect(functools.partial(self._on_choose_color, color_type))
        row_layout.addWidget(label)
        row_layout.addWidget(button)
        entry = self._colors[color_type]
        entry.label = label
        entry.button = button
        self._update_color_label(color_type)
        return row_layout

    def _build_hoop_group(self) -> QGroupBox:
        hoop_group_box = QGroupBox(self.tr("Hoop Properties"))
        hoop_vlayout = QVBoxLayout()

        hoop_size_group_box = QGroupBox(self.tr("Hoop Size"))
        hoop_size_vlayout = QVBoxLayout()
        self._hoop_1_25_radio = QRadioButton(self.tr("1x2.5 in (25x64 mm)"))
        self._hoop_25_1_radio = QRadioButton(self.tr("2.5x1 in (64x25 mm)"))
        self._hoop_4_4_radio = QRadioButton(self.tr("4x4 in (100x100 mm)"))
        self._hoop_5_7_radio = QRadioButton(self.tr("5x7 in (130x180 mm)"))
        self._hoop_7_5_radio = QRadioButton(self.tr("7x5 in (180x130 mm)"))
        self._hoop_6_10_radio = QRadioButton(self.tr("6x10 in (160x260 mm)"))
        self._hoop_10_6_radio = QRadioButton(self.tr("10x6 in (260x160 mm)"))
        self._hoop_custom_radio = QRadioButton(self.tr("Custom:"))

        self._custom_size_x_spinbox = QDoubleSpinBox()
        _configure_custom_spinbox(self._custom_size_x_spinbox, 10.0, use_mm=False)
        self._custom_size_x_spinbox.setEnabled(False)

        self._custom_size_y_spinbox = QDoubleSpinBox()
        _configure_custom_spinbox(self._custom_size_y_spinbox, 10.0, use_mm=False)
        self._custom_size_y_spinbox.setEnabled(False)

        self._custom_unit_combo = QComboBox()
        self._custom_unit_combo.addItems([self.tr("inches"), self.tr("mm")])
        self._custom_unit_combo.setEnabled(False)
        self._custom_unit_combo.currentIndexChanged.connect(self._on_custom_unit_changed)

        self._hoop_custom_radio.toggled.connect(self._custom_size_x_spinbox.setEnabled)
        self._hoop_custom_radio.toggled.connect(self._custom_size_y_spinbox.setEnabled)
        self._hoop_custom_radio.toggled.connect(self._custom_unit_combo.setEnabled)

        custom_layout = QHBoxLayout()
        custom_layout.addWidget(self._hoop_custom_radio)
        custom_layout.addWidget(self._custom_size_x_spinbox)
        custom_layout.addWidget(self._custom_size_y_spinbox)
        custom_layout.addWidget(self._custom_unit_combo)

        for radio in (
            self._hoop_1_25_radio,
            self._hoop_25_1_radio,
            self._hoop_4_4_radio,
            self._hoop_5_7_radio,
            self._hoop_7_5_radio,
            self._hoop_6_10_radio,
            self._hoop_10_6_radio,
        ):
            hoop_size_vlayout.addWidget(radio)
        hoop_size_vlayout.addLayout(custom_layout)

        hoop_size_group_box.setLayout(hoop_size_vlayout)
        hoop_vlayout.addWidget(hoop_size_group_box)
        hoop_vlayout.addLayout(
            self._create_color_row(self.tr("Hoop color"), ColorType.HOOP_FOREGROUND)
        )

        self._visibility_checkbox = QCheckBox(self.tr("Show Hoop Frame"))
        hoop_vlayout.addWidget(self._visibility_checkbox)
        hoop_group_box.setLayout(hoop_vlayout)
        return hoop_group_box

    def _build_canvas_color_group(self) -> QGroupBox:
        canvas_color_group = QGroupBox(self.tr("Canvas Color"))
        canvas_color_vlayout = QVBoxLayout()
        canvas_color_vlayout.addLayout(
            self._create_color_row(self.tr("Background color"), ColorType.CANVAS_BACKGROUND)
        )
        if self._is_global:
            canvas_color_vlayout.addLayout(
                self._create_color_row(self.tr("Handle color"), ColorType.CANVAS_HANDLES)
            )
        canvas_color_group.setLayout(canvas_color_vlayout)
        return canvas_color_group

    def _build_partition_group(self) -> QGroupBox:
        partition_group = QGroupBox(self.tr("Partition Properties"))
        partition_vlayout = QVBoxLayout()
        partition_vlayout.addLayout(
            self._create_color_row(self.tr("Foreground color"), ColorType.PARTITION_FOREGROUND)
        )
        partition_vlayout.addLayout(
            self._create_color_row(self.tr("Background color"), ColorType.PARTITION_BACKGROUND)
        )
        self._delete_point_checkbox = QCheckBox(self.tr("Enable Deleting Points"))
        partition_vlayout.addWidget(self._delete_point_checkbox)
        partition_group.setLayout(partition_vlayout)
        return partition_group

    def _build_thread_palette_group(self) -> QGroupBox:
        palette_group = QGroupBox(self.tr("Embroidery Thread Palette"))
        palette_layout = QHBoxLayout()

        self._thread_palette_combo = QComboBox()
        self._thread_palette_combo.currentIndexChanged.connect(
            self._on_thread_palette_selection_changed
        )
        self._import_palette_btn = QPushButton(self.tr("Import .gpl..."))
        self._import_palette_btn.clicked.connect(self._on_import_palette_clicked)
        self._remove_palette_btn = QPushButton(self.tr("Remove"))
        self._remove_palette_btn.clicked.connect(self._on_remove_palette_clicked)

        palette_layout.addWidget(self._thread_palette_combo, 1)
        palette_layout.addWidget(self._import_palette_btn)
        palette_layout.addWidget(self._remove_palette_btn)
        palette_group.setLayout(palette_layout)
        return palette_group

    def _build_digitizing_basting_group(self) -> QGroupBox:
        group = QGroupBox(self.tr("Fabric Default && Basting Box"))
        layout = QVBoxLayout()

        fabric_row = QHBoxLayout()
        fabric_row.addWidget(QLabel(self.tr("Default Fabric Preset:")))
        self._doc_fabric_combo = QComboBox()
        self._doc_fabric_combo.addItem(self.tr("Custom"), CUSTOM_FABRIC_PRESET_ID)
        for preset in FABRIC_PRESETS:
            self._doc_fabric_combo.addItem(preset.display_name, preset.preset_id)
        fabric_row.addWidget(self._doc_fabric_combo, 1)
        layout.addLayout(fabric_row)

        self._basting_enabled_checkbox = QCheckBox(
            self.tr("Enable Basting Box (sewn first around design)")
        )
        layout.addWidget(self._basting_enabled_checkbox)

        basting_params_row = QHBoxLayout()
        basting_params_row.addWidget(QLabel(self.tr("Margin (mm):")))
        self._basting_margin_spinbox = QDoubleSpinBox()
        self._basting_margin_spinbox.setRange(1.0, 25.0)
        self._basting_margin_spinbox.setDecimals(1)
        self._basting_margin_spinbox.setSingleStep(0.5)
        basting_params_row.addWidget(self._basting_margin_spinbox)

        basting_params_row.addWidget(QLabel(self.tr("Stitch Length (mm):")))
        self._basting_length_spinbox = QDoubleSpinBox()
        self._basting_length_spinbox.setRange(2.0, 12.0)
        self._basting_length_spinbox.setDecimals(1)
        self._basting_length_spinbox.setSingleStep(0.5)
        basting_params_row.addWidget(self._basting_length_spinbox)
        layout.addLayout(basting_params_row)

        layout.addLayout(self._create_color_row(self.tr("Basting color"), ColorType.BASTING_BOX))

        self._remove_overlaps_checkbox = QCheckBox(
            self.tr("Remove Hidden Overlaps (suppress lower stitches covered by upper layers)")
        )
        layout.addWidget(self._remove_overlaps_checkbox)

        bleed_row = QHBoxLayout()
        bleed_row.addWidget(QLabel(self.tr("Overlap Bleed Margin (mm):")))
        self._overlap_bleed_spinbox = QDoubleSpinBox()
        self._overlap_bleed_spinbox.setRange(0.0, 3.0)
        self._overlap_bleed_spinbox.setDecimals(2)
        self._overlap_bleed_spinbox.setSingleStep(0.1)
        bleed_row.addWidget(self._overlap_bleed_spinbox)
        bleed_row.addStretch(1)
        layout.addLayout(bleed_row)

        group.setLayout(layout)
        return group

    def _build_grid_group(self) -> QGroupBox:
        grid_group_box = QGroupBox(self.tr("Grid && Snapping"))
        grid_vlayout = QVBoxLayout()

        grid_size_hlayout = QHBoxLayout()
        grid_size_label = QLabel(self.tr("Grid Size (mm)"))
        self._grid_size_spinbox = QDoubleSpinBox()
        self._grid_size_spinbox.setRange(1.0, 100.0)
        self._grid_size_spinbox.setSingleStep(1.0)
        self._grid_size_spinbox.setValue(self._settings.get_grid_size_mm())
        grid_size_hlayout.addWidget(grid_size_label)
        grid_size_hlayout.addWidget(self._grid_size_spinbox)
        grid_vlayout.addLayout(grid_size_hlayout)

        self._snap_grid_checkbox = QCheckBox(self.tr("Snap to Grid"))
        self._snap_grid_checkbox.setChecked(self._settings.get_snap_to_grid())
        grid_vlayout.addWidget(self._snap_grid_checkbox)

        self._snap_hoop_checkbox = QCheckBox(self.tr("Snap to Hoop"))
        self._snap_hoop_checkbox.setChecked(self._settings.get_snap_to_hoop())
        grid_vlayout.addWidget(self._snap_hoop_checkbox)

        self._snap_layers_checkbox = QCheckBox(self.tr("Snap to Other Layers"))
        self._snap_layers_checkbox.setChecked(self._settings.get_snap_to_layers())
        grid_vlayout.addWidget(self._snap_layers_checkbox)

        grid_group_box.setLayout(grid_vlayout)
        return grid_group_box

    def _match_hoop_preset(self, hoop_size: tuple[float, float]) -> QRadioButton | None:
        """Returns the preset radio button matching ``hoop_size``, or None if custom."""
        for (preset_w, preset_h), radio in self._hoop_presets:
            if math.isclose(hoop_size[0], preset_w, abs_tol=1e-3) and math.isclose(
                hoop_size[1], preset_h, abs_tol=1e-3
            ):
                return radio
        return None

    def _populate_initial_values(self) -> None:
        self._visibility_checkbox.setChecked(self._settings.get_hoop_visible())

        saved_custom = get_global_preferences().get_custom_hoop_size()
        self._custom_size_x_spinbox.setValue(saved_custom[0])
        self._custom_size_y_spinbox.setValue(saved_custom[1])

        hoop_size = self._settings.get_hoop_size()
        matched_radio = self._match_hoop_preset(hoop_size)
        if matched_radio is not None:
            radio_button = matched_radio
        else:
            radio_button = self._hoop_custom_radio
            self._custom_size_x_spinbox.setValue(hoop_size[0])
            self._custom_size_y_spinbox.setValue(hoop_size[1])

        radio_button.setChecked(True)

        if self._is_global:
            self._open_file_startup_checkbox.setChecked(self._settings.get_open_file_on_startup())
            self._delete_point_checkbox.setChecked(self._settings.get_delete_point_enabled())
        else:
            self._delete_point_checkbox.setVisible(False)
            doc_fabric = resolve_fabric_preset_id(
                getattr(self._settings, "fabric_preset", CUSTOM_FABRIC_PRESET_ID)
            )
            fabric_idx = self._doc_fabric_combo.findData(doc_fabric)
            self._doc_fabric_combo.setCurrentIndex(max(fabric_idx, 0))
            self._basting_enabled_checkbox.setChecked(
                bool(getattr(self._settings, "basting_box_enabled", False))
            )
            self._basting_margin_spinbox.setValue(
                float(getattr(self._settings, "basting_box_margin_mm", 5.0))
            )
            self._basting_length_spinbox.setValue(
                float(getattr(self._settings, "basting_box_stitch_length_mm", 6.0))
            )
            self._remove_overlaps_checkbox.setChecked(
                bool(getattr(self._settings, "remove_overlaps", False))
            )
            self._overlap_bleed_spinbox.setValue(
                float(getattr(self._settings, "remove_overlaps_bleed_mm", 0.5))
            )

        initial_palette = resolve_thread_palette_id(self._settings.get_thread_palette())
        populate_thread_palette_combo(self._thread_palette_combo, initial_palette)
        self._update_remove_palette_button_state()

    def _custom_hoop_size_inches(self) -> tuple[float, float]:
        val_x = self._custom_size_x_spinbox.value()
        val_y = self._custom_size_y_spinbox.value()
        if self._custom_unit_combo.currentIndex() == 1:  # mm
            val_x /= _MM_PER_INCH
            val_y /= _MM_PER_INCH
        return (val_x, val_y)

    def _selected_hoop_size(self) -> tuple[float, float]:
        for size, radio in self._hoop_presets:
            if radio.isChecked():
                return size
        if self._hoop_custom_radio.isChecked():
            return self._custom_hoop_size_inches()
        return (0, 0)

    def _apply(self) -> None:
        self._settings.set_hoop_size(self._selected_hoop_size())
        if self._hoop_custom_radio.isChecked():
            get_global_preferences().set_custom_hoop_size(self._custom_hoop_size_inches())
        self._settings.set_hoop_visible(self._visibility_checkbox.isChecked())
        self._settings.set_partition_foreground_color_name(
            self._colors[ColorType.PARTITION_FOREGROUND].color.name(QColor.HexArgb)
        )
        self._settings.set_partition_background_color_name(
            self._colors[ColorType.PARTITION_BACKGROUND].color.name(QColor.HexArgb)
        )
        self._settings.set_canvas_background_color_name(
            self._colors[ColorType.CANVAS_BACKGROUND].color.name(QColor.HexArgb)
        )
        self._settings.set_hoop_color_name(
            self._colors[ColorType.HOOP_FOREGROUND].color.name(QColor.HexArgb)
        )
        selected_palette = self._thread_palette_combo.currentData()
        if isinstance(selected_palette, str) and has_thread_palette(selected_palette):
            self._settings.set_thread_palette(selected_palette)
        if self._is_global:
            self._settings.set_open_file_on_startup(self._open_file_startup_checkbox.isChecked())
            get_global_preferences().set_canvas_handle_color_name(
                self._colors[ColorType.CANVAS_HANDLES].color.name(QColor.HexArgb)
            )
            self._settings.set_delete_point_enabled(self._delete_point_checkbox.isChecked())
            self._settings.set_grid_size_mm(self._grid_size_spinbox.value())
            self._settings.set_snap_to_grid(self._snap_grid_checkbox.isChecked())
            self._settings.set_snap_to_hoop(self._snap_hoop_checkbox.isChecked())
            self._settings.set_snap_to_layers(self._snap_layers_checkbox.isChecked())
        else:
            doc_fabric = self._doc_fabric_combo.currentData()
            if isinstance(doc_fabric, str) and hasattr(self._settings, "set_fabric_preset"):
                self._settings.set_fabric_preset(doc_fabric)
            if hasattr(self._settings, "set_basting_box_settings"):
                self._settings.set_basting_box_settings(
                    enabled=self._basting_enabled_checkbox.isChecked(),
                    margin_mm=self._basting_margin_spinbox.value(),
                    stitch_length_mm=self._basting_length_spinbox.value(),
                    color=self._colors[ColorType.BASTING_BOX].color.name(),
                )
            if hasattr(self._settings, "set_remove_overlaps_settings"):
                self._settings.set_remove_overlaps_settings(
                    enabled=self._remove_overlaps_checkbox.isChecked(),
                    bleed_mm=self._overlap_bleed_spinbox.value(),
                )

    def _update_color_label(self, color_type: ColorType) -> None:
        entry = self._colors[color_type]
        if entry.button is None:
            return
        entry.button.setStyleSheet(
            f"background-color: {entry.color.name()}; color: {contrast_text_color(entry.color)};"
        )
        entry.button.setText(entry.color.name(QColor.HexArgb))

    def _update_remove_palette_button_state(self) -> None:
        palette_id = self._thread_palette_combo.currentData()
        can_remove = False
        if isinstance(palette_id, str) and has_thread_palette(palette_id):
            can_remove = not get_thread_palette(palette_id).is_builtin
        self._remove_palette_btn.setEnabled(can_remove)

    @Slot(int)
    def _on_thread_palette_selection_changed(self, _index: int) -> None:
        self._update_remove_palette_button_state()

    @Slot()
    def _on_import_palette_clicked(self) -> None:
        imported = prompt_import_gpl_palette(self, get_global_preferences())
        if imported is None:
            return
        populate_thread_palette_combo(self._thread_palette_combo, imported.palette_id)
        self._update_remove_palette_button_state()

    @Slot()
    def _on_remove_palette_clicked(self) -> None:
        palette_id = self._thread_palette_combo.currentData()
        if not isinstance(palette_id, str):
            return
        if get_global_preferences().remove_custom_palette(palette_id):
            populate_thread_palette_combo(self._thread_palette_combo, DEFAULT_THREAD_PALETTE_ID)
            self._update_remove_palette_button_state()

    @override
    def accept(self) -> None:
        self._apply()
        super().accept()

    @Slot(QPushButton)
    def _on_buttonbox_button_clicked(self, button: QPushButton) -> None:
        # Ignore "Cancel" and "Ok" which have their own slots
        if button == self._button_box.button(QDialogButtonBox.Apply):
            self._apply()

    @Slot()
    def _on_choose_color(self, color_type: ColorType) -> None:
        color = QColorDialog.getColor(
            initial=self._colors[color_type].color,
            parent=self,
            options=QColorDialog.ShowAlphaChannel,
        )
        if color.isValid():
            self._colors[color_type].color = color
            self._update_color_label(color_type)

    @Slot(int)
    def _on_custom_unit_changed(self, index: int) -> None:
        self._custom_size_x_spinbox.blockSignals(True)
        self._custom_size_y_spinbox.blockSignals(True)

        val_x = self._custom_size_x_spinbox.value()
        val_y = self._custom_size_y_spinbox.value()
        use_mm = index != 0
        if use_mm:
            val_x *= _MM_PER_INCH
            val_y *= _MM_PER_INCH
        else:
            val_x /= _MM_PER_INCH
            val_y /= _MM_PER_INCH

        _configure_custom_spinbox(self._custom_size_x_spinbox, val_x, use_mm=use_mm)
        _configure_custom_spinbox(self._custom_size_y_spinbox, val_y, use_mm=use_mm)

        self._custom_size_x_spinbox.blockSignals(False)
        self._custom_size_y_spinbox.blockSignals(False)


def main() -> None:
    """Runs the preference dialog standalone for manual inspection."""
    QApplication(sys.argv)
    dialog = PreferenceDialog()
    result = dialog.exec()
    if result == QDialog.Accepted:
        logger.info("Dialog was accepted")
    elif result == QDialog.Rejected:
        logger.info("Dialog was rejected")


if __name__ == "__main__":
    main()
