# Pixem
# Copyright 2025 - Ricardo Quesada

import copy
import logging
from dataclasses import asdict, fields
from pathlib import Path
from typing import Self

import toml
from PySide6.QtCore import QByteArray, QObject, Signal
from PySide6.QtGui import QImage, QImageWriter, QUndoStack

from embroidery import EmbroideryExporter, StitchPlan, StitchPlanner
from export_svg import ExportToSvg
from layer import EmbroideryParameters, Layer, LayerProperties
from partition import Partition
from preferences import get_global_preferences
from shape import Shape
from state_properties import StateProperties, StatePropertyFlags
from undo_commands import (
    AddLayerCommand,
    DeleteLayerCommand,
    DeletePartitionCommand,
    UpdateLayerEmbroideryParamsCommand,
    UpdateLayerImageCommand,
    UpdateLayerNameCommand,
    UpdateLayerOpacityCommand,
    UpdateLayerPartitionsCommand,
    UpdateLayerPixelAspectRatioModeCommand,
    UpdateLayerPixelSizeCommand,
    UpdateLayerPositionCommand,
    UpdateLayerRotationCommand,
    UpdateLayerVisibleCommand,
    UpdatePartitionRouteCommand,
    UpdateStateCanvasBackgroundColorCommand,
    UpdateStateEmbroideryExportSettingsCommand,
    UpdateStateHoopColorCommand,
    UpdateStateHoopSizeCommand,
    UpdateStateHoopVisibleCommand,
    UpdateStateLayersCommand,
    UpdateStatePartitionBackgroundColorCommand,
    UpdateStatePartitionForegroundColorCommand,
    UpdateStateZoomFactorCommand,
    UpdateTextLayerCommand,
)

logger = logging.getLogger(__name__)


class State(QObject):
    # Triggered when a layer is added.
    layer_added = Signal(Layer)
    # Triggered when a layer is removed.
    layer_removed = Signal(Layer)
    # Triggered when LayerProperties (e.g: pixel_size) changes.
    layer_property_changed = Signal(Layer)
    # Triggered when a Layer changes its pixels.
    layer_pixels_changed = Signal(Layer)
    # Triggered when StateProperties (e.g: hoop_size) changes.
    # FIXME: Should pass State as parameter? but failed using forward refs, including "State"
    state_property_changed = Signal(StatePropertyFlags, StateProperties)
    # Triggered when a partition'path gets updated.
    partition_route_updated = Signal(Layer, Partition)
    # Triggered when a layer's partitions are reordered.
    layer_partitions_changed = Signal(Layer)
    # Triggered when layers are reordered.
    layers_reordered = Signal()
    # Triggered when a layer's machine embroidery parameters change.
    layer_embroidery_params_changed = Signal(Layer)

    def __init__(self):
        super().__init__()
        self._project_filename = None
        prefs = get_global_preferences()
        self._properties = StateProperties(
            hoop_size=prefs.get_hoop_size(),
            zoom_factor=1.0,
            selected_layer_uuid=None,
            hoop_visible=prefs.get_hoop_visible(),
            hoop_color=prefs.get_hoop_color_name(),
            canvas_background_color=prefs.get_canvas_background_color_name(),
            partition_foreground_color=prefs.get_partition_foreground_color_name(),
            partition_background_color=prefs.get_partition_background_color_name(),
            export_filename=None,
            embroidery_export_filename=None,
            embroidery_origin_mode="design_center",
            embroidery_snap_to_pec=False,
        )
        self._layers: dict[str, Layer] = {}

        self._undo_stack = QUndoStack()

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        state = State()
        dict_layers = d["layers"]
        for key, value in dict_layers.items():
            layer = Layer.from_dict(value)
            state._layers[layer.uuid] = layer
            if key != layer.uuid:
                logger.error(f"Dictionary key {key} does not match layer UUID {layer.uuid}")
        if "properties" in d:
            # Handle backward and forward compatibility:
            # Old files might miss newer fields; future files might contain unknown keys.
            valid_prop_fields = {f.name for f in fields(StateProperties)}
            props_data = asdict(state._properties)
            props_data.update({k: v for k, v in d["properties"].items() if k in valid_prop_fields})

            state._properties = StateProperties(**props_data)
            # Convert to tuple, not list since it is being compared.
            state._properties.hoop_size = tuple(state._properties.hoop_size)
            if state._properties.embroidery_origin_mode not in ("design_center", "hoop_center"):
                state._properties.embroidery_origin_mode = "design_center"
            if not isinstance(state._properties.embroidery_snap_to_pec, bool):
                state._properties.embroidery_snap_to_pec = False
        return state

    def to_dict(self) -> dict:
        project = {
            "properties": asdict(self._properties),
            "layers": {},
        }

        for uuid, layer in self._layers.items():
            layer_dict = layer.to_dict()
            project["layers"][uuid] = layer_dict

        return project

    @classmethod
    def load_from_filename(cls, filename: str) -> Self | None:
        logger.info(f"Loading project from filename {filename}")
        try:
            with open(filename, "r", encoding="utf-8") as f:
                d = toml.load(f)
                if not isinstance(d, dict) or not d:
                    logger.error(f"Failed to load project from {filename}")
                    return None
                state = cls.from_dict(d)
                state._project_filename = filename
                return state
        except (
            FileNotFoundError,
            OSError,
            toml.TomlDecodeError,
            KeyError,
            TypeError,
            ValueError,
        ) as e:
            logger.error(f"Could not load file from {filename}, error: {e}")
            return None

    def save_to_filename(self, filename: str) -> None:
        logger.info(f"Saving project to filename {filename}")
        if filename is None:
            return
        self._project_filename = filename

        d = self.to_dict()

        try:
            with open(filename, "w", encoding="utf-8") as f:
                toml.dump(d, f)
                self._undo_stack.setClean()
        except FileNotFoundError as e:
            logger.error(f"Could not save file to {filename}, error: {e}")
        except Exception:
            logger.exception("An unexpected error occurred:")

    def export_to_svg(self, filename: str) -> None:
        if len(self._layers) == 0:
            logger.warning("No layers found. Cannot export file")
            return

        export = ExportToSvg(filename, self._properties.hoop_size)

        for i, layer in enumerate(self._layers.values()):
            export.add_layer(layer)
        export.write_to_svg()
        self._properties.export_filename = filename

    def export_to_embroidery(
        self,
        filename: str,
        stitch_plan: StitchPlan | None = None,
        origin_mode: str = "design_center",
        snap_to_pec: bool = False,
        remember_settings: bool = True,
    ) -> StitchPlan:
        """Digitize the project if needed and export to a machine embroidery file.

        Args:
            filename: Destination machine file path (extension selects format).
            stitch_plan: Optional precomputed ``StitchPlan`` to avoid re-planning.
            origin_mode: Coordinate origin (``"design_center"`` or ``"hoop_center"``).
            snap_to_pec: If True, quantize thread colors to the Brother PEC palette.
            remember_settings: If True, push changed export defaults onto the undo stack.

        Returns:
            The exported ``StitchPlan``.
        """
        plan = stitch_plan
        if plan is None:
            plan = StitchPlanner().plan_project(self.layers, self.hoop_size)
        design_name = Path(filename).stem or "Pixem Design"
        EmbroideryExporter().export(
            plan=plan,
            filepath=filename,
            design_name=design_name,
            origin_mode=origin_mode,
            snap_to_pec=snap_to_pec,
        )
        new_filename = str(filename)
        new_snap_to_pec = bool(snap_to_pec)
        if remember_settings and (
            self._properties.embroidery_export_filename != new_filename
            or self._properties.embroidery_origin_mode != origin_mode
            or bool(self._properties.embroidery_snap_to_pec) != new_snap_to_pec
        ):
            self._undo_stack.push(
                UpdateStateEmbroideryExportSettingsCommand(
                    self,
                    new_filename,
                    origin_mode,
                    new_snap_to_pec,
                    None,
                )
            )
        return plan

    def export_to_png(self, filename: str, image: QImage) -> None:
        # FIXME: Ideally the state should be able to create the QImage itself.
        # But easier if it gets passed since, Canvas creates one easily.
        writer = QImageWriter(filename)
        writer.setFormat(QByteArray("PNG"))
        success = writer.write(image)

        if success:
            logger.info(f"QImage saved successfully to {filename}")
        else:
            error_string = writer.errorString()
            logger.error(f"Failed to save QImage to {filename}. Error: {error_string}")

    def add_layer(self, layer: Layer) -> None:
        self._undo_stack.push(AddLayerCommand(self, layer, None))

    def delete_layer(self, layer: Layer) -> None:
        self._undo_stack.push(DeleteLayerCommand(self, layer, None))

    def duplicate_layer(self, layer: Layer) -> None:
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot duplicate layer. Layer {layer.name} does not belong to this state"
            )
            return

        new_layer = layer.clone()
        # Offset slightly so the user sees the new layer
        # 10mm offset seems reasonable? Or maybe 2mm?
        # Let's use 2mm to be safe
        new_pos = (layer.position.x() + 2.0, layer.position.y() + 2.0)
        new_layer.properties.position = new_pos

        # We need to ensure the UUID is unique, which is handled by the constructor.
        # But clone() might have copied 'properties' which doesn't contain UUID.
        # Wait, Layer constructor generates a new UUID.
        # And my clone() implementation creates a new Layer() which calls __init__, so new UUID.
        # Then it copies properties. Properties dataclass doesn't have UUID.
        # So UUID should be unique.

        # Add "copy" to the name
        if new_layer.name:
            new_layer.name = f"{new_layer.name} copy"

        self._undo_stack.push(AddLayerCommand(self, new_layer, None))

    def fit_layer_to_hoop(self, layer: Layer) -> None:
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot fit layer to hoop. Layer {layer.name} does not belong to this state"
            )
            return

        new_props = layer.calculate_fit_to_hoop_properties(self._properties.hoop_size)
        self.set_layer_properties(layer, new_props)

    def get_layer_for_uuid(self, layer_uuid: str) -> Layer | None:
        if layer_uuid in self._layers:
            return self._layers[layer_uuid]
        return None

    def set_layer_properties(self, layer: Layer, properties: LayerProperties):
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot set layer properties. Layer {layer.name} does not belong to this state"
            )
            return

        if properties == layer.properties:
            return

        # To make it easier for the user, we split the Undo Commands in multiple ones.
        # Easier to create "mergeables"
        changes_count = 0
        if properties.rotation != layer.properties.rotation:
            changes_count += 1
        if properties.position != layer.properties.position:
            changes_count += 1
        if properties.pixel_size != layer.properties.pixel_size:
            changes_count += 1
        if properties.visible != layer.properties.visible:
            changes_count += 1
        if properties.opacity != layer.properties.opacity:
            changes_count += 1
        if properties.name != layer.properties.name:
            changes_count += 1
        if properties.pixel_aspect_ratio_mode != layer.properties.pixel_aspect_ratio_mode:
            changes_count += 1

        if changes_count > 1:
            self._undo_stack.beginMacro("Update Layer Properties")

        if properties.rotation != layer.properties.rotation:
            self._undo_stack.push(
                UpdateLayerRotationCommand(self, layer, properties.rotation, None)
            )
        if properties.position != layer.properties.position:
            self._undo_stack.push(
                UpdateLayerPositionCommand(self, layer, properties.position, None)
            )
        if properties.pixel_size != layer.properties.pixel_size:
            self._undo_stack.push(
                UpdateLayerPixelSizeCommand(self, layer, properties.pixel_size, None)
            )
        if properties.visible != layer.properties.visible:
            self._undo_stack.push(UpdateLayerVisibleCommand(self, layer, properties.visible, None))
        if properties.opacity != layer.properties.opacity:
            self._undo_stack.push(UpdateLayerOpacityCommand(self, layer, properties.opacity, None))
        if properties.name != layer.properties.name:
            self._undo_stack.push(UpdateLayerNameCommand(self, layer, properties.name, None))
        if properties.pixel_aspect_ratio_mode != layer.properties.pixel_aspect_ratio_mode:
            self._undo_stack.push(
                UpdateLayerPixelAspectRatioModeCommand(
                    self, layer, properties.pixel_aspect_ratio_mode, None
                )
            )

        if changes_count > 1:
            self._undo_stack.endMacro()

    def set_layer_embroidery_params(self, layer: Layer, params: EmbroideryParameters) -> None:
        """Push an undoable command to update ``layer.embroidery_params``.

        Args:
            layer: Target layer owned by this state.
            params: New ``EmbroideryParameters`` values.
        """
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot set embroidery params. Layer {layer.name} does not belong to this state"
            )
            return

        if params == layer.embroidery_params:
            return

        self._undo_stack.push(UpdateLayerEmbroideryParamsCommand(self, layer, params, None))

    def update_partition_route(self, layer: Layer, partition: Partition, route: list[Shape]):
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot update partition route. Layer {layer.name} does not belong to this state"
            )
            return

        if partition not in layer.partitions.values():
            logger.error(f"Partition {partition.name} does not belong to layer {layer.name}")
            return

        self._undo_stack.push(UpdatePartitionRouteCommand(self, layer, partition, route, None))

    def update_layer_partitions(self, layer: Layer, partitions: dict[str, Partition]):
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot update layer partitions. Layer {layer.name} does not belong to this state"
            )
            return

        self._undo_stack.push(UpdateLayerPartitionsCommand(self, layer, partitions, None))

    def delete_partition(self, layer: Layer, partition: Partition):
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot delete partition. Layer {layer.name} does not belong to this state"
            )
            return

        partition_uuid = None
        for uuid, part in layer.partitions.items():
            if part == partition:
                partition_uuid = uuid
                break

        if partition_uuid is None:
            logger.error(f"Partition {partition.name} does not belong to layer {layer.name}")
            return

        new_partitions = copy.copy(layer.partitions)
        del new_partitions[partition_uuid]
        self._undo_stack.push(DeletePartitionCommand(self, layer, partition, new_partitions, None))

    def update_text_layer(self, layer: Layer, text: str, font_name: str, color_name: str):
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot update text layer. Layer {layer.name} does not belong to this state"
            )
            return
        self._undo_stack.push(
            UpdateTextLayerCommand(self, layer, text, font_name, color_name, None)
        )

    def update_layer_image_and_partitions(
        self, layer: Layer, new_image: QImage, new_partitions: dict[str, Partition]
    ):
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot update layer image/partitions. Layer {layer.name} does not belong to this state"
            )
            return
        self._undo_stack.push(UpdateLayerImageCommand(self, layer, new_image, new_partitions, None))

    @property
    def undo_stack(self) -> QUndoStack:
        return self._undo_stack

    @property
    def selected_layer(self) -> Layer | None:
        if self._properties.selected_layer_uuid is None:
            return None
        if self._properties.selected_layer_uuid in self._layers:
            return self._layers[self._properties.selected_layer_uuid]
        logger.warning(f"selected_layer. Layer '{self._properties.selected_layer_uuid}' not found")
        # Should it return a valid one? No, Let it fail, and fix the root cause
        # return self._layers[0]
        return None

    @property
    def selected_layer_uuid(self) -> str:
        return self._properties.selected_layer_uuid

    @selected_layer_uuid.setter
    def selected_layer_uuid(self, uuid: str | None):
        if uuid is None:
            if self._properties.selected_layer_uuid is not None:
                self._properties.selected_layer_uuid = uuid
                self.state_property_changed.emit(
                    StatePropertyFlags.SELECTED_LAYER_UUID, self.properties
                )
            return
        if uuid not in self._layers:
            logger.error(
                f"Failed to change selected_layer_uuid. Layer UUID '{uuid}' not found in state layers: {self._layers}"
            )
            return
        if self._properties.selected_layer_uuid != uuid:
            self._properties.selected_layer_uuid = uuid
            self.state_property_changed.emit(
                StatePropertyFlags.SELECTED_LAYER_UUID, self.properties
            )

    def _set_layers(self, layers: list[Layer]) -> None:
        self._layers = {}
        for layer in layers:
            self._layers[layer.uuid] = layer
        self.layers_reordered.emit()

    def reorder_layers(self, layers: list[Layer]) -> None:
        # Must be a re-order of the existing list
        self._undo_stack.push(UpdateStateLayersCommand(self, layers, None))

    @property
    def layers(self) -> list[Layer]:
        return list(self._layers.values())

    # Removed setter to enforce usage of reorder_layers or add/delete

    @property
    def properties(self) -> StateProperties:
        return self._properties

    @properties.setter
    def properties(self, properties: StateProperties):
        self._properties = properties

    @property
    def zoom_factor(self) -> float:
        return self._properties.zoom_factor

    @zoom_factor.setter
    def zoom_factor(self, zoom_factor: float):
        if self._properties.zoom_factor != zoom_factor:
            self._undo_stack.push(UpdateStateZoomFactorCommand(self, zoom_factor, None))

    @property
    def project_filename(self) -> str:
        return self._project_filename

    @property
    def hoop_size(self) -> tuple[float, float]:
        return self._properties.hoop_size

    @hoop_size.setter
    def hoop_size(self, hoop_size: tuple[float, float]) -> None:
        if self._properties.hoop_size != hoop_size:
            self._undo_stack.push(UpdateStateHoopSizeCommand(self, hoop_size, None))

    @property
    def hoop_visible(self) -> bool:
        return self._properties.hoop_visible

    @hoop_visible.setter
    def hoop_visible(self, visible: bool) -> None:
        if self._properties.hoop_visible != visible:
            self._undo_stack.push(UpdateStateHoopVisibleCommand(self, visible, None))

    @property
    def hoop_color(self) -> str:
        return self._properties.hoop_color

    @hoop_color.setter
    def hoop_color(self, color: str) -> None:
        if self._properties.hoop_color != color:
            self._undo_stack.push(UpdateStateHoopColorCommand(self, color, None))

    @property
    def canvas_background_color(self) -> str:
        return self._properties.canvas_background_color

    @canvas_background_color.setter
    def canvas_background_color(self, color: str) -> None:
        if self._properties.canvas_background_color != color:
            self._undo_stack.push(UpdateStateCanvasBackgroundColorCommand(self, color, None))

    @property
    def partition_foreground_color(self) -> str:
        return self._properties.partition_foreground_color

    @partition_foreground_color.setter
    def partition_foreground_color(self, color: str) -> None:
        if self._properties.partition_foreground_color != color:
            self._undo_stack.push(UpdateStatePartitionForegroundColorCommand(self, color, None))

    @property
    def partition_background_color(self) -> str:
        return self._properties.partition_background_color

    @partition_background_color.setter
    def partition_background_color(self, color: str) -> None:
        if self._properties.partition_background_color != color:
            self._undo_stack.push(UpdateStatePartitionBackgroundColorCommand(self, color, None))

    #
    # Private methods, mostly to be called by Undo Commands
    #
    def _set_layer_properties(self, layer: Layer, properties: LayerProperties):
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot set layer properties. Layer {layer.name} does not belong to this state"
            )
            return
        layer.properties = properties
        self.layer_property_changed.emit(layer)

    def _set_layer_embroidery_params(self, layer: Layer, params: EmbroideryParameters) -> None:
        """Apply deep-copied embroidery parameters and emit ``layer_embroidery_params_changed``."""
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot set embroidery params. Layer {layer.name} does not belong to this state"
            )
            return
        target_layer = self._layers[layer.uuid]
        # Deep-copy params so undo snapshots cannot be mutated by later edits.
        target_layer.embroidery_params = copy.deepcopy(params)
        self.layer_embroidery_params_changed.emit(target_layer)

    def _update_partition_route(self, layer: Layer, partition: Partition, route: list[Shape]):
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot update partition route. Layer {layer.name} does not belong to this state"
            )
            return
        if partition not in layer.partitions.values():
            logger.error(f"Partition {partition.name} does not belong to layer {layer.name}")
            return
        partition.route = route
        self.partition_route_updated.emit(layer, partition)

    def _update_layer_partitions(self, layer: Layer, partitions: dict[str, Partition]):
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot update layer partitions. Layer {layer.name} does not belong to this state"
            )
            return
        layer.partitions = partitions
        self.layer_partitions_changed.emit(layer)

    def _add_layer(self, layer: Layer) -> None:
        self._layers[layer.uuid] = layer
        self.selected_layer_uuid = layer.uuid
        self.layer_added.emit(layer)

    def _delete_layer(self, layer: Layer) -> None:
        try:
            del self._layers[layer.uuid]

            # if there are no elements left, idx = -1
            if len(self._layers) > 0:
                self.selected_layer_uuid = list(self._layers.keys())[-1]
            else:
                self.selected_layer_uuid = None

            self.layer_removed.emit(layer)
        except ValueError:
            logger.warning(f"Failed to remove layer, not  found {layer.name}")

    def _set_hoop_size(self, hoop_size: tuple[float, float]) -> None:
        self._properties.hoop_size = hoop_size
        self.state_property_changed.emit(StatePropertyFlags.HOOP_SIZE, self.properties)

    def _set_hoop_visible(self, visible: bool) -> None:
        self._properties.hoop_visible = visible
        self.state_property_changed.emit(StatePropertyFlags.HOOP_VISIBLE, self.properties)

    def _set_hoop_color(self, color: str) -> None:
        self._properties.hoop_color = color
        self.state_property_changed.emit(StatePropertyFlags.HOOP_COLOR, self.properties)

    def _set_canvas_background_color(self, color: str) -> None:
        self._properties.canvas_background_color = color
        self.state_property_changed.emit(
            StatePropertyFlags.CANVAS_BACKGROUND_COLOR, self.properties
        )

    def _set_partition_foreground_color(self, color: str) -> None:
        self._properties.partition_foreground_color = color
        self.state_property_changed.emit(
            StatePropertyFlags.PARTITION_FOREGROUND_COLOR, self.properties
        )

    def _set_partition_background_color(self, color: str) -> None:
        self._properties.partition_background_color = color
        self.state_property_changed.emit(
            StatePropertyFlags.PARTITION_BACKGROUND_COLOR, self.properties
        )

    def _set_zoom_factor(self, zoom_factor: float) -> None:
        self._properties.zoom_factor = zoom_factor
        self.state_property_changed.emit(StatePropertyFlags.ZOOM_FACTOR, self.properties)

    def _set_embroidery_export_settings(
        self,
        filename: str | None,
        origin_mode: str,
        snap_to_pec: bool,
    ) -> None:
        self._properties.embroidery_export_filename = filename
        self._properties.embroidery_origin_mode = origin_mode
        self._properties.embroidery_snap_to_pec = bool(snap_to_pec)

    #
    # Compatibility methods for PreferenceDialog
    #
    def get_hoop_size(self) -> tuple[float, float]:
        return self.hoop_size

    def set_hoop_size(self, size: tuple[float, float]) -> None:
        self.hoop_size = size

    def get_hoop_visible(self) -> bool:
        return self.hoop_visible

    def set_hoop_visible(self, visible: bool) -> None:
        self.hoop_visible = visible

    def get_hoop_color_name(self) -> str:
        return self.hoop_color

    def set_hoop_color_name(self, color: str) -> None:
        self.hoop_color = color

    def get_canvas_background_color_name(self) -> str:
        return self.canvas_background_color

    def set_canvas_background_color_name(self, color: str) -> None:
        self.canvas_background_color = color

    def get_partition_foreground_color_name(self) -> str:
        return self.partition_foreground_color

    def set_partition_foreground_color_name(self, color: str) -> None:
        self.partition_foreground_color = color

    def get_partition_background_color_name(self) -> str:
        return self.partition_background_color

    def set_partition_background_color_name(self, color: str) -> None:
        self.partition_background_color = color

    def _update_text_layer(self, new_layer: Layer):
        if new_layer.uuid not in self._layers:
            logger.error(
                f"Cannot update text layer. Layer {new_layer.name} does not belong to this state"
            )
            return
        self._layers[new_layer.uuid] = new_layer
        self.layer_pixels_changed.emit(new_layer)

    def _update_layer_image_and_partitions(
        self, layer: Layer, image: QImage, partitions: dict[str, Partition]
    ):
        if layer.uuid not in self._layers:
            logger.error(
                f"Cannot update layer image/partitions. Layer {layer.name} does not belong to this state"
            )
            return
        layer.image = image
        layer.partitions = partitions
        self.layer_pixels_changed.emit(layer)
