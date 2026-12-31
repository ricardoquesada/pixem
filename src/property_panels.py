# Pixem
# Copyright 2025 Ricardo Quesada
"""Layer property and embroidery parameter dock panels for ``MainWindow``."""

from __future__ import annotations

import copy
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, QObject, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDockWidget,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QWidget,
)

from embroidery import (
    CUSTOM_FABRIC_PRESET_ID,
    DEFAULT_FILL_PARAMS,
    DEFAULT_MIN_JUMP_MM,
    FABRIC_PRESETS,
    match_fabric_preset,
)
from layer import (
    EMBROIDERY_FLOAT_BOUNDS,
    EMBROIDERY_INT_BOUNDS,
    PIXEL_ASPECT_RATIOS,
    EmbroideryParameters,
    Layer,
    LayerProperties,
)

if TYPE_CHECKING:
    from main_window import MainWindow


@contextmanager
def block_signals(objs: QObject | Iterable[QObject]) -> Iterator[None]:
    """Context manager that temporarily blocks Qt signals on one or more QObjects.

    Args:
        objs: Single ``QObject`` or iterable of ``QObject`` instances to mute.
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


def _wrap_in_dock_scroll_area(content: QWidget) -> QScrollArea:
    """Wraps a form panel in a frameless scroll area so docks never inflate window height."""
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setMinimumSize(180, 96)
    scroll.setWidget(content)
    return scroll


class LayerPropertyPanel:
    """Manages the Layer Properties dock widget and single-field delta updates."""

    def __init__(self, window: MainWindow):
        """Builds the Layer Properties dock and attaches it to ``window``."""
        self._window = window

        self.editor = QWidget()
        self.editor.setObjectName("property_widget")
        self.editor.setEnabled(False)
        self.layout = QFormLayout(self.editor)

        self.name_edit = QLineEdit()
        self.name_edit.editingFinished.connect(self._on_name_edited)
        self.layout.addRow(QCoreApplication.translate("MainWindow", "Name:"), self.name_edit)

        self.position_x_spinbox = QDoubleSpinBox()
        self.position_x_spinbox.setRange(-5000.0, 5000.0)
        self.position_x_spinbox.setKeyboardTracking(False)
        self.position_x_spinbox.valueChanged.connect(self._on_position_edited)
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Position X (mm):"), self.position_x_spinbox
        )

        self.position_y_spinbox = QDoubleSpinBox()
        self.position_y_spinbox.setRange(-5000.0, 5000.0)
        self.position_y_spinbox.setKeyboardTracking(False)
        self.position_y_spinbox.valueChanged.connect(self._on_position_edited)
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Position Y (mm):"), self.position_y_spinbox
        )

        self.pixel_aspect_ratio_combo = QComboBox()
        self.pixel_aspect_ratio_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.pixel_aspect_ratio_combo.setMinimumContentsLength(10)
        self.pixel_aspect_ratio_combo.addItems(["Square", "VGA / NTSC", "PAL-N", "Freeform"])
        self.pixel_aspect_ratio_combo.currentIndexChanged.connect(
            self.on_pixel_aspect_ratio_changed
        )
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Pixel Aspect Ratio:"),
            self.pixel_aspect_ratio_combo,
        )

        self.pixel_width_spinbox = QDoubleSpinBox()
        self.pixel_width_spinbox.setDecimals(2)
        self.pixel_width_spinbox.setSingleStep(0.1)
        self.pixel_width_spinbox.setRange(0.1, 100.0)
        self.pixel_width_spinbox.setKeyboardTracking(False)
        self.pixel_width_spinbox.valueChanged.connect(self.on_pixel_width_changed)
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Pixel Width (mm):"), self.pixel_width_spinbox
        )

        self.pixel_height_spinbox = QDoubleSpinBox()
        self.pixel_height_spinbox.setDecimals(2)
        self.pixel_height_spinbox.setSingleStep(0.1)
        self.pixel_height_spinbox.setRange(0.1, 100.0)
        self.pixel_height_spinbox.setKeyboardTracking(False)
        self.pixel_height_spinbox.valueChanged.connect(self._on_pixel_size_edited)
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Pixel Height (mm):"),
            self.pixel_height_spinbox,
        )

        self.layer_width_spinbox = QDoubleSpinBox()
        self.layer_width_spinbox.setDecimals(1)
        self.layer_width_spinbox.setSingleStep(1.0)
        self.layer_width_spinbox.setRange(1.0, 9999.9)
        self.layer_width_spinbox.setKeyboardTracking(False)
        self.layer_width_spinbox.valueChanged.connect(self.on_layer_width_changed)

        self.layer_height_spinbox = QDoubleSpinBox()
        self.layer_height_spinbox.setDecimals(1)
        self.layer_height_spinbox.setSingleStep(1.0)
        self.layer_height_spinbox.setRange(1.0, 9999.9)
        self.layer_height_spinbox.setKeyboardTracking(False)
        self.layer_height_spinbox.valueChanged.connect(self.on_layer_height_changed)

        size_hbox = QHBoxLayout()
        size_hbox.addWidget(self.layer_width_spinbox)
        size_hbox.addWidget(QLabel("×"))
        size_hbox.addWidget(self.layer_height_spinbox)
        self.layout.addRow(QCoreApplication.translate("MainWindow", "Size (mm):"), size_hbox)

        self.rotation_slider = QSlider(Qt.Orientation.Horizontal)
        self.rotation_slider.setRange(0, 360)
        self.rotation_slider.setValue(0)
        self.rotation_slider.valueChanged.connect(self._on_rotation_edited)

        self.rotation_spinbox = QSpinBox()
        self.rotation_spinbox.setRange(0, 360)
        self.rotation_spinbox.setValue(0)
        self.rotation_spinbox.setKeyboardTracking(False)
        self.rotation_spinbox.valueChanged.connect(self.rotation_slider.setValue)

        rot_hbox = QHBoxLayout()
        rot_hbox.addWidget(self.rotation_spinbox)
        rot_hbox.addWidget(self.rotation_slider)
        self.layout.addRow(QCoreApplication.translate("MainWindow", "Rotation:"), rot_hbox)

        self.visible_checkbox = QCheckBox()
        self.visible_checkbox.stateChanged.connect(self._on_visible_edited)
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Visible:"), self.visible_checkbox
        )

        self.locked_checkbox = QCheckBox()
        self.locked_checkbox.stateChanged.connect(self._on_locked_edited)
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Locked:"), self.locked_checkbox
        )

        self.opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.opacity_slider.setRange(0, 100)
        self.opacity_slider.setValue(100)
        self.opacity_slider.valueChanged.connect(self._on_opacity_edited)

        self.opacity_spinbox = QSpinBox()
        self.opacity_spinbox.setRange(0, 100)
        self.opacity_spinbox.setValue(100)
        self.opacity_spinbox.setSuffix("%")
        self.opacity_spinbox.setKeyboardTracking(False)
        self.opacity_spinbox.valueChanged.connect(self.opacity_slider.setValue)

        opacity_hbox = QHBoxLayout()
        opacity_hbox.addWidget(self.opacity_spinbox)
        opacity_hbox.addWidget(self.opacity_slider)
        self.layout.addRow(QCoreApplication.translate("MainWindow", "Opacity:"), opacity_hbox)

        self.dock = QDockWidget(
            QCoreApplication.translate("MainWindow", "Layer Properties"), window
        )
        self.dock.setObjectName("property_dock")
        self.dock.setWidget(_wrap_in_dock_scroll_area(self.editor))
        window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)

    def populate(self, properties: LayerProperties) -> None:
        """Populates the property editor controls from ``properties`` without emitting signals."""
        with block_signals(self.name_edit):
            self.name_edit.setText(properties.name)
        with block_signals(self.position_x_spinbox):
            self.position_x_spinbox.setValue(properties.position[0])
        with block_signals(self.position_y_spinbox):
            self.position_y_spinbox.setValue(properties.position[1])
        with block_signals(self.rotation_slider):
            self.rotation_slider.setValue(round(properties.rotation))
        with block_signals(self.rotation_spinbox):
            self.rotation_spinbox.setValue(round(properties.rotation))
        with block_signals(self.pixel_width_spinbox):
            self.pixel_width_spinbox.setValue(properties.pixel_size[0])
        with block_signals(self.pixel_height_spinbox):
            self.pixel_height_spinbox.setValue(properties.pixel_size[1])
        with block_signals(self.visible_checkbox):
            self.visible_checkbox.setChecked(properties.visible)
        with block_signals(self.locked_checkbox):
            self.locked_checkbox.setChecked(properties.locked)
        opacity_pct = round(properties.opacity * 100)
        with block_signals((self.opacity_slider, self.opacity_spinbox)):
            self.opacity_slider.setValue(opacity_pct)
            self.opacity_spinbox.setValue(opacity_pct)
        with block_signals(self.pixel_aspect_ratio_combo):
            self.pixel_aspect_ratio_combo.setCurrentText(properties.pixel_aspect_ratio_mode)

        editable = not properties.locked
        for widget in (
            self.name_edit,
            self.position_x_spinbox,
            self.position_y_spinbox,
            self.pixel_aspect_ratio_combo,
            self.pixel_width_spinbox,
            self.layer_width_spinbox,
            self.layer_height_spinbox,
            self.rotation_slider,
            self.rotation_spinbox,
            self.opacity_slider,
            self.opacity_spinbox,
        ):
            widget.setEnabled(editable)
        self.pixel_height_spinbox.setEnabled(
            editable and properties.pixel_aspect_ratio_mode == "Freeform"
        )

        state = self._window.state
        selected_layer = state.selected_layer if state is not None else None
        self.sync_physical_size_spinboxes(selected_layer, pixel_size=properties.pixel_size)

    def sync_physical_size_spinboxes(
        self, layer: Layer | None, *, pixel_size: tuple[float, float] | None = None
    ) -> None:
        """Syncs physical layer width/height spinboxes from ``layer`` dimensions."""
        if layer is None:
            return
        img_w = layer.image.width()
        img_h = layer.image.height()
        if img_w <= 0 or img_h <= 0:
            return
        px_w = pixel_size[0] if pixel_size is not None else layer.pixel_size.width()
        px_h = pixel_size[1] if pixel_size is not None else layer.pixel_size.height()
        with block_signals((self.layer_width_spinbox, self.layer_height_spinbox)):
            self.layer_width_spinbox.setValue(img_w * px_w)
            self.layer_height_spinbox.setValue(img_h * px_h)

    def _apply_layer_property_delta(self, **updates: object) -> None:
        state = self._window.state
        selected = state.selected_layer if state is not None else None
        enabled = selected is not None
        self.editor.setEnabled(enabled)
        if state is None or selected is None:
            return
        new_props = copy.deepcopy(selected.properties)
        for field_name, value in updates.items():
            setattr(new_props, field_name, value)
        state.set_layer_properties(selected, new_props)
        self._window.update()

    def _on_name_edited(self) -> None:
        self._apply_layer_property_delta(name=self.name_edit.text())

    def _on_position_edited(self) -> None:
        self._apply_layer_property_delta(
            position=(self.position_x_spinbox.value(), self.position_y_spinbox.value())
        )

    def _on_pixel_size_edited(self) -> None:
        self._apply_layer_property_delta(
            pixel_size=(self.pixel_width_spinbox.value(), self.pixel_height_spinbox.value())
        )

    def _on_rotation_edited(self) -> None:
        self._apply_layer_property_delta(rotation=self.rotation_slider.value())

    def _on_visible_edited(self) -> None:
        self._apply_layer_property_delta(visible=self.visible_checkbox.isChecked())

    def _on_locked_edited(self) -> None:
        self._apply_layer_property_delta(locked=self.locked_checkbox.isChecked())

    def _on_opacity_edited(self) -> None:
        self._apply_layer_property_delta(opacity=self.opacity_slider.value() / 100.0)

    def _sync_pixel_height_for_aspect_ratio(self, width: float, mode: str) -> None:
        if mode == "Freeform":
            return
        height = width * PIXEL_ASPECT_RATIOS.get(mode, 1.0)
        with block_signals(self.pixel_height_spinbox):
            self.pixel_height_spinbox.setValue(height)

    def apply_physical_dimension_change(self, *, edited_width: bool) -> None:
        """Applies a user edit to physical layer width or height in mm."""
        state = self._window.state
        if state is None:
            return
        layer = state.selected_layer
        if layer is None:
            return
        img_w = layer.image.width()
        img_h = layer.image.height()
        if img_w <= 0 or img_h <= 0:
            return

        min_px = self.pixel_width_spinbox.minimum()
        max_px = self.pixel_width_spinbox.maximum()
        mode = self.pixel_aspect_ratio_combo.currentText()

        if mode != "Freeform":
            ratio = PIXEL_ASPECT_RATIOS.get(mode, 1.0)
            if edited_width:
                px_w = max(min_px, min(max_px, self.layer_width_spinbox.value() / img_w))
                px_h = max(min_px, min(max_px, px_w * ratio))
            else:
                px_h = max(min_px, min(max_px, self.layer_height_spinbox.value() / img_h))
                px_w = max(min_px, min(max_px, px_h / ratio))
            with block_signals(
                (
                    self.pixel_width_spinbox,
                    self.pixel_height_spinbox,
                    self.layer_width_spinbox,
                    self.layer_height_spinbox,
                )
            ):
                self.pixel_width_spinbox.setValue(px_w)
                self.pixel_height_spinbox.setValue(px_h)
                self.layer_width_spinbox.setValue(img_w * px_w)
                self.layer_height_spinbox.setValue(img_h * px_h)
        elif edited_width:
            px_w = max(min_px, min(max_px, self.layer_width_spinbox.value() / img_w))
            with block_signals(self.pixel_width_spinbox):
                self.pixel_width_spinbox.setValue(px_w)
            px_h = self.pixel_height_spinbox.value()
        else:
            px_h = max(min_px, min(max_px, self.layer_height_spinbox.value() / img_h))
            with block_signals(self.pixel_height_spinbox):
                self.pixel_height_spinbox.setValue(px_h)
            px_w = self.pixel_width_spinbox.value()

        self._apply_layer_property_delta(pixel_size=(px_w, px_h))

    def on_layer_width_changed(self) -> None:
        """Handles edits to the physical layer width spinbox."""
        self.apply_physical_dimension_change(edited_width=True)

    def on_layer_height_changed(self) -> None:
        """Handles edits to the physical layer height spinbox."""
        self.apply_physical_dimension_change(edited_width=False)

    def on_pixel_width_changed(self) -> None:
        """Updates pixel height if aspect-locked and applies pixel size delta."""
        mode = self.pixel_aspect_ratio_combo.currentText()
        width = self.pixel_width_spinbox.value()
        self._sync_pixel_height_for_aspect_ratio(width, mode)
        self._apply_layer_property_delta(pixel_size=(width, self.pixel_height_spinbox.value()))

    def on_pixel_aspect_ratio_changed(self) -> None:
        """Applies a pixel aspect ratio mode change and synced pixel size delta."""
        mode = self.pixel_aspect_ratio_combo.currentText()
        self.pixel_height_spinbox.setEnabled(mode == "Freeform")
        width = self.pixel_width_spinbox.value()
        self._sync_pixel_height_for_aspect_ratio(width, mode)
        self._apply_layer_property_delta(
            pixel_aspect_ratio_mode=mode,
            pixel_size=(width, self.pixel_height_spinbox.value()),
        )

    def on_update_layer_property(self) -> None:
        """Compatibility helper committing full form state onto the selected layer."""
        self._apply_layer_property_delta(
            position=(self.position_x_spinbox.value(), self.position_y_spinbox.value()),
            rotation=self.rotation_slider.value(),
            pixel_size=(self.pixel_width_spinbox.value(), self.pixel_height_spinbox.value()),
            visible=self.visible_checkbox.isChecked(),
            opacity=self.opacity_slider.value() / 100.0,
            name=self.name_edit.text(),
            pixel_aspect_ratio_mode=self.pixel_aspect_ratio_combo.currentText(),
        )


class EmbroideryParamsPanel:
    """Manages the Layer Embroidery Properties dock widget."""

    def __init__(self, window: MainWindow):
        """Builds the Embroidery Properties dock and attaches it to ``window``."""
        self._window = window

        self.editor = QWidget()
        self.editor.setObjectName("embroidery_params_editor")
        self.editor.setEnabled(False)
        self.layout = QFormLayout(self.editor)

        self.fabric_preset_combo = QComboBox()
        self.fabric_preset_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.fabric_preset_combo.setMinimumContentsLength(12)
        self.fabric_preset_combo.addItem(
            QCoreApplication.translate("MainWindow", "Custom"), CUSTOM_FABRIC_PRESET_ID
        )
        for preset in FABRIC_PRESETS:
            self.fabric_preset_combo.addItem(preset.display_name, preset.preset_id)
            idx = self.fabric_preset_combo.count() - 1
            self.fabric_preset_combo.setItemData(
                idx, preset.description, Qt.ItemDataRole.ToolTipRole
            )
        self.fabric_preset_combo.currentIndexChanged.connect(self._on_fabric_preset_selected)

        self.apply_fabric_all_button = QPushButton(QCoreApplication.translate("MainWindow", "All"))
        self.apply_fabric_all_button.setToolTip(
            QCoreApplication.translate(
                "MainWindow",
                "Apply the selected Fabric Preset to all unlocked layers and set as document default",
            )
        )
        self.apply_fabric_all_button.setMaximumWidth(44)
        self.apply_fabric_all_button.clicked.connect(self._on_apply_fabric_to_all_layers)

        fabric_row = QHBoxLayout()
        fabric_row.setContentsMargins(0, 0, 0, 0)
        fabric_row.setSpacing(4)
        fabric_row.addWidget(self.fabric_preset_combo, 1)
        fabric_row.addWidget(self.apply_fabric_all_button)
        self.layout.addRow(QCoreApplication.translate("MainWindow", "Fabric Preset:"), fabric_row)

        self.pull_compensation_spinbox = QDoubleSpinBox()
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Pull Compensation (mm):"),
            self.pull_compensation_spinbox,
        )

        self.max_stitch_length_spinbox = QDoubleSpinBox()
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Max Stitch Length (mm):"),
            self.max_stitch_length_spinbox,
        )

        self.min_jump_stitch_length_spinbox = QDoubleSpinBox()
        self.min_jump_stitch_length_spinbox.setSingleStep(0.5)
        self.min_jump_stitch_length_spinbox.setSpecialValueText(
            QCoreApplication.translate("MainWindow", "Auto ({:.1f} mm)").format(DEFAULT_MIN_JUMP_MM)
        )
        self.min_jump_stitch_length_spinbox.setToolTip(
            QCoreApplication.translate(
                "MainWindow",
                "Maximum gap (mm) sewn as a trimless jump. Gaps longer than this "
                "add lock stitches and a thread trim. Set to 0.0 to use the default ({:.1f} mm).",
            ).format(DEFAULT_MIN_JUMP_MM)
        )
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Min Jump Stitch Length (mm):"),
            self.min_jump_stitch_length_spinbox,
        )

        self.fill_method_combo = QComboBox()
        self.fill_method_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.fill_method_combo.setMinimumContentsLength(10)
        fill_items = {
            "auto_fill": QCoreApplication.translate("MainWindow", "Auto Fill"),
            "circular_fill": QCoreApplication.translate("MainWindow", "Circular Fill"),
            "contour_fill": QCoreApplication.translate("MainWindow", "Contour Fill"),
            "legacy_fill": QCoreApplication.translate("MainWindow", "Legacy Fill"),
            "cross_stitch": QCoreApplication.translate("MainWindow", "Cross Stitch (X)"),
        }
        for key, label in fill_items.items():
            self.fill_method_combo.addItem(label, key)
        default_fill_idx = self.fill_method_combo.findData(DEFAULT_FILL_PARAMS.fill_method)
        if default_fill_idx != -1:
            self.fill_method_combo.setCurrentIndex(default_fill_idx)
        self.fill_method_combo.currentIndexChanged.connect(self.on_update_embroidery_property)
        self.fill_method_combo.currentIndexChanged.connect(self.update_ui_state)
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Fill Method:"), self.fill_method_combo
        )

        self.row_spacing_spinbox = QDoubleSpinBox()
        self.row_spacing_spinbox.setSingleStep(0.05)
        self.row_spacing_spinbox.setDecimals(2)
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Row Spacing (mm):"), self.row_spacing_spinbox
        )

        self.cross_stitch_passes_spinbox = QSpinBox()
        self.cross_stitch_passes_spinbox.setSingleStep(1)
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Cross-Stitch Passes:"),
            self.cross_stitch_passes_spinbox,
        )

        self.odd_angle_spinbox = QSpinBox()
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Odd-Pixel Angle (degrees):"),
            self.odd_angle_spinbox,
        )

        self.even_angle_spinbox = QSpinBox()
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Even-Pixel Angle (degrees):"),
            self.even_angle_spinbox,
        )

        self._configure_spinboxes()

        self.fill_underlay_checkbox = QCheckBox()
        self.fill_underlay_checkbox.setChecked(DEFAULT_FILL_PARAMS.fill_underlay)
        self.fill_underlay_checkbox.stateChanged.connect(self.on_update_embroidery_property)
        self.layout.addRow(
            QCoreApplication.translate("MainWindow", "Fill Underlay:"), self.fill_underlay_checkbox
        )

        self.dock = QDockWidget(
            QCoreApplication.translate("MainWindow", "Layer Embroidery Properties"), window
        )
        self.dock.setObjectName("layer_embroidery_dock")
        self.dock.setWidget(_wrap_in_dock_scroll_area(self.editor))
        window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)

    def _configure_spinboxes(self) -> None:
        for key, spinbox in (
            ("pull_compensation_mm", self.pull_compensation_spinbox),
            ("max_stitch_length_mm", self.max_stitch_length_spinbox),
            ("min_jump_stitch_length_mm", self.min_jump_stitch_length_spinbox),
            ("row_spacing_mm", self.row_spacing_spinbox),
        ):
            lo, hi = EMBROIDERY_FLOAT_BOUNDS[key]
            spinbox.setRange(lo, hi)
            spinbox.setValue(getattr(DEFAULT_FILL_PARAMS, key))
            spinbox.setKeyboardTracking(False)
            spinbox.valueChanged.connect(self.on_update_embroidery_property)

        for key, spinbox in (
            ("cross_stitch_passes", self.cross_stitch_passes_spinbox),
            ("odd_pixel_angle_degrees", self.odd_angle_spinbox),
            ("even_pixel_angle_degrees", self.even_angle_spinbox),
        ):
            lo, hi = EMBROIDERY_INT_BOUNDS[key]
            spinbox.setRange(lo, hi)
            spinbox.setValue(getattr(DEFAULT_FILL_PARAMS, key))
            spinbox.setKeyboardTracking(False)
            spinbox.valueChanged.connect(self.on_update_embroidery_property)

    def populate(self, embroidery_params: EmbroideryParameters) -> None:
        """Populates the embroidery parameter widgets without emitting signals."""
        with block_signals(self.pull_compensation_spinbox):
            self.pull_compensation_spinbox.setValue(embroidery_params.pull_compensation_mm)
        with block_signals(self.max_stitch_length_spinbox):
            self.max_stitch_length_spinbox.setValue(embroidery_params.max_stitch_length_mm)
        with block_signals(self.min_jump_stitch_length_spinbox):
            self.min_jump_stitch_length_spinbox.setValue(
                embroidery_params.min_jump_stitch_length_mm
            )
        with block_signals(self.odd_angle_spinbox):
            self.odd_angle_spinbox.setValue(embroidery_params.odd_pixel_angle_degrees)
        with block_signals(self.even_angle_spinbox):
            self.even_angle_spinbox.setValue(embroidery_params.even_pixel_angle_degrees)
        with block_signals(self.fill_method_combo):
            index = self.fill_method_combo.findData(embroidery_params.fill_method)
            if index == -1:
                index = self.fill_method_combo.findData(DEFAULT_FILL_PARAMS.fill_method)
            if index == -1 and self.fill_method_combo.count() > 0:
                index = 0
            if index != -1:
                self.fill_method_combo.setCurrentIndex(index)
        with block_signals(self.row_spacing_spinbox):
            self.row_spacing_spinbox.setValue(embroidery_params.row_spacing_mm)
        with block_signals(self.cross_stitch_passes_spinbox):
            self.cross_stitch_passes_spinbox.setValue(embroidery_params.cross_stitch_passes)
        with block_signals(self.fill_underlay_checkbox):
            self.fill_underlay_checkbox.setChecked(embroidery_params.fill_underlay)
        self._sync_fabric_preset_combo(embroidery_params)

        self.update_ui_state()

    def _sync_fabric_preset_combo(self, embroidery_params: EmbroideryParameters) -> None:
        matched_id = match_fabric_preset(embroidery_params)
        with block_signals(self.fabric_preset_combo):
            idx = self.fabric_preset_combo.findData(matched_id)
            self.fabric_preset_combo.setCurrentIndex(max(idx, 0))
        self.apply_fabric_all_button.setEnabled(matched_id != CUSTOM_FABRIC_PRESET_ID)

    def _on_fabric_preset_selected(self) -> None:
        state = self._window.state
        if state is None:
            return
        selected_layer = state.selected_layer
        preset_id = self.fabric_preset_combo.currentData()
        if not isinstance(preset_id, str):
            return
        self.apply_fabric_all_button.setEnabled(preset_id != CUSTOM_FABRIC_PRESET_ID)
        if selected_layer is None or selected_layer.locked or preset_id == CUSTOM_FABRIC_PRESET_ID:
            return
        state.apply_fabric_preset_to_layer(selected_layer, preset_id)

    def _on_apply_fabric_to_all_layers(self) -> None:
        state = self._window.state
        if state is None:
            return
        preset_id = self.fabric_preset_combo.currentData()
        if not isinstance(preset_id, str) or preset_id == CUSTOM_FABRIC_PRESET_ID:
            return
        count = state.apply_fabric_preset_to_all_layers(preset_id)
        self._window.statusBar().showMessage(
            QCoreApplication.translate(
                "MainWindow", "Applied fabric preset to {} layer(s)."
            ).format(count),
            3000,
        )

    def update_ui_state(self) -> None:
        """Updates enabled/disabled controls to match the active fill method."""
        state = self._window.state
        selected = state.selected_layer if state is not None else None
        is_locked = selected is not None and selected.locked
        fill_method = self.fill_method_combo.currentData()
        enable_angles = not is_locked and fill_method in ("legacy_fill", "auto_fill")
        self.fabric_preset_combo.setEnabled(not is_locked and fill_method != "cross_stitch")
        preset_data = self.fabric_preset_combo.currentData()
        self.apply_fabric_all_button.setEnabled(
            not is_locked
            and fill_method != "cross_stitch"
            and preset_data != CUSTOM_FABRIC_PRESET_ID
        )
        self.fill_method_combo.setEnabled(not is_locked)
        self.max_stitch_length_spinbox.setEnabled(not is_locked)
        self.min_jump_stitch_length_spinbox.setEnabled(not is_locked)
        self.odd_angle_spinbox.setEnabled(enable_angles)
        self.even_angle_spinbox.setEnabled(enable_angles)
        self.fill_underlay_checkbox.setEnabled(enable_angles)
        self.row_spacing_spinbox.setEnabled(
            not is_locked
            and fill_method in ("auto_fill", "legacy_fill", "contour_fill", "circular_fill")
        )
        self.pull_compensation_spinbox.setEnabled(not is_locked and fill_method != "cross_stitch")
        self.cross_stitch_passes_spinbox.setEnabled(not is_locked and fill_method == "cross_stitch")

    def on_update_embroidery_property(self) -> None:
        """Commits updated embroidery parameters onto the selected layer."""
        state = self._window.state
        if state is None:
            self.editor.setEnabled(False)
            return

        selected_layer = state.selected_layer
        enabled = selected_layer is not None
        self.editor.setEnabled(enabled)
        if selected_layer is None:
            return

        embroidery_params = EmbroideryParameters(
            pull_compensation_mm=self.pull_compensation_spinbox.value(),
            max_stitch_length_mm=self.max_stitch_length_spinbox.value(),
            min_jump_stitch_length_mm=self.min_jump_stitch_length_spinbox.value(),
            odd_pixel_angle_degrees=self.odd_angle_spinbox.value(),
            even_pixel_angle_degrees=self.even_angle_spinbox.value(),
            fill_method=self.fill_method_combo.currentData(),
            fill_underlay=self.fill_underlay_checkbox.isChecked(),
            row_spacing_mm=self.row_spacing_spinbox.value(),
            cross_stitch_passes=self.cross_stitch_passes_spinbox.value(),
        )
        state.set_layer_embroidery_params(selected_layer, embroidery_params)
