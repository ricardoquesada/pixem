# Pixem
# Copyright 2026 - Ricardo Quesada

"""``Generate Test Swatches...`` dialog and pure ``State`` sheet builder."""

from __future__ import annotations

import copy

from PySide6.QtCore import Slot
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from embroidery import (
    FillParams,
    SwatchParameter,
    SwatchSpec,
    build_swatch_cells,
)
from layer import INCHES_TO_MM, EmbroideryParameters, ImageLayer, Layer, TextLayer
from state import State

__all__ = ["TestSwatchesDialog", "build_test_swatches_state"]

_PETSCII_FONT_PATH = ":/fonts/petscii-charset.bin"
_LABEL_PIXEL_MM = 0.6
_LABEL_HEIGHT_MM = 8.0 * _LABEL_PIXEL_MM
_DEFAULT_SWATCH_PIXELS = 6
_DEFAULT_SWATCH_PIXEL_MM = 2.5
_DEFAULT_SWATCH_COLOR = "#d93829"


def _embroidery_params_to_fill_params(params: EmbroideryParameters) -> FillParams:
    """Converts mutable ``EmbroideryParameters`` to frozen ``FillParams``."""
    return FillParams(
        pull_compensation_mm=params.pull_compensation_mm,
        max_stitch_length_mm=params.max_stitch_length_mm,
        fill_method=params.fill_method,
        odd_pixel_angle_degrees=params.odd_pixel_angle_degrees,
        even_pixel_angle_degrees=params.even_pixel_angle_degrees,
        min_jump_stitch_length_mm=params.min_jump_stitch_length_mm,
        fill_underlay=params.fill_underlay,
        row_spacing_mm=params.row_spacing_mm,
        cross_stitch_passes=params.cross_stitch_passes,
    )


def _fill_params_to_embroidery_params(params: FillParams) -> EmbroideryParameters:
    """Converts frozen ``FillParams`` back to mutable ``EmbroideryParameters``."""
    return EmbroideryParameters(
        pull_compensation_mm=params.pull_compensation_mm,
        max_stitch_length_mm=params.max_stitch_length_mm,
        fill_method=params.fill_method,
        odd_pixel_angle_degrees=params.odd_pixel_angle_degrees,
        even_pixel_angle_degrees=params.even_pixel_angle_degrees,
        min_jump_stitch_length_mm=params.min_jump_stitch_length_mm,
        fill_underlay=params.fill_underlay,
        row_spacing_mm=params.row_spacing_mm,
        cross_stitch_passes=params.cross_stitch_passes,
    )


def _create_default_swatch_prototype() -> ImageLayer:
    """Builds a fallback 6×6 solid crimson test square when no layer is selected."""
    img = QImage(_DEFAULT_SWATCH_PIXELS, _DEFAULT_SWATCH_PIXELS, QImage.Format.Format_ARGB32)
    img.fill(QColor(_DEFAULT_SWATCH_COLOR))
    layer = ImageLayer(img)
    layer.properties.pixel_size = (_DEFAULT_SWATCH_PIXEL_MM, _DEFAULT_SWATCH_PIXEL_MM)
    layer.create_partitions(QColor(0, 0, 0, 0))
    return layer


def build_test_swatches_state(
    source_layer: Layer | None,
    *,
    hoop_size_inches: tuple[float, float],
    spec: SwatchSpec,
    base_state: State | None = None,
) -> State:
    """Creates a new ``State`` populated with stepped test swatches and PETSCII labels.

    Args:
        source_layer: Optional layer whose image, pixel scale, and base
            ``EmbroideryParameters`` are cloned for each swatch. When None, a
            default 15 × 15 mm (6 × 6 px) crimson test square is used.
        hoop_size_inches: Target hoop ``(width_in, height_in)`` for centering.
        spec: ``SwatchSpec`` controlling parameter sweep, columns, gap, and labels.
        base_state: Optional active document ``State`` whose thread palette,
            fabric preset, and canvas background color are copied.

    Returns:
        Ready-to-open ``State`` with clean undo stack containing all swatch and
        optional PETSCII label layers.
    """
    prototype = source_layer if source_layer is not None else _create_default_swatch_prototype()
    px_w = max(0.2, prototype.pixel_size.width())
    px_h = max(0.2, prototype.pixel_size.height())
    swatch_size_mm = (
        max(1.0, prototype.image.width() * px_w),
        max(1.0, prototype.image.height() * px_h),
    )
    hoop_mm = (hoop_size_inches[0] * INCHES_TO_MM, hoop_size_inches[1] * INCHES_TO_MM)
    base_fill = _embroidery_params_to_fill_params(prototype.embroidery_params)
    cells, _sheet_size = build_swatch_cells(
        base_fill,
        swatch_size_mm,
        hoop_mm,
        spec,
        label_height_mm=_LABEL_HEIGHT_MM,
    )

    swatch_state = State()
    swatch_state.hoop_size = hoop_size_inches
    if base_state is not None:
        swatch_state.thread_palette = base_state.thread_palette
        swatch_state.fabric_preset = base_state.fabric_preset
        swatch_state.canvas_background_color = base_state.canvas_background_color

    for cell in cells:
        cloned = ImageLayer(prototype.image.copy())
        cloned.properties = copy.deepcopy(prototype.properties)
        cloned.properties.position = cell.position_mm
        cloned.properties.rotation = 0
        cloned.properties.visible = True
        cloned.properties.locked = False
        cloned.properties.name = f"Swatch {cell.index + 1} ({cell.label})"
        cloned.embroidery_params = _fill_params_to_embroidery_params(cell.params)
        if prototype.partitions:
            cloned.partitions = {
                pid: copy.deepcopy(part) for pid, part in prototype.partitions.items()
            }
        else:
            cloned.create_partitions(QColor(0, 0, 0, 0))
        swatch_state.add_layer(cloned)

        if spec.include_labels:
            label_layer = TextLayer(cell.label, _PETSCII_FONT_PATH, "#111111")
            label_layer.properties.pixel_size = (_LABEL_PIXEL_MM, _LABEL_PIXEL_MM)
            label_layer.properties.position = cell.label_position_mm
            label_layer.properties.name = f"Label {cell.label}"
            label_layer.embroidery_params.fill_underlay = False
            label_layer.create_partitions(QColor(0, 0, 0, 0))
            swatch_state.add_layer(label_layer)

    swatch_state.undo_stack.clear()
    swatch_state.undo_stack.setClean()
    return swatch_state


class TestSwatchesDialog(QDialog):
    """Modal dialog for configuring a stepped stitch-parameter test swatch sheet."""

    def __init__(
        self,
        source_layer: Layer | None,
        hoop_size_inches: tuple[float, float],
        parent: QWidget | None = None,
    ):
        """Initializes the Test Swatches configuration dialog."""
        super().__init__(parent)
        self.setWindowTitle(self.tr("Generate Test Swatches"))
        self.setMinimumWidth(420)

        self._hoop_mm = (
            hoop_size_inches[0] * INCHES_TO_MM,
            hoop_size_inches[1] * INCHES_TO_MM,
        )
        if source_layer is not None:
            self._swatch_size_mm = (
                max(1.0, source_layer.image.width() * source_layer.pixel_size.width()),
                max(1.0, source_layer.image.height() * source_layer.pixel_size.height()),
            )
            self._base_fill = _embroidery_params_to_fill_params(source_layer.embroidery_params)
            source_desc = self.tr("Source motif: {} ({:.1f} × {:.1f} mm)").format(
                source_layer.name, self._swatch_size_mm[0], self._swatch_size_mm[1]
            )
        else:
            self._swatch_size_mm = (
                _DEFAULT_SWATCH_PIXELS * _DEFAULT_SWATCH_PIXEL_MM,
                _DEFAULT_SWATCH_PIXELS * _DEFAULT_SWATCH_PIXEL_MM,
            )
            self._base_fill = FillParams()
            source_desc = self.tr("Source motif: Built-in 6×6 test square (15.0 × 15.0 mm)")

        self._source_label = QLabel(source_desc)
        self._source_label.setStyleSheet("font-weight: bold;")

        self._param_combo = QComboBox()
        self._param_combo.addItem(self.tr("Row Spacing (mm)"), SwatchParameter.ROW_SPACING)
        self._param_combo.addItem(
            self.tr("Pull Compensation (mm)"), SwatchParameter.PULL_COMPENSATION
        )
        self._param_combo.addItem(self.tr("Fill Method (All 5)"), SwatchParameter.FILL_METHOD)
        self._param_combo.currentIndexChanged.connect(self._on_parameter_changed)

        self._start_spin = QDoubleSpinBox()
        self._start_spin.setDecimals(2)
        self._start_spin.setSingleStep(0.05)
        self._start_spin.valueChanged.connect(self._update_summary)

        self._end_spin = QDoubleSpinBox()
        self._end_spin.setDecimals(2)
        self._end_spin.setSingleStep(0.05)
        self._end_spin.valueChanged.connect(self._update_summary)

        self._steps_spin = QSpinBox()
        self._steps_spin.setRange(2, 8)
        self._steps_spin.setValue(4)
        self._steps_spin.valueChanged.connect(self._update_summary)

        self._cols_spin = QSpinBox()
        self._cols_spin.setRange(1, 5)
        self._cols_spin.setValue(3)
        self._cols_spin.valueChanged.connect(self._update_summary)

        self._gap_spin = QDoubleSpinBox()
        self._gap_spin.setRange(1.0, 20.0)
        self._gap_spin.setDecimals(1)
        self._gap_spin.setSingleStep(1.0)
        self._gap_spin.setValue(6.0)
        self._gap_spin.valueChanged.connect(self._update_summary)

        self._labels_checkbox = QCheckBox(self.tr("Add stitched PETSCII labels under each swatch"))
        self._labels_checkbox.setChecked(True)
        self._labels_checkbox.toggled.connect(self._update_summary)

        self._summary_label = QLabel()
        self._summary_label.setWordWrap(True)

        form = QFormLayout()
        form.addRow(self.tr("Parameter to Sweep:"), self._param_combo)
        form.addRow(self.tr("Start Value:"), self._start_spin)
        form.addRow(self.tr("End Value:"), self._end_spin)
        form.addRow(self.tr("Steps:"), self._steps_spin)
        form.addRow(self.tr("Columns:"), self._cols_spin)
        form.addRow(self.tr("Gap (mm):"), self._gap_spin)
        form.addRow("", self._labels_checkbox)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText(self.tr("Generate Swatch Tab"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self._source_label)
        layout.addLayout(form)
        layout.addWidget(self._summary_label)
        layout.addWidget(buttons)

        self._on_parameter_changed()

    def _current_parameter(self) -> SwatchParameter:
        raw = self._param_combo.currentData()
        if isinstance(raw, SwatchParameter):
            return raw
        if isinstance(raw, str):
            try:
                return SwatchParameter(raw)
            except ValueError:
                pass
        return SwatchParameter.ROW_SPACING

    def swatch_spec(self) -> SwatchSpec:
        """Returns the immutable ``SwatchSpec`` configured by the dialog controls."""
        return SwatchSpec(
            parameter=self._current_parameter(),
            start_value=self._start_spin.value(),
            end_value=self._end_spin.value(),
            steps=self._steps_spin.value(),
            columns=self._cols_spin.value(),
            gap_mm=self._gap_spin.value(),
            include_labels=self._labels_checkbox.isChecked(),
        )

    @Slot()
    def _on_parameter_changed(self) -> None:
        param = self._current_parameter()
        is_fill = param == SwatchParameter.FILL_METHOD
        self._start_spin.setEnabled(not is_fill)
        self._end_spin.setEnabled(not is_fill)
        self._steps_spin.setEnabled(not is_fill)

        if param == SwatchParameter.ROW_SPACING:
            self._start_spin.setRange(0.15, 2.0)
            self._end_spin.setRange(0.15, 2.0)
            self._start_spin.setValue(0.25)
            self._end_spin.setValue(0.55)
        elif param == SwatchParameter.PULL_COMPENSATION:
            self._start_spin.setRange(0.0, 5.0)
            self._end_spin.setRange(0.0, 5.0)
            self._start_spin.setValue(0.0)
            self._end_spin.setValue(0.60)
        self._update_summary()

    @Slot()
    def _update_summary(self) -> None:
        spec = self.swatch_spec()
        cells, (total_w, total_h) = build_swatch_cells(
            self._base_fill,
            self._swatch_size_mm,
            self._hoop_mm,
            spec,
            label_height_mm=_LABEL_HEIGHT_MM,
        )
        labels_preview = ", ".join(cell.label for cell in cells)
        exceeds = total_w > self._hoop_mm[0] + 0.05 or total_h > self._hoop_mm[1] + 0.05
        msg = self.tr("Layout: {} swatches ({:.1f} × {:.1f} mm)\nValues: {}").format(
            len(cells), total_w, total_h, labels_preview
        )
        if exceeds:
            msg += self.tr("\nWarning: Sheet exceeds active hoop ({:.0f} × {:.0f} mm).").format(
                self._hoop_mm[0], self._hoop_mm[1]
            )
            self._summary_label.setStyleSheet("color: #b45309; font-weight: bold;")
        else:
            self._summary_label.setStyleSheet("color: palette(placeholder-text);")
        self._summary_label.setText(msg)
