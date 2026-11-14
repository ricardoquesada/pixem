# Pixem
# Copyright 2025 - Ricardo Quesada

import copy
import logging
from dataclasses import fields
from enum import IntEnum, auto

from PySide6.QtGui import QColor, QImage, QUndoCommand

from layer import EmbroideryParameters, Layer, LayerProperties, TextLayer
from partition import Partition
from shape import Shape

logger = logging.getLogger(__name__)


class CommandID(IntEnum):
    # Add commands that can be compressed/merged.
    ROTATION_COMMAND_ID = auto()
    OPACITY_COMMAND_ID = auto()
    EMBROIDERY_PARAMS_COMMAND_ID = auto()


class UpdateTextLayerCommand(QUndoCommand):
    def __init__(
        self,
        state,
        layer: Layer,
        text: str,
        font_name: str,
        color_name: str,
        parent: QUndoCommand | None,
    ):
        super().__init__(parent)
        self._state = state
        self._old_layer = layer

        # Deep-copy properties and embroidery params so undo snapshots remain isolated.
        self._new_layer = TextLayer(text, font_name, color_name)
        self._new_layer._uuid = self._old_layer.uuid
        self._new_layer.properties = copy.deepcopy(self._old_layer.properties)
        self._new_layer.embroidery_params = copy.deepcopy(self._old_layer.embroidery_params)
        # Rebuild partitions with the canvas background color so updated glyphs digitize immediately.
        bg_color_str = getattr(state, "canvas_background_color", None)
        bg_color = QColor(bg_color_str) if isinstance(bg_color_str, str) else None
        self._new_layer.create_partitions(bg_color)
        self.setText(f"Update TextLayer {self._new_layer.name}: {self._new_layer.text}")

    def undo(self):
        self._state._update_text_layer(self._old_layer)

    def redo(self):
        self._state._update_text_layer(self._new_layer)


class UpdateLayerPropertiesCommand(QUndoCommand):
    def __init__(
        self, state, layer: Layer, properties: LayerProperties, parent: QUndoCommand | None
    ):
        super().__init__(parent)
        self._state = state
        self._layer = layer
        self._new_properties = properties
        self._old_properties = layer.properties

    def undo(self) -> None:
        self._state._set_layer_properties(self._layer, self._old_properties)

    def redo(self) -> None:
        self._state._set_layer_properties(self._layer, self._new_properties)


class UpdateLayerRotationCommand(UpdateLayerPropertiesCommand):
    def __init__(self, state, layer: Layer, rotation: int, parent: QUndoCommand | None):
        properties = copy.deepcopy(layer.properties)
        properties.rotation = rotation
        super().__init__(state, layer, properties, parent)
        self.setText(f"Rotation {rotation}")

    def id(self) -> int:
        return CommandID.ROTATION_COMMAND_ID

    def mergeWith(self, other: QUndoCommand) -> bool:
        if not isinstance(other, UpdateLayerRotationCommand):
            return False
        if self._layer != other._layer:
            return False
        self._new_properties = other._new_properties
        self.setText(f"Rotation {self._new_properties.rotation}")
        self.setObsolete(False)
        return True


class UpdateLayerPositionCommand(UpdateLayerPropertiesCommand):
    def __init__(
        self, state, layer: Layer, position: tuple[float, float], parent: QUndoCommand | None
    ):
        properties = copy.deepcopy(layer.properties)
        properties.position = position
        super().__init__(state, layer, properties, parent)
        if self._old_properties.position[0] == self._new_properties.position[0]:
            self.setText(f"Position Y: {self._new_properties.position[1]}")
        elif self._old_properties.position[1] == self._new_properties.position[1]:
            self.setText(f"Position X: {self._new_properties.position[0]}")
        else:
            self.setText(f"Position XY: {self._new_properties.position}")


class UpdateLayerPixelSizeCommand(UpdateLayerPropertiesCommand):
    def __init__(
        self, state, layer: Layer, pixel_size: tuple[float, float], parent: QUndoCommand | None
    ):
        properties = copy.deepcopy(layer.properties)
        properties.pixel_size = pixel_size
        super().__init__(state, layer, properties, parent)
        self.setText(f"Pixel Size: {pixel_size}")


class UpdateLayerOpacityCommand(UpdateLayerPropertiesCommand):
    def __init__(self, state, layer: Layer, opacity: float, parent: QUndoCommand | None):
        properties = copy.deepcopy(layer.properties)
        properties.opacity = opacity
        super().__init__(state, layer, properties, parent)
        self.setText(f"Opacity: {opacity}")


class UpdateLayerVisibleCommand(UpdateLayerPropertiesCommand):
    def __init__(self, state, layer: Layer, visible: bool, parent: QUndoCommand | None):
        properties = copy.deepcopy(layer.properties)
        properties.visible = visible
        super().__init__(state, layer, properties, parent)
        self.setText(f"Visible: {visible}")


class UpdateLayerNameCommand(UpdateLayerPropertiesCommand):
    def __init__(self, state, layer: Layer, name: str, parent: QUndoCommand | None):
        properties = copy.deepcopy(layer.properties)
        properties.name = name
        super().__init__(state, layer, properties, parent)
        self.setText(f"Name: {name}")


class UpdateLayerPixelAspectRatioModeCommand(UpdateLayerPropertiesCommand):
    def __init__(
        self, state, layer: Layer, pixel_aspect_ratio_mode: str, parent: QUndoCommand | None
    ):
        properties = copy.deepcopy(layer.properties)
        properties.pixel_aspect_ratio_mode = pixel_aspect_ratio_mode
        super().__init__(state, layer, properties, parent)
        self.setText(f"Pixel Aspect Ratio Mode: {pixel_aspect_ratio_mode}")


class UpdateStateHoopSizeCommand(QUndoCommand):
    def __init__(self, state, hoop_size: tuple[float, float], parent: QUndoCommand | None):
        super().__init__(f"Hoop Size: {hoop_size}", parent)
        self._new_hoop_size = hoop_size
        self._old_hoop_size = state.properties.hoop_size
        self._state = state

    def undo(self) -> None:
        self._state._set_hoop_size(self._old_hoop_size)

    def redo(self) -> None:
        self._state._set_hoop_size(self._new_hoop_size)


class UpdateStateZoomFactorCommand(QUndoCommand):
    def __init__(self, state, zoom_factor: float, parent: QUndoCommand | None):
        super().__init__(f"Zoom Factor: {zoom_factor}", parent)
        self._new_zoom_factor = zoom_factor
        self._old_zoom_factor = state.properties.zoom_factor
        self._state = state

    def undo(self) -> None:
        self._state._set_zoom_factor(self._old_zoom_factor)

    def redo(self) -> None:
        self._state._set_zoom_factor(self._new_zoom_factor)


class AddLayerCommand(QUndoCommand):
    def __init__(self, state, layer: Layer, parent: QUndoCommand | None):
        super().__init__(f"New Layer: {layer.properties.name}", parent)
        self._state = state
        self._new_layer = layer

    def undo(self) -> None:
        self._state._delete_layer(self._new_layer)

    def redo(self) -> None:
        self._state._add_layer(self._new_layer)


class DeleteLayerCommand(QUndoCommand):
    def __init__(self, state, layer: Layer, parent: QUndoCommand | None):
        super().__init__(f"Delete Layer: {layer.properties.name}", parent)
        self._state = state
        self._old_layer = layer

    def undo(self) -> None:
        self._state._add_layer(self._old_layer)

    def redo(self) -> None:
        self._state._delete_layer(self._old_layer)


class UpdatePartitionRouteCommand(QUndoCommand):
    def __init__(
        self,
        state,
        layer: Layer,
        partition: Partition,
        route: list[Shape],
        parent: QUndoCommand | None,
    ):
        super().__init__(f"Update Partition Route: {partition.name}", parent)
        self._state = state
        self._layer = layer
        self._partition = partition
        self._new_route = route
        self._old_route = partition.route

    def undo(self) -> None:
        self._state._update_partition_route(self._layer, self._partition, self._old_route)

    def redo(self) -> None:
        self._state._update_partition_route(self._layer, self._partition, self._new_route)


class UpdateLayerPartitionsCommand(QUndoCommand):
    def __init__(
        self,
        state,
        layer: Layer,
        partitions: dict[str, Partition],
        parent: QUndoCommand | None,
    ):
        super().__init__(f"Reorder Partitions: {layer.name}", parent)
        self._state = state
        self._layer = layer
        self._new_partitions = copy.copy(partitions)
        self._old_partitions = copy.copy(layer.partitions)

    def undo(self) -> None:
        self._state._update_layer_partitions(self._layer, self._old_partitions)

    def redo(self) -> None:
        self._state._update_layer_partitions(self._layer, self._new_partitions)


class UpdateLayerImageCommand(QUndoCommand):
    def __init__(
        self,
        state,
        layer: Layer,
        new_image: QImage,
        new_partitions: dict[str, Partition],
        parent: QUndoCommand | None,
    ):
        super().__init__(f"Edit Layer Pixels: {layer.name}", parent)
        self._state = state
        self._layer = layer
        self._new_image = new_image.copy()
        self._old_image = layer.image.copy()
        self._new_partitions = copy.copy(new_partitions)
        self._old_partitions = copy.copy(layer.partitions)

    def undo(self) -> None:
        self._state._update_layer_image_and_partitions(
            self._layer, self._old_image, self._old_partitions
        )

    def redo(self) -> None:
        self._state._update_layer_image_and_partitions(
            self._layer, self._new_image, self._new_partitions
        )


class DeletePartitionCommand(QUndoCommand):
    def __init__(
        self,
        state,
        layer: Layer,
        partition: Partition,
        new_partitions: dict[str, Partition],
        parent: QUndoCommand | None,
    ):
        super().__init__(f"Delete Partition: {partition.name}", parent)
        self._state = state
        self._layer = layer
        self._partition = partition
        self._new_partitions = new_partitions
        self._old_partitions = layer.partitions

    def undo(self) -> None:
        self._state._update_layer_partitions(self._layer, self._old_partitions)

    def redo(self) -> None:
        self._state._update_layer_partitions(self._layer, self._new_partitions)


class UpdateStateLayersCommand(QUndoCommand):
    def __init__(self, state, layers: list[Layer], parent: QUndoCommand | None):
        super().__init__("Reorder Layers", parent)
        self._state = state
        self._new_layers = layers
        self._old_layers = state.layers

    def undo(self) -> None:
        self._state._set_layers(self._old_layers)

    def redo(self) -> None:
        self._state._set_layers(self._new_layers)


class UpdateStateHoopVisibleCommand(QUndoCommand):
    def __init__(self, state, visible: bool, parent: QUndoCommand | None):
        super().__init__(f"Hoop Visible: {visible}", parent)
        self._new_visible = visible
        self._old_visible = state.properties.hoop_visible
        self._state = state

    def undo(self) -> None:
        self._state._set_hoop_visible(self._old_visible)

    def redo(self) -> None:
        self._state._set_hoop_visible(self._new_visible)


class UpdateStateHoopColorCommand(QUndoCommand):
    def __init__(self, state, color: str, parent: QUndoCommand | None):
        super().__init__(f"Hoop Color: {color}", parent)
        self._new_color = color
        self._old_color = state.properties.hoop_color
        self._state = state

    def undo(self) -> None:
        self._state._set_hoop_color(self._old_color)

    def redo(self) -> None:
        self._state._set_hoop_color(self._new_color)


class UpdateStateCanvasBackgroundColorCommand(QUndoCommand):
    def __init__(self, state, color: str, parent: QUndoCommand | None):
        super().__init__(f"Canvas Background: {color}", parent)
        self._new_color = color
        self._old_color = state.properties.canvas_background_color
        self._state = state

    def undo(self) -> None:
        self._state._set_canvas_background_color(self._old_color)

    def redo(self) -> None:
        self._state._set_canvas_background_color(self._new_color)


class UpdateStatePartitionForegroundColorCommand(QUndoCommand):
    def __init__(self, state, color: str, parent: QUndoCommand | None):
        super().__init__(f"Partition Foreground: {color}", parent)
        self._new_color = color
        self._old_color = state.properties.partition_foreground_color
        self._state = state

    def undo(self) -> None:
        self._state._set_partition_foreground_color(self._old_color)

    def redo(self) -> None:
        self._state._set_partition_foreground_color(self._new_color)


class UpdateStatePartitionBackgroundColorCommand(QUndoCommand):
    def __init__(self, state, color: str, parent: QUndoCommand | None):
        super().__init__(f"Partition Background: {color}", parent)
        self._new_color = color
        self._old_color = state.properties.partition_background_color
        self._state = state

    def undo(self) -> None:
        self._state._set_partition_background_color(self._old_color)

    def redo(self) -> None:
        self._state._set_partition_background_color(self._new_color)


class UpdateLayerEmbroideryParamsCommand(QUndoCommand):
    """Undoable command for updating per-layer machine embroidery parameters."""

    def __init__(
        self,
        state,
        layer: Layer,
        params: EmbroideryParameters,
        parent: QUndoCommand | None,
    ):
        """Record old and new ``EmbroideryParameters`` snapshots for undo/redo.

        Args:
            state: Owning project ``State``.
            layer: Target layer whose parameters changed.
            params: New ``EmbroideryParameters`` snapshot.
            parent: Optional parent ``QUndoCommand``.
        """
        super().__init__(parent)
        self._state = state
        self._layer = layer
        self._old_params = copy.deepcopy(layer.embroidery_params)
        self._new_params = copy.deepcopy(params)
        self._changed_fields = frozenset(
            f.name
            for f in fields(EmbroideryParameters)
            if getattr(self._old_params, f.name) != getattr(self._new_params, f.name)
        )
        if not self._changed_fields:
            self.setObsolete(True)
        self._update_text()

    def _update_text(self) -> None:
        if len(self._changed_fields) == 1:
            field_name = next(iter(self._changed_fields))
            self.setText(f"Embroidery {field_name}: {getattr(self._new_params, field_name)}")
            return
        self.setText("Embroidery Parameters")

    def id(self) -> int:
        return CommandID.EMBROIDERY_PARAMS_COMMAND_ID

    def mergeWith(self, other: QUndoCommand) -> bool:
        """Merge consecutive single-field slider or spinbox edits on the same field.

        Multi-field updates (such as batch MCP calls) never merge so each batch
        stays a discrete undo step.
        """
        if not isinstance(other, UpdateLayerEmbroideryParamsCommand):
            return False
        if self._layer.uuid != other._layer.uuid:
            return False
        if len(self._changed_fields) != 1 or self._changed_fields != other._changed_fields:
            return False
        self._new_params = copy.deepcopy(other._new_params)
        self._update_text()
        self.setObsolete(self._new_params == self._old_params)
        return True

    def undo(self) -> None:
        self._state._set_layer_embroidery_params(self._layer, copy.deepcopy(self._old_params))

    def redo(self) -> None:
        self._state._set_layer_embroidery_params(self._layer, copy.deepcopy(self._new_params))


class UpdateStateEmbroideryExportSettingsCommand(QUndoCommand):
    """Undoable command recording persisted machine-embroidery export defaults."""

    def __init__(
        self,
        state,
        filename: str | None,
        origin_mode: str,
        snap_to_pec: bool,
        parent: QUndoCommand | None = None,
    ) -> None:
        super().__init__("Embroidery Export Settings", parent)
        self._state = state
        self._old_filename = state.properties.embroidery_export_filename
        self._old_origin_mode = state.properties.embroidery_origin_mode
        self._old_snap_to_pec = bool(state.properties.embroidery_snap_to_pec)
        self._new_filename = filename
        self._new_origin_mode = origin_mode
        self._new_snap_to_pec = bool(snap_to_pec)

    def undo(self) -> None:
        self._state._set_embroidery_export_settings(
            self._old_filename,
            self._old_origin_mode,
            self._old_snap_to_pec,
        )

    def redo(self) -> None:
        self._state._set_embroidery_export_settings(
            self._new_filename,
            self._new_origin_mode,
            self._new_snap_to_pec,
        )
