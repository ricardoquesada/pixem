# Pixem
# Copyright 2025 - Ricardo Quesada

"""``QUndoCommand`` implementations for all undoable project state mutations."""

from __future__ import annotations

import copy
import logging
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import fields
from enum import IntEnum, auto
from typing import TYPE_CHECKING, Any, override

from PySide6.QtGui import QColor, QImage, QUndoCommand

from layer import EmbroideryParameters, Layer, LayerProperties, TextLayer
from partition import Partition
from shape import Rect, Shape

if TYPE_CHECKING:
    from state import State

logger = logging.getLogger(__name__)

_AUTO_PARTITION_NAME_RE = re.compile(r"^#[0-9a-fA-F]{6}_(\d+)$")


def compute_recolored_partition_name(
    current_name: str,
    new_color_hex: str,
    existing_names: Collection[str],
) -> str:
    """Computes a collision-safe partition name when recoloring a partition.

    Custom (non-auto-generated) names are preserved verbatim. Auto-generated
    ``#rrggbb_N`` names adopt ``new_color_hex`` with the lowest non-negative
    integer suffix not present in ``existing_names``.

    Args:
        current_name: Existing partition name.
        new_color_hex: Target hex color string (e.g., ``"#ff00aa"``).
        existing_names: Names already used by sibling partitions in the layer.

    Returns:
        Updated partition name string.
    """
    if not _AUTO_PARTITION_NAME_RE.match(current_name):
        return current_name
    prefix = new_color_hex.lower()
    used = set(existing_names)
    idx = 0
    while f"{prefix}_{idx}" in used:
        idx += 1
    return f"{prefix}_{idx}"


class CommandID(IntEnum):
    """Identifiers for undo commands that support ``mergeWith`` coalescing."""

    ROTATION_COMMAND_ID = auto()
    OPACITY_COMMAND_ID = auto()
    EMBROIDERY_PARAMS_COMMAND_ID = auto()
    NUDGE_POSITION_COMMAND_ID = auto()


class UpdateTextLayerCommand(QUndoCommand):
    """Undoable command that replaces a ``TextLayer`` with updated text/font/color."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        text: str,
        font_name: str,
        color_name: str,
        parent: QUndoCommand | None,
    ):
        """Initializes the instance and renders the updated ``TextLayer`` snapshot.

        Args:
            state: Owning project ``State``.
            layer: Existing ``TextLayer`` to update.
            text: Replacement text string.
            font_name: Bitmap font path or resource name.
            color_name: Hex color string for the text.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(parent)
        self._state = state
        self._old_layer = layer

        # Deep-copy properties and embroidery params so undo snapshots remain isolated.
        self._new_layer = TextLayer(text, font_name, color_name)
        self._new_layer._uuid = self._old_layer.uuid
        self._new_layer.properties = copy.deepcopy(self._old_layer.properties)
        self._new_layer.embroidery_params = copy.deepcopy(self._old_layer.embroidery_params)
        # Rebuild partitions with canvas background color so updated glyphs digitize immediately.
        bg_color_str = getattr(state, "canvas_background_color", None)
        bg_color = QColor(bg_color_str) if isinstance(bg_color_str, str) else None
        self._new_layer.create_partitions(bg_color)
        self.setText(f"Update TextLayer {self._new_layer.name}: {self._new_layer.text}")

    @override
    def undo(self) -> None:
        self._state._update_text_layer(self._old_layer)

    @override
    def redo(self) -> None:
        self._state._update_text_layer(self._new_layer)


class UpdateLayerPropertiesCommand(QUndoCommand):
    """Undoable base command for replacing a layer's ``LayerProperties``."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        properties: LayerProperties,
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            properties: New ``LayerProperties`` snapshot.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(parent)
        self._state = state
        self._layer = layer
        self._new_properties = properties
        self._old_properties = layer.properties

    @override
    def undo(self) -> None:
        self._state._set_layer_properties(self._layer, self._old_properties)

    @override
    def redo(self) -> None:
        self._state._set_layer_properties(self._layer, self._new_properties)


class UpdateLayerRotationCommand(UpdateLayerPropertiesCommand):
    """Mergeable undo command for updating a layer's rotation angle."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        rotation: int,
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            rotation: New rotation angle in degrees.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        properties = copy.deepcopy(layer.properties)
        properties.rotation = rotation
        super().__init__(state, layer, properties, parent)
        self.setText(f"Rotation {rotation}")

    @override
    def id(self) -> int:
        return CommandID.ROTATION_COMMAND_ID

    @override
    def mergeWith(self, other: QUndoCommand) -> bool:
        if not isinstance(other, UpdateLayerRotationCommand):
            return False
        if self._layer != other._layer:
            return False
        self._new_properties = other._new_properties
        self.setText(f"Rotation {self._new_properties.rotation}")
        self.setObsolete(self._new_properties == self._old_properties)
        return True


class UpdateLayerPositionCommand(UpdateLayerPropertiesCommand):
    """Undoable command for updating a layer's ``(x_mm, y_mm)`` position."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        position: tuple[float, float],
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            position: New top-left ``(x_mm, y_mm)`` position.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        properties = copy.deepcopy(layer.properties)
        properties.position = position
        super().__init__(state, layer, properties, parent)
        if self._old_properties.position[0] == self._new_properties.position[0]:
            self.setText(f"Position Y: {self._new_properties.position[1]}")
        elif self._old_properties.position[1] == self._new_properties.position[1]:
            self.setText(f"Position X: {self._new_properties.position[0]}")
        else:
            self.setText(f"Position XY: {self._new_properties.position}")


class NudgeLayerPositionCommand(UpdateLayerPositionCommand):
    """Mergeable undo command for arrow-key layer nudging."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        position: tuple[float, float],
        parent: QUndoCommand | None,
    ):
        """Initialize a coalesceable nudge position command."""
        super().__init__(state, layer, position, parent)
        self.setText(f"Nudge Layer ({position[0]:.1f}, {position[1]:.1f})")

    @override
    def id(self) -> int:
        return CommandID.NUDGE_POSITION_COMMAND_ID

    @override
    def mergeWith(self, other: QUndoCommand) -> bool:
        if not isinstance(other, NudgeLayerPositionCommand):
            return False
        if self._layer is not other._layer:
            return False
        self._new_properties = other._new_properties
        pos = self._new_properties.position
        self.setText(f"Nudge Layer ({pos[0]:.1f}, {pos[1]:.1f})")
        self.setObsolete(self._new_properties == self._old_properties)
        return True


class UpdateLayerPixelSizeCommand(UpdateLayerPropertiesCommand):
    """Undoable command for updating a layer's physical pixel dimensions."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        pixel_size: tuple[float, float],
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            pixel_size: New pixel ``(width_mm, height_mm)``.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        properties = copy.deepcopy(layer.properties)
        properties.pixel_size = pixel_size
        super().__init__(state, layer, properties, parent)
        self.setText(f"Pixel Size: {pixel_size}")


class UpdateLayerOpacityCommand(UpdateLayerPropertiesCommand):
    """Mergeable undo command for updating a layer's opacity."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        opacity: float,
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            opacity: New opacity in ``[0.0, 1.0]``.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        properties = copy.deepcopy(layer.properties)
        properties.opacity = opacity
        super().__init__(state, layer, properties, parent)
        self.setText(f"Opacity: {opacity}")

    @override
    def id(self) -> int:
        return CommandID.OPACITY_COMMAND_ID

    @override
    def mergeWith(self, other: QUndoCommand) -> bool:
        if not isinstance(other, UpdateLayerOpacityCommand):
            return False
        if self._layer != other._layer:
            return False
        self._new_properties = other._new_properties
        self.setText(f"Opacity: {self._new_properties.opacity}")
        self.setObsolete(self._new_properties == self._old_properties)
        return True


class UpdateLayerVisibleCommand(UpdateLayerPropertiesCommand):
    """Undoable command for toggling a layer's visibility."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        visible: bool,
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            visible: New visibility state.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        properties = copy.deepcopy(layer.properties)
        properties.visible = visible
        super().__init__(state, layer, properties, parent)
        self.setText(f"Visible: {visible}")


class UpdateLayerLockedCommand(UpdateLayerPropertiesCommand):
    """Undoable command for locking or unlocking a layer."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        locked: bool,
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            locked: New lock state.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        properties = copy.deepcopy(layer.properties)
        properties.locked = bool(locked)
        super().__init__(state, layer, properties, parent)
        action = "Lock" if locked else "Unlock"
        self.setText(f"{action} Layer: {layer.name or layer.uuid}")


class UnlockAllLayersCommand(QUndoCommand):
    """Atomic undoable command unlocking all currently locked layers."""

    def __init__(
        self,
        state: State,
        layers: Sequence[Layer],
        parent: QUndoCommand | None = None,
    ):
        """Initializes the instance."""
        super().__init__("Unlock All Layers", parent)
        self._state = state
        self._snapshots: list[tuple[Layer, LayerProperties, LayerProperties]] = []
        for layer in layers:
            if not layer.locked:
                continue
            old_props = copy.deepcopy(layer.properties)
            new_props = copy.deepcopy(layer.properties)
            new_props.locked = False
            self._snapshots.append((layer, old_props, new_props))

    @override
    def undo(self) -> None:
        for layer, old_props, _new_props in reversed(self._snapshots):
            self._state._set_layer_properties(layer, copy.deepcopy(old_props))

    @override
    def redo(self) -> None:
        for layer, _old_props, new_props in self._snapshots:
            self._state._set_layer_properties(layer, copy.deepcopy(new_props))


class BatchUpdateLayerEmbroideryParamsCommand(QUndoCommand):
    """Atomic undoable command updating embroidery parameters across multiple layers."""

    def __init__(
        self,
        state: State,
        updates: Sequence[tuple[Layer, EmbroideryParameters]],
        label: str,
        parent: QUndoCommand | None = None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            updates: Sequence of ``(layer, new_params)`` pairs to apply atomically.
            label: Undo history description.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(label, parent)
        self._state = state
        self._entries: list[tuple[Layer, EmbroideryParameters, EmbroideryParameters]] = [
            (layer, copy.deepcopy(layer.embroidery_params), copy.deepcopy(new_params))
            for layer, new_params in updates
            if new_params != layer.embroidery_params
        ]

    @override
    def undo(self) -> None:
        for layer, old_params, _new_params in reversed(self._entries):
            self._state._set_layer_embroidery_params(layer, copy.deepcopy(old_params))

    @override
    def redo(self) -> None:
        for layer, _old_params, new_params in self._entries:
            self._state._set_layer_embroidery_params(layer, copy.deepcopy(new_params))


class TogglePartitionStopCommand(QUndoCommand):
    """Undoable command toggling ``Partition.stop_after`` on one partition."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        partition: Partition,
        stop_after: bool,
        parent: QUndoCommand | None = None,
    ):
        """Initializes the instance."""
        label = (
            f"Add Stop After {partition.name or 'Partition'}"
            if stop_after
            else f"Remove Stop After {partition.name or 'Partition'}"
        )
        super().__init__(label, parent)
        self._state = state
        self._layer = layer
        self._partition = partition
        self._old_stop = bool(partition.stop_after)
        self._new_stop = bool(stop_after)

    @override
    def undo(self) -> None:
        self._state._set_partition_stop_after(self._layer, self._partition, self._old_stop)

    @override
    def redo(self) -> None:
        self._state._set_partition_stop_after(self._layer, self._partition, self._new_stop)


class UpdateLayerNameCommand(UpdateLayerPropertiesCommand):
    """Undoable command for renaming a layer."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        name: str | None,
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            name: New layer name, or None.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        properties = copy.deepcopy(layer.properties)
        properties.name = name
        super().__init__(state, layer, properties, parent)
        self.setText(f"Name: {name}")


class UpdateLayerPixelAspectRatioModeCommand(UpdateLayerPropertiesCommand):
    """Undoable command for updating a layer's pixel aspect ratio preset."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        pixel_aspect_ratio_mode: str,
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            pixel_aspect_ratio_mode: Aspect ratio preset label.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        properties = copy.deepcopy(layer.properties)
        properties.pixel_aspect_ratio_mode = pixel_aspect_ratio_mode
        super().__init__(state, layer, properties, parent)
        self.setText(f"Pixel Aspect Ratio Mode: {pixel_aspect_ratio_mode}")


class UpdateStatePropertyCommand(QUndoCommand):
    """Parameterized undoable command for updating a scalar/tuple project setting."""

    def __init__(
        self,
        state: State,
        label: str,
        old_value: Any,
        new_value: Any,
        applier: Any,
        parent: QUndoCommand | None = None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            label: Undo history text shown for this property update.
            old_value: Value before the command executes.
            new_value: Value after the command executes.
            applier: Bound ``State`` mutator accepting one value argument.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(label, parent)
        self._state = state
        self._old_value = old_value
        self._new_value = new_value
        self._applier = applier

    @override
    def undo(self) -> None:
        self._applier(self._old_value)

    @override
    def redo(self) -> None:
        self._applier(self._new_value)


class AddLayerCommand(QUndoCommand):
    """Undoable command for appending a layer to the project."""

    def __init__(self, state: State, layer: Layer, parent: QUndoCommand | None):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: New ``Layer`` to append.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(f"New Layer: {layer.properties.name}", parent)
        self._state = state
        self._new_layer = layer

    @override
    def undo(self) -> None:
        self._state._delete_layer(self._new_layer)

    @override
    def redo(self) -> None:
        self._state._add_layer(self._new_layer)


class DeleteLayerCommand(QUndoCommand):
    """Undoable command for removing a layer from the project."""

    def __init__(self, state: State, layer: Layer, parent: QUndoCommand | None):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Existing ``Layer`` to remove.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(f"Delete Layer: {layer.properties.name}", parent)
        self._state = state
        self._old_layer = layer
        try:
            self._old_index: int | None = state.layers.index(layer)
        except ValueError:
            self._old_index = None

    @override
    def undo(self) -> None:
        self._state._add_layer(self._old_layer, index=self._old_index)

    @override
    def redo(self) -> None:
        self._state._delete_layer(self._old_layer)


class UpdatePartitionRouteCommand(QUndoCommand):
    """Undoable command for replacing a partition's stitch route."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        partition: Partition,
        route: Sequence[Shape],
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Layer containing ``partition``.
            partition: Target ``Partition``.
            route: Replacement sequence of ``Shape`` items.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(f"Update Partition Route: {partition.name}", parent)
        self._state = state
        self._layer = layer
        self._partition = partition
        self._new_route = list(route)
        self._old_route = list(partition.route)
        self._old_has_custom_routing = layer.has_custom_routing

    @override
    def undo(self) -> None:
        self._layer.has_custom_routing = self._old_has_custom_routing
        self._state._update_partition_route(self._layer, self._partition, self._old_route)

    @override
    def redo(self) -> None:
        self._layer.has_custom_routing = True
        self._state._update_partition_route(self._layer, self._partition, self._new_route)


class UpdateLayerPartitionsCommand(QUndoCommand):
    """Undoable command for replacing or reordering a layer's partitions."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        partitions: Mapping[str, Partition],
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            partitions: New mapping of partition UUIDs to ``Partition`` objects.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(f"Reorder Partitions: {layer.name}", parent)
        self._state = state
        self._layer = layer
        self._new_partitions = dict(partitions)
        self._old_partitions = copy.copy(layer.partitions)
        self._old_has_custom_routing = layer.has_custom_routing

    @override
    def undo(self) -> None:
        self._layer.has_custom_routing = self._old_has_custom_routing
        self._state._update_layer_partitions(self._layer, self._old_partitions)

    @override
    def redo(self) -> None:
        self._layer.has_custom_routing = True
        self._state._update_layer_partitions(self._layer, self._new_partitions)


class UpdateLayerImageCommand(QUndoCommand):
    """Undoable command for replacing a layer's bitmap image and partitions."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        new_image: QImage,
        new_partitions: Mapping[str, Partition],
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            new_image: Replacement raster ``QImage``.
            new_partitions: Rebuilt partition mapping for ``new_image``.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(f"Edit Layer Pixels: {layer.name}", parent)
        self._state = state
        self._layer = layer
        self._new_image = new_image.copy()
        self._old_image = layer.image.copy()
        self._new_partitions = dict(new_partitions)
        self._old_partitions = copy.copy(layer.partitions)
        self._old_has_custom_routing = layer.has_custom_routing

    @override
    def undo(self) -> None:
        self._layer.has_custom_routing = self._old_has_custom_routing
        self._state._update_layer_image_and_partitions(
            self._layer, self._old_image, self._old_partitions
        )

    @override
    def redo(self) -> None:
        self._layer.has_custom_routing = False
        self._state._update_layer_image_and_partitions(
            self._layer, self._new_image, self._new_partitions
        )


class CropLayerCommand(QUndoCommand):
    """Undoable command that crops a layer's image, updates partitions, and adjusts position."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        new_image: QImage,
        new_partitions: Mapping[str, Partition],
        new_position: tuple[float, float],
        *,
        preserve_custom_routing: bool = False,
        parent: QUndoCommand | None = None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer`` being cropped.
            new_image: Cropped raster ``QImage``.
            new_partitions: Translated or re-parsed partition mapping.
            new_position: Adjusted world ``(x_mm, y_mm)`` preserving canvas alignment.
            preserve_custom_routing: True when existing routes were shifted verbatim
                rather than re-parsed.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(f"Crop Layer to Content: {layer.name}", parent)
        self._state = state
        self._layer = layer
        self._old_image = layer.image.copy()
        self._new_image = new_image.copy()
        self._old_partitions = copy.copy(layer.partitions)
        self._new_partitions = dict(new_partitions)
        self._old_position = layer.properties.position
        self._new_position = (float(new_position[0]), float(new_position[1]))
        self._old_has_custom_routing = layer.has_custom_routing
        self._new_has_custom_routing = (
            layer.has_custom_routing if preserve_custom_routing else False
        )

    @override
    def undo(self) -> None:
        self._layer.has_custom_routing = self._old_has_custom_routing
        self._state._apply_layer_crop(
            self._layer,
            self._old_image,
            self._old_partitions,
            self._old_position,
        )

    @override
    def redo(self) -> None:
        self._layer.has_custom_routing = self._new_has_custom_routing
        self._state._apply_layer_crop(
            self._layer,
            self._new_image,
            self._new_partitions,
            self._new_position,
        )


class DeletePartitionCommand(QUndoCommand):
    """Undoable command for removing a partition from a layer."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        partition: Partition,
        new_partitions: Mapping[str, Partition],
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer``.
            partition: ``Partition`` being removed.
            new_partitions: Remaining partition mapping after deletion.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(f"Delete Partition: {partition.name}", parent)
        self._state = state
        self._layer = layer
        self._partition = partition
        self._new_partitions = dict(new_partitions)
        self._old_partitions = layer.partitions
        self._old_has_custom_routing = layer.has_custom_routing

    @override
    def undo(self) -> None:
        self._layer.has_custom_routing = self._old_has_custom_routing
        self._state._update_layer_partitions(self._layer, self._old_partitions)

    @override
    def redo(self) -> None:
        self._layer.has_custom_routing = True
        self._state._update_layer_partitions(self._layer, self._new_partitions)


class ChangePartitionColorCommand(QUndoCommand):
    """Undoable command for recoloring a partition while preserving its stitch route."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        partition: Partition,
        new_color_hex: str,
        parent: QUndoCommand | None,
    ):
        """Initializes the instance and prepares recolored image and metadata snapshots.

        Args:
            state: Owning project ``State``.
            layer: Target ``Layer`` containing ``partition``.
            partition: ``Partition`` whose pixels and color metadata are updated.
            new_color_hex: Target hex color string (e.g., ``"#00ff88"``).
            parent: Optional parent ``QUndoCommand``, or None.
        """
        target_qcolor = QColor(new_color_hex)
        normalized_hex = target_qcolor.name()
        super().__init__(f"Change Partition Color: {partition.name} -> {normalized_hex}", parent)
        self._state = state
        self._layer = layer
        self._partition = partition

        self._old_image = layer.image.copy()
        new_image = layer.image.convertToFormat(QImage.Format.Format_ARGB32)
        img_w = new_image.width()
        img_h = new_image.height()
        for shape in partition.route:
            if isinstance(shape, Rect) and 0 <= shape.x < img_w and 0 <= shape.y < img_h:
                new_image.setPixelColor(shape.x, shape.y, target_qcolor)
        self._new_image = new_image

        self._old_color = partition.color
        self._new_color = normalized_hex
        self._old_name = partition.name
        if partition.name is not None:
            sibling_names = [
                part.name
                for part in layer.partitions.values()
                if part is not partition and part.name is not None
            ]
            self._new_name: str | None = compute_recolored_partition_name(
                partition.name, normalized_hex, sibling_names
            )
        else:
            self._new_name = None

        self._update_text_color = isinstance(layer, TextLayer) and (
            len(layer.partitions) == 1
            or (
                layer.color_name is not None
                and self._old_color is not None
                and layer.color_name.lower() == self._old_color.lower()
            )
        )
        self._old_text_color_name = layer.color_name if isinstance(layer, TextLayer) else None
        self._new_text_color_name = (
            normalized_hex if self._update_text_color else self._old_text_color_name
        )

    @override
    def undo(self) -> None:
        self._state._apply_partition_color(
            self._layer,
            self._partition,
            self._old_image,
            self._old_color,
            self._old_name,
            self._old_text_color_name if self._update_text_color else None,
            update_text_color=self._update_text_color,
        )

    @override
    def redo(self) -> None:
        self._state._apply_partition_color(
            self._layer,
            self._partition,
            self._new_image,
            self._new_color,
            self._new_name,
            self._new_text_color_name if self._update_text_color else None,
            update_text_color=self._update_text_color,
        )


class UpdateStateLayersCommand(QUndoCommand):
    """Undoable command for reordering layers in the project stack."""

    def __init__(
        self,
        state: State,
        layers: Sequence[Layer],
        parent: QUndoCommand | None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            layers: Reordered sequence of project layers.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__("Reorder Layers", parent)
        self._state = state
        self._new_layers = list(layers)
        self._old_layers = state.layers

    @override
    def undo(self) -> None:
        self._state._set_layers(self._old_layers)

    @override
    def redo(self) -> None:
        self._state._set_layers(self._new_layers)


class UpdateLayerEmbroideryParamsCommand(QUndoCommand):
    """Undoable command for updating per-layer machine embroidery parameters."""

    def __init__(
        self,
        state: State,
        layer: Layer,
        params: EmbroideryParameters,
        parent: QUndoCommand | None,
    ):
        """Initializes the instance and records old and new parameter snapshots.

        Args:
            state: Owning project ``State``.
            layer: Target layer whose parameters changed.
            params: New ``EmbroideryParameters`` snapshot.
            parent: Optional parent ``QUndoCommand``, or None.
        """
        super().__init__(parent)
        self._state = state
        self._layer = layer
        self._old_params = copy.deepcopy(layer.embroidery_params)
        self._new_params = copy.deepcopy(params)
        self._changed_fields = frozenset(
            field.name
            for field in fields(EmbroideryParameters)
            if getattr(self._old_params, field.name) != getattr(self._new_params, field.name)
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

    @override
    def id(self) -> int:
        return CommandID.EMBROIDERY_PARAMS_COMMAND_ID

    @override
    def mergeWith(self, other: QUndoCommand) -> bool:
        """Merges consecutive single-field slider or spinbox edits on one field.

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

    @override
    def undo(self) -> None:
        self._state._set_layer_embroidery_params(self._layer, copy.deepcopy(self._old_params))

    @override
    def redo(self) -> None:
        self._state._set_layer_embroidery_params(self._layer, copy.deepcopy(self._new_params))


class UpdateStateEmbroideryExportSettingsCommand(QUndoCommand):
    """Undoable command recording persisted machine-embroidery export defaults."""

    def __init__(
        self,
        state: State,
        filename: str | None,
        origin_mode: str,
        snap_to_pec: bool,
        parent: QUndoCommand | None = None,
        *,
        thread_palette: str | None = None,
    ):
        """Initializes the instance.

        Args:
            state: Owning project ``State``.
            filename: Export file path, or None if cleared.
            origin_mode: Coordinate origin mode string.
            snap_to_pec: Whether colors quantize to the active thread palette.
            parent: Optional parent ``QUndoCommand``, or None.
            thread_palette: Optional thread palette identifier, or None to keep
                the project's current palette.
        """
        super().__init__("Embroidery Export Settings", parent)
        self._state = state
        self._old_filename = state.properties.embroidery_export_filename
        self._old_origin_mode = state.properties.embroidery_origin_mode
        self._old_snap_to_pec = bool(state.properties.embroidery_snap_to_pec)
        self._old_thread_palette = state.properties.embroidery_thread_palette
        self._new_filename = filename
        self._new_origin_mode = origin_mode
        self._new_snap_to_pec = bool(snap_to_pec)
        self._new_thread_palette = (
            thread_palette
            if thread_palette is not None
            else state.properties.embroidery_thread_palette
        )

    @override
    def undo(self) -> None:
        self._state._set_embroidery_export_settings(
            self._old_filename,
            self._old_origin_mode,
            self._old_snap_to_pec,
            self._old_thread_palette,
        )

    @override
    def redo(self) -> None:
        self._state._set_embroidery_export_settings(
            self._new_filename,
            self._new_origin_mode,
            self._new_snap_to_pec,
            self._new_thread_palette,
        )
