# Pixem
# Copyright 2025 - Ricardo Quesada

"""Central project state model, persistence, export orchestration, and undo stack."""

import copy
import logging
import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any, Self

import toml
from PySide6.QtCore import QByteArray, QFile, QIODevice, QObject, Signal
from PySide6.QtGui import QColor, QImage, QImageWriter, QUndoStack

from embroidery import (
    CUSTOM_FABRIC_PRESET_ID,
    DEFAULT_BASTING_COLOR,
    DEFAULT_BASTING_MARGIN_MM,
    DEFAULT_BASTING_STITCH_LENGTH_MM,
    DEFAULT_OVERLAP_BLEED_MM,
    DEFAULT_THREAD_PALETTE_ID,
    BastingBoxConfig,
    EmbroideryExporter,
    StitchPlan,
    StitchPlanner,
    apply_fabric_preset,
    get_fabric_preset,
    get_thread_matcher,
    has_thread_palette,
    normalize_hex_color,
    resolve_fabric_preset_id,
    resolve_thread_palette_id,
)
from embroidery.exporter import atomic_temp_output
from export_svg import ExportToSvg
from layer import (
    EmbroideryParameters,
    Layer,
    LayerProperties,
    TextLayer,
    _is_finite_number,
    _parse_float_pair,
)
from partition import Partition
from preferences import get_global_preferences
from shape import Shape
from state_properties import StateProperties, StatePropertyFlags
from undo_commands import (
    AddLayerCommand,
    BatchUpdateLayerEmbroideryParamsCommand,
    ChangePartitionColorCommand,
    CropLayerCommand,
    DeleteLayerCommand,
    DeletePartitionCommand,
    NudgeLayerPositionCommand,
    TogglePartitionStopCommand,
    UnlockAllLayersCommand,
    UpdateLayerEmbroideryParamsCommand,
    UpdateLayerImageCommand,
    UpdateLayerLockedCommand,
    UpdateLayerNameCommand,
    UpdateLayerOpacityCommand,
    UpdateLayerPartitionsCommand,
    UpdateLayerPixelAspectRatioModeCommand,
    UpdateLayerPixelSizeCommand,
    UpdateLayerPositionCommand,
    UpdateLayerRotationCommand,
    UpdateLayerVisibleCommand,
    UpdatePartitionRouteCommand,
    UpdateStateEmbroideryExportSettingsCommand,
    UpdateStateLayersCommand,
    UpdateStatePropertyCommand,
    UpdateTextLayerCommand,
)

logger = logging.getLogger(__name__)


class State(QObject):
    """Single source of truth for an open Pixem project and its undo stack.

    Signals notify connected views and caches when layers, layer properties,
    partitions, embroidery parameters, or project-level settings change.
    """

    layer_added = Signal(Layer)
    layer_removed = Signal(Layer)
    layer_property_changed = Signal(Layer)
    layer_pixels_changed = Signal(Layer)
    state_property_changed = Signal(StatePropertyFlags, StateProperties)
    partition_route_updated = Signal(Layer, Partition)
    layer_partitions_changed = Signal(Layer)
    layers_reordered = Signal()
    layer_embroidery_params_changed = Signal(Layer)

    def __init__(self):
        """Initializes the instance with preference defaults and an empty undo stack."""
        super().__init__()
        self._project_filename: str | None = None
        prefs = get_global_preferences()
        default_palette = resolve_thread_palette_id(prefs.get_thread_palette())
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
            embroidery_thread_palette=default_palette,
        )
        self._layers: dict[str, Layer] = {}
        self._undo_stack = QUndoStack()

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        """Deserializes a ``State`` instance from a TOML project mapping.

        Args:
            data: Parsed project dictionary containing ``layers`` and optional
                ``properties``.

        Returns:
            Populated ``State`` instance.
        """
        if not isinstance(data, Mapping) or "layers" not in data:
            raise ValueError("Project data must be a mapping containing 'layers'")
        dict_layers = data["layers"]
        if not isinstance(dict_layers, Mapping):
            raise TypeError(f"Expected layers mapping, got {type(dict_layers).__name__}")

        state = cls()
        state._properties.embroidery_thread_palette = DEFAULT_THREAD_PALETTE_ID
        for key, value in dict_layers.items():
            layer = Layer.from_dict(value)
            state._layers[layer.uuid] = layer
            if key != layer.uuid:
                logger.error("Dictionary key %s does not match layer UUID %s", key, layer.uuid)
        if "properties" in data:
            raw_props = data["properties"]
            if not isinstance(raw_props, Mapping):
                raise ValueError(f"Expected properties mapping, got {type(raw_props).__name__}")
            # Filter to known dataclass fields so older or newer files load safely.
            valid_prop_fields = {field.name for field in fields(StateProperties)}
            props_data = asdict(state._properties)
            props_data.update({k: v for k, v in raw_props.items() if k in valid_prop_fields})

            state._properties = StateProperties(**props_data)
            state._properties.hoop_size = _parse_float_pair(
                state._properties.hoop_size, "hoop_size", positive=True
            )
            if not _is_finite_number(state._properties.zoom_factor) or (
                float(state._properties.zoom_factor) <= 0.0
            ):
                raise ValueError(f"Invalid zoom_factor: {state._properties.zoom_factor!r}")
            state._properties.zoom_factor = float(state._properties.zoom_factor)
            sel_layer = state._properties.selected_layer_uuid
            if sel_layer is not None and sel_layer not in state._layers:
                state._properties.selected_layer_uuid = None
            if not isinstance(state._properties.hoop_visible, bool):
                state._properties.hoop_visible = bool(state._properties.hoop_visible)
            if state._properties.embroidery_origin_mode not in ("design_center", "hoop_center"):
                state._properties.embroidery_origin_mode = "design_center"
            if (
                "embroidery_snap_to_pec" not in raw_props
                and "embroidery_snap_to_palette" in raw_props
            ):
                state._properties.embroidery_snap_to_pec = bool(
                    raw_props["embroidery_snap_to_palette"]
                )
            if not isinstance(state._properties.embroidery_snap_to_pec, bool):
                state._properties.embroidery_snap_to_pec = False
            raw_palette = state._properties.embroidery_thread_palette
            if not isinstance(raw_palette, str) or not has_thread_palette(raw_palette):
                if raw_palette not in (None, "", DEFAULT_THREAD_PALETTE_ID):
                    logger.warning(
                        "Unknown thread palette %r in project; falling back to %s",
                        raw_palette,
                        DEFAULT_THREAD_PALETTE_ID,
                    )
                state._properties.embroidery_thread_palette = DEFAULT_THREAD_PALETTE_ID
            state._properties.fabric_preset = resolve_fabric_preset_id(
                state._properties.fabric_preset
            )
            state._properties.basting_box_enabled = bool(state._properties.basting_box_enabled)
            raw_margin = state._properties.basting_box_margin_mm
            state._properties.basting_box_margin_mm = (
                max(1.0, min(25.0, float(raw_margin)))
                if _is_finite_number(raw_margin)
                else DEFAULT_BASTING_MARGIN_MM
            )
            raw_len = state._properties.basting_box_stitch_length_mm
            state._properties.basting_box_stitch_length_mm = (
                max(2.0, min(12.0, float(raw_len)))
                if _is_finite_number(raw_len)
                else DEFAULT_BASTING_STITCH_LENGTH_MM
            )
            raw_basting_color = state._properties.basting_box_color
            if not isinstance(raw_basting_color, str) or not QColor(raw_basting_color).isValid():
                state._properties.basting_box_color = DEFAULT_BASTING_COLOR
            else:
                state._properties.basting_box_color = QColor(raw_basting_color).name()
            state._properties.remove_overlaps = bool(state._properties.remove_overlaps)
            raw_bleed = state._properties.remove_overlaps_bleed_mm
            state._properties.remove_overlaps_bleed_mm = (
                max(0.0, min(3.0, float(raw_bleed)))
                if _is_finite_number(raw_bleed)
                else DEFAULT_OVERLAP_BLEED_MM
            )
        return state

    def to_dict(self) -> dict[str, Any]:
        """Serializes the project properties and layers to a TOML-safe dict."""
        return {
            "properties": asdict(self._properties),
            "layers": {uuid: layer.to_dict() for uuid, layer in self._layers.items()},
        }

    @classmethod
    def load_from_filename(cls, filename: str) -> Self | None:
        """Loads a ``.pixemproj`` TOML file into a new ``State``.

        Args:
            filename: Path to the project file.

        Returns:
            Loaded ``State`` instance, or None if the file could not be read or
            parsed.
        """
        logger.info("Loading project from filename %s", filename)
        try:
            with open(filename, encoding="utf-8") as file:
                data = toml.load(file)
                if not isinstance(data, dict) or not data:
                    logger.error("Failed to load project from %s", filename)
                    return None
                state = cls.from_dict(data)
                state._project_filename = filename
                return state
        except (
            AttributeError,
            FileNotFoundError,
            IndexError,
            OSError,
            toml.TomlDecodeError,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            logger.error("Could not load file from %s, error: %s", filename, exc)
            return None

    def write_snapshot_to_filename(self, filename: str | None) -> bool:
        """Atomically serializes the project to ``filename`` without mutating state.

        Unlike ``save_to_filename()``, this leaves ``project_filename`` and the undo
        stack's clean state untouched, making it safe for background crash-recovery
        snapshots.

        Args:
            filename: Destination file path, or None (no-op).

        Returns:
            True if the project was written successfully, False otherwise.
        """
        if filename is None:
            return False

        data = self.to_dict()
        try:
            with (
                atomic_temp_output(Path(filename)) as tmp_path,
                open(tmp_path, "w", encoding="utf-8") as file,
            ):
                toml.dump(data, file)
                file.flush()
                os.fsync(file.fileno())
        except OSError as exc:
            logger.error("Could not save file to %s, error: %s", filename, exc)
            return False
        except Exception:
            # Boundary catch so unexpected TOML/Qt serialization errors never crash the UI.
            logger.exception("Unexpected error saving project to %s", filename)
            return False
        return True

    def save_to_filename(self, filename: str | None) -> bool:
        """Atomically serializes and writes the project to ``filename`` and marks clean.

        Args:
            filename: Destination file path, or None (no-op).

        Returns:
            True if the project was written successfully, False otherwise.
        """
        logger.info("Saving project to filename %s", filename)
        if not self.write_snapshot_to_filename(filename):
            return False

        # Set project_filename before setClean() so cleanChanged slots see the new path.
        self._project_filename = filename
        self._undo_stack.setClean()
        return True

    def export_to_svg(self, filename: str) -> bool:
        """Exports all visible project layers to an Ink/Stitch-compatible SVG file.

        Args:
            filename: Destination SVG file path.

        Returns:
            True if the SVG file was written successfully, False if no visible
            layers exist or writing fails.
        """
        visible_layers = [
            layer
            for layer in self._layers.values()
            if layer.visible and layer.properties.opacity > 0.0
        ]
        if not visible_layers:
            logger.warning("No visible layers found. Cannot export SVG file")
            return False

        exporter = ExportToSvg(filename, self._properties.hoop_size)
        for layer in visible_layers:
            exporter.add_layer(layer)
        try:
            exporter.write_to_svg()
        except OSError as exc:
            logger.error("Failed to write SVG to %s. Error: %s", filename, exc)
            return False
        self._properties.export_filename = filename
        return True

    def export_to_embroidery(
        self,
        filename: str,
        stitch_plan: StitchPlan | None = None,
        origin_mode: str = "design_center",
        snap_to_pec: bool = False,
        remember_settings: bool = True,
        thread_palette: str | None = None,
    ) -> StitchPlan:
        """Digitizes the project if needed and exports to a machine embroidery file.

        Args:
            filename: Destination machine file path (extension selects format).
            stitch_plan: Optional precomputed ``StitchPlan`` to avoid re-planning,
                or None to compute a fresh plan from current layers.
            origin_mode: Coordinate origin (``"design_center"`` or ``"hoop_center"``).
            snap_to_pec: If True, quantize thread colors to the selected palette.
            remember_settings: If True, push changed export defaults onto the undo stack.
            thread_palette: Optional thread palette identifier overriding the
                project's default palette, or None to use ``self.thread_palette``.

        Returns:
            The exported ``StitchPlan``.
        """
        effective_palette = (
            thread_palette
            if thread_palette is not None
            else resolve_thread_palette_id(self._properties.embroidery_thread_palette)
        )
        plan = stitch_plan
        if plan is None:
            matcher = (
                get_thread_matcher(effective_palette)
                if has_thread_palette(effective_palette)
                else get_thread_matcher(DEFAULT_THREAD_PALETTE_ID)
            )
            plan = StitchPlanner(thread_matcher=matcher).plan_project(
                self.layers,
                self.hoop_size,
                basting_box=self.basting_box_config,
                remove_overlaps=self.remove_overlaps,
                remove_overlaps_bleed_mm=self.remove_overlaps_bleed_mm,
            )
        design_name = Path(filename).stem or "Pixem Design"
        EmbroideryExporter().export(
            plan=plan,
            filepath=filename,
            design_name=design_name,
            origin_mode=origin_mode,
            snap_to_pec=snap_to_pec,
            thread_palette=effective_palette,
        )
        new_filename = str(filename)
        new_snap_to_pec = bool(snap_to_pec)
        if remember_settings and (
            self._properties.embroidery_export_filename != new_filename
            or self._properties.embroidery_origin_mode != origin_mode
            or bool(self._properties.embroidery_snap_to_pec) != new_snap_to_pec
            or self._properties.embroidery_thread_palette != effective_palette
        ):
            self._undo_stack.push(
                UpdateStateEmbroideryExportSettingsCommand(
                    self,
                    new_filename,
                    origin_mode,
                    new_snap_to_pec,
                    None,
                    thread_palette=effective_palette,
                )
            )
        return plan

    def export_to_png(self, filename: str, image: QImage) -> bool:
        """Atomically writes a pre-rendered ``QImage`` to a PNG file.

        Args:
            filename: Destination PNG path.
            image: Rendered image to save.

        Returns:
            True if the PNG file was written successfully, False otherwise.
        """
        try:
            with atomic_temp_output(Path(filename)) as tmp_path:
                qfile = QFile(str(tmp_path))
                if not qfile.open(QIODevice.OpenModeFlag.WriteOnly):
                    raise OSError(qfile.errorString() or "Failed to open temporary PNG file")
                writer: QImageWriter | None = None
                try:
                    writer = QImageWriter(qfile, QByteArray(b"PNG"))
                    if not writer.write(image):
                        raise OSError(writer.errorString() or "Failed to write PNG image")
                finally:
                    # Release writer before closing qfile so the OS descriptor closes prior to os.replace().
                    writer = None
                    qfile.close()
        except OSError as exc:
            logger.error("Failed to save QImage to %s. Error: %s", filename, exc)
            return False
        logger.info("QImage saved successfully to %s", filename)
        return True

    def add_layer(self, layer: Layer) -> None:
        """Pushes an undoable command to append ``layer``."""
        self._undo_stack.push(AddLayerCommand(self, layer, None))

    def delete_layer(self, layer: Layer) -> None:
        """Pushes an undoable command to remove ``layer``."""
        if layer.uuid not in self._layers:
            logger.error("Cannot delete layer. Layer %s does not belong to this state", layer.name)
            return
        self._undo_stack.push(DeleteLayerCommand(self, layer, None))

    def duplicate_layer(self, layer: Layer) -> None:
        """Clones ``layer`` with a 2 mm offset and pushes an undoable add command.

        Args:
            layer: Existing layer owned by this state.
        """
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot duplicate layer. Layer %s does not belong to this state", layer.name
            )
            return

        new_layer = layer.clone()
        new_layer.properties.position = (layer.position.x() + 2.0, layer.position.y() + 2.0)
        if new_layer.name:
            new_layer.name = f"{new_layer.name} copy"
        self._undo_stack.push(AddLayerCommand(self, new_layer, None))

    def fit_layer_to_hoop(self, layer: Layer) -> None:
        """Scales and centers ``layer`` inside the current hoop via undoable command.

        Args:
            layer: Existing layer owned by this state.
        """
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot fit layer to hoop. Layer %s does not belong to this state", layer.name
            )
            return

        new_props = layer.calculate_fit_to_hoop_properties(self._properties.hoop_size)
        self.set_layer_properties(layer, new_props)

    def get_layer_for_uuid(self, layer_uuid: str) -> Layer | None:
        """Returns the layer matching ``layer_uuid``, or None if absent."""
        return self._layers.get(layer_uuid)

    def set_layer_properties(self, layer: Layer, properties: LayerProperties) -> None:
        """Pushes one or a macro-grouped set of property-update undo commands.

        Args:
            layer: Target layer owned by this state.
            properties: Replacement ``LayerProperties`` values.
        """
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot set layer properties. Layer %s does not belong to this state", layer.name
            )
            return

        if properties == layer.properties:
            return

        current = layer.properties
        command_specs: list[tuple[type[Any], Any]] = []
        if properties.rotation != current.rotation:
            command_specs.append((UpdateLayerRotationCommand, properties.rotation))
        if properties.position != current.position:
            command_specs.append((UpdateLayerPositionCommand, properties.position))
        if properties.pixel_size != current.pixel_size:
            command_specs.append((UpdateLayerPixelSizeCommand, properties.pixel_size))
        if properties.visible != current.visible:
            command_specs.append((UpdateLayerVisibleCommand, properties.visible))
        if properties.locked != current.locked:
            command_specs.append((UpdateLayerLockedCommand, properties.locked))
        if properties.opacity != current.opacity:
            command_specs.append((UpdateLayerOpacityCommand, properties.opacity))
        if properties.name != current.name:
            command_specs.append((UpdateLayerNameCommand, properties.name))
        if properties.pixel_aspect_ratio_mode != current.pixel_aspect_ratio_mode:
            command_specs.append(
                (UpdateLayerPixelAspectRatioModeCommand, properties.pixel_aspect_ratio_mode)
            )

        if len(command_specs) > 1:
            self._undo_stack.beginMacro("Update Layer Properties")
        # Construct each command immediately before push() because each constructor
        # snapshots layer.properties mutated by the preceding command's redo().
        for command_cls, value in command_specs:
            self._undo_stack.push(command_cls(self, layer, value, None))
        if len(command_specs) > 1:
            self._undo_stack.endMacro()

    def nudge_layer_position(self, layer: Layer, dx_mm: float, dy_mm: float) -> None:
        """Pushes a coalesceable undo command offsetting ``layer`` by ``(dx_mm, dy_mm)``."""
        if layer.uuid not in self._layers:
            logger.error("Cannot nudge layer. Layer %s does not belong to this state", layer.name)
            return
        if not (math.isfinite(dx_mm) and math.isfinite(dy_mm)) or (dx_mm == 0.0 and dy_mm == 0.0):
            return
        new_pos = (
            round(layer.position.x() + dx_mm, 4),
            round(layer.position.y() + dy_mm, 4),
        )
        self._undo_stack.push(NudgeLayerPositionCommand(self, layer, new_pos, None))

    def set_layer_embroidery_params(self, layer: Layer, params: EmbroideryParameters) -> None:
        """Pushes an undoable command to update ``layer.embroidery_params``.

        Args:
            layer: Target layer owned by this state.
            params: New ``EmbroideryParameters`` values.
        """
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot set embroidery params. Layer %s does not belong to this state",
                layer.name,
            )
            return

        if params == layer.embroidery_params:
            return

        self._undo_stack.push(UpdateLayerEmbroideryParamsCommand(self, layer, params, None))

    def set_layer_locked(self, layer: Layer, locked: bool) -> None:
        """Pushes an undoable command locking or unlocking ``layer``."""
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot change lock state. Layer %s does not belong to this state", layer.name
            )
            return
        flag = bool(locked)
        if layer.locked == flag:
            return
        self._undo_stack.push(UpdateLayerLockedCommand(self, layer, flag, None))

    def unlock_all_layers(self) -> int:
        """Unlocks every locked layer in one undoable step; returns count unlocked."""
        locked_layers = [layer for layer in self._layers.values() if layer.locked]
        if not locked_layers:
            return 0
        self._undo_stack.push(UnlockAllLayersCommand(self, locked_layers, None))
        return len(locked_layers)

    def apply_fabric_preset_to_layer(self, layer: Layer, preset_id: str) -> bool:
        """Applies ``preset_id`` digitization defaults to ``layer`` undoably."""
        if layer.uuid not in self._layers:
            return False
        resolved = resolve_fabric_preset_id(preset_id)
        if resolved == CUSTOM_FABRIC_PRESET_ID:
            return False
        updated = apply_fabric_preset(layer.embroidery_params, resolved)
        if updated == layer.embroidery_params:
            return False
        self._undo_stack.push(UpdateLayerEmbroideryParamsCommand(self, layer, updated, None))
        return True

    def apply_fabric_preset_to_all_layers(
        self, preset_id: str, *, include_locked: bool = False
    ) -> int:
        """Applies ``preset_id`` across unlocked (or all) layers in one atomic undo step."""
        resolved = resolve_fabric_preset_id(preset_id)
        preset = get_fabric_preset(resolved)
        if preset is None:
            return 0
        updates: list[tuple[Layer, EmbroideryParameters]] = []
        for layer in self._layers.values():
            if not include_locked and layer.locked:
                continue
            updated = apply_fabric_preset(layer.embroidery_params, resolved)
            if updated != layer.embroidery_params:
                updates.append((layer, updated))
        if not updates and self._properties.fabric_preset == resolved:
            return 0
        label = f"Apply Fabric Preset: {preset.display_name}"
        self._undo_stack.beginMacro(label)
        if self._properties.fabric_preset != resolved:
            self.fabric_preset = resolved
        if updates:
            self._undo_stack.push(BatchUpdateLayerEmbroideryParamsCommand(self, updates, label))
        self._undo_stack.endMacro()
        return len(updates)

    def batch_update_layer_embroidery_params(
        self,
        updates: Sequence[tuple[Layer, EmbroideryParameters]],
        label: str,
    ) -> int:
        """Applies multiple layer embroidery parameter updates in one atomic undo step."""
        valid = [
            (layer, params)
            for layer, params in updates
            if layer.uuid in self._layers and params != layer.embroidery_params
        ]
        if not valid:
            return 0
        self._undo_stack.push(BatchUpdateLayerEmbroideryParamsCommand(self, valid, label))
        return len(valid)

    def update_partition_route(
        self, layer: Layer, partition: Partition, route: Sequence[Shape]
    ) -> None:
        """Pushes an undoable command replacing ``partition.route``.

        Args:
            layer: Owning layer.
            partition: Target partition inside ``layer``.
            route: Replacement sequence of shapes.
        """
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot update partition route. Layer %s does not belong to this state",
                layer.name,
            )
            return

        if partition not in layer.partitions.values():
            logger.error("Partition %s does not belong to layer %s", partition.name, layer.name)
            return

        self._undo_stack.push(UpdatePartitionRouteCommand(self, layer, partition, route, None))

    def update_layer_partitions(self, layer: Layer, partitions: Mapping[str, Partition]) -> None:
        """Pushes an undoable command replacing or reordering ``layer.partitions``."""
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot update layer partitions. Layer %s does not belong to this state",
                layer.name,
            )
            return

        self._undo_stack.push(UpdateLayerPartitionsCommand(self, layer, partitions, None))

    def delete_partition(self, layer: Layer, partition: Partition) -> None:
        """Pushes an undoable command removing ``partition`` from ``layer``."""
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot delete partition. Layer %s does not belong to this state", layer.name
            )
            return

        partition_uuid = next(
            (uid for uid, part in layer.partitions.items() if part == partition),
            None,
        )
        if partition_uuid is None:
            logger.error("Partition %s does not belong to layer %s", partition.name, layer.name)
            return

        new_partitions = copy.copy(layer.partitions)
        del new_partitions[partition_uuid]
        self._undo_stack.push(DeletePartitionCommand(self, layer, partition, new_partitions, None))

    def change_partition_color(self, layer: Layer, partition: Partition, new_color: str) -> bool:
        """Recolors a partition's pixels and metadata while preserving its stitch route.

        Args:
            layer: Owning ``Layer`` in this project state.
            partition: Target ``Partition`` inside ``layer``.
            new_color: New color specification accepted by ``QColor`` (e.g., ``"#00ff88"``).

        Returns:
            True if a recolor undo command was pushed, False if validation failed
            or ``new_color`` matches the partition's current color.
        """
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot change partition color. Layer %s does not belong to this state",
                layer.name,
            )
            return False

        if partition not in layer.partitions.values():
            logger.error("Partition %s does not belong to layer %s", partition.name, layer.name)
            return False

        if not isinstance(new_color, str) or not new_color.strip():
            logger.warning("Invalid partition color: %r", new_color)
            return False

        qcolor = QColor(new_color)
        if not qcolor.isValid():
            logger.warning("Invalid partition color: %r", new_color)
            return False

        normalized = qcolor.name()
        if partition.color is not None:
            old_qcolor = QColor(partition.color)
            if old_qcolor.isValid() and old_qcolor.name() == normalized:
                return False

        self._undo_stack.push(ChangePartitionColorCommand(self, layer, partition, normalized, None))
        return True

    def set_partition_stop_after(
        self, layer: Layer, partition: Partition, stop_after: bool
    ) -> bool:
        """Toggles an explicit machine stop after ``partition`` undoably."""
        if layer.uuid not in self._layers or partition not in layer.partitions.values():
            return False
        flag = bool(stop_after)
        if partition.stop_after == flag:
            return False
        self._undo_stack.push(TogglePartitionStopCommand(self, layer, partition, flag, None))
        return True

    def group_colors_in_layers(self) -> int:
        """Reorders partitions across unlocked layers to minimize thread changes.

        Runs two safe passes in one atomic undo step:

        1. **Intra-layer grouping:** Groups matching-color partitions within each
           unlocked layer (preserving relative first-seen color order and never
           crossing explicit ``stop_after`` boundaries).
        2. **Cross-layer seam alignment:** For every adjacent pair of visible
           layers sharing a thread color, moves that shared color to the end of
           the earlier layer and/or the start of the later layer (respecting
           ``stop_after`` and layer locks) so ``coalesced_export_blocks()``
           merges them into one color stop without altering layer stacking.

        Returns:
            Number of layers whose partition ordering changed.
        """
        working: dict[str, list[tuple[str, Partition]]] = {
            layer.uuid: list(layer.partitions.items()) for layer in self._layers.values()
        }

        # Pass 1: Intra-layer grouping between stop_after boundaries.
        for layer in self._layers.values():
            if layer.locked or len(working[layer.uuid]) < 3:
                continue
            items = working[layer.uuid]
            segments: list[list[tuple[str, Partition]]] = [[]]
            for key, part in items:
                segments[-1].append((key, part))
                if part.stop_after:
                    segments.append([])

            new_items: list[tuple[str, Partition]] = []
            for seg in segments:
                if len(seg) <= 2:
                    new_items.extend(seg)
                    continue
                grouped_order: list[str] = []
                by_color: dict[str, list[tuple[str, Partition]]] = {}
                for key, part in seg:
                    color_key = (part.color or "").lower()
                    if color_key not in by_color:
                        grouped_order.append(color_key)
                        by_color[color_key] = []
                    by_color[color_key].append((key, part))
                for color_key in grouped_order:
                    new_items.extend(by_color[color_key])
            working[layer.uuid] = new_items

        # Pass 2: Cross-layer seam alignment across consecutive visible layers.
        visible_layers = [
            layer
            for layer in self._layers.values()
            if layer.visible and layer.opacity > 0.0 and working[layer.uuid]
        ]
        # Track pinned head colors (already matched with an earlier seam) so aligning
        # seam (i, i+1) never breaks an already-aligned seam (i-1, i).
        pinned_head_color: dict[str, str] = {}

        for idx in range(len(visible_layers) - 1):
            prev_layer = visible_layers[idx]
            next_layer = visible_layers[idx + 1]
            prev_items = working[prev_layer.uuid]
            next_items = working[next_layer.uuid]

            if prev_items[-1][1].stop_after:
                continue

            prev_last_color = (prev_items[-1][1].color or "").lower()
            next_first_color = (next_items[0][1].color or "").lower()
            if prev_last_color and prev_last_color == next_first_color:
                pinned_head_color[next_layer.uuid] = next_first_color
                continue

            # Tail segment of prev_layer: strictly after its last stop_after partition.
            tail_start = 0
            for i, (_k, part) in enumerate(prev_items):
                if part.stop_after:
                    tail_start = i + 1
            # Do not displace prev_layer's pinned head color group if it sits in the tail.
            prev_pinned = pinned_head_color.get(prev_layer.uuid)
            if prev_pinned is not None:
                while (
                    tail_start < len(prev_items)
                    and (prev_items[tail_start][1].color or "").lower() == prev_pinned
                ):
                    tail_start += 1

            # Head segment of next_layer: strictly before any stop_after partition.
            head_end = len(next_items)
            for i, (_k, part) in enumerate(next_items):
                if part.stop_after:
                    head_end = i
                    break

            prev_tail_colors = (
                {(p.color or "").lower() for _k, p in prev_items[tail_start:] if p.color}
                if not prev_layer.locked
                else ({prev_last_color} if prev_last_color else set())
            )
            next_head_colors = (
                {(p.color or "").lower() for _k, p in next_items[:head_end] if p.color}
                if not next_layer.locked
                else ({next_first_color} if next_first_color else set())
            )
            shared = prev_tail_colors & next_head_colors
            if not shared:
                continue

            # Prefer a color already at one side of the seam (minimal disruption).
            if next_first_color in shared:
                chosen = next_first_color
            elif prev_last_color in shared:
                chosen = prev_last_color
            else:
                chosen = next(
                    (
                        (p.color or "").lower()
                        for _k, p in next_items[:head_end]
                        if (p.color or "").lower() in shared
                    ),
                    "",
                )
            if not chosen:
                continue

            if not prev_layer.locked and prev_last_color != chosen:
                prefix = prev_items[:tail_start]
                tail = prev_items[tail_start:]
                stay = [kv for kv in tail if (kv[1].color or "").lower() != chosen]
                move = [kv for kv in tail if (kv[1].color or "").lower() == chosen]
                working[prev_layer.uuid] = prefix + stay + move

            if not next_layer.locked and next_first_color != chosen:
                head = next_items[:head_end]
                suffix = next_items[head_end:]
                move = [kv for kv in head if (kv[1].color or "").lower() == chosen]
                stay = [kv for kv in head if (kv[1].color or "").lower() != chosen]
                working[next_layer.uuid] = move + stay + suffix

            pinned_head_color[next_layer.uuid] = chosen

        reordered: list[tuple[Layer, dict[str, Partition]]] = []
        for layer in self._layers.values():
            orig_keys = list(layer.partitions.keys())
            new_items = working[layer.uuid]
            if [k for k, _ in new_items] != orig_keys:
                reordered.append((layer, dict(new_items)))

        if not reordered:
            return 0
        self._undo_stack.beginMacro("Group Colors")
        for layer, new_parts in reordered:
            self._undo_stack.push(UpdateLayerPartitionsCommand(self, layer, new_parts, None))
        self._undo_stack.endMacro()
        return len(reordered)

    def recolor_layers(
        self,
        color_map: Mapping[str, str],
        layers: Sequence[Layer] | None = None,
    ) -> int:
        """Applies a ``source_hex -> target_hex`` palette swap across ``layers`` as one undo step.

        Preserves every partition's custom stitch route.

        Args:
            color_map: Mapping of normalized ``#rrggbb`` source colors to target colors.
            layers: Target layers to recolor, or None for all unlocked layers.

        Returns:
            Total number of partitions recolored.
        """
        norm_map: dict[str, str] = {}
        for src, dst in color_map.items():
            try:
                ns = normalize_hex_color(src)
                nd = normalize_hex_color(dst)
            except ValueError:
                continue
            if ns != nd:
                norm_map[ns] = nd
        if not norm_map:
            return 0

        targets = (
            [lyr for lyr in layers if lyr.uuid in self._layers and not lyr.locked]
            if layers is not None
            else [lyr for lyr in self._layers.values() if not lyr.locked]
        )
        pending: list[tuple[Layer, Partition, str]] = []
        for layer in targets:
            for partition in layer.partitions.values():
                if not partition.color:
                    continue
                try:
                    part_hex = normalize_hex_color(partition.color)
                except ValueError:
                    continue
                new_hex = norm_map.get(part_hex)
                if new_hex is not None and new_hex != part_hex:
                    pending.append((layer, partition, new_hex))

        if not pending:
            return 0
        self._undo_stack.beginMacro("Recolor Artwork")
        for layer, partition, new_hex in pending:
            self._undo_stack.push(
                ChangePartitionColorCommand(self, layer, partition, new_hex, None)
            )
        self._undo_stack.endMacro()
        return len(pending)

    def update_text_layer(self, layer: Layer, text: str, font_name: str, color_name: str) -> None:
        """Pushes an undoable command regenerating a ``TextLayer``."""
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot update text layer. Layer %s does not belong to this state", layer.name
            )
            return
        self._undo_stack.push(
            UpdateTextLayerCommand(self, layer, text, font_name, color_name, None)
        )

    def update_layer_image_and_partitions(
        self, layer: Layer, new_image: QImage, new_partitions: Mapping[str, Partition]
    ) -> None:
        """Pushes an undoable command updating a layer's bitmap and partitions."""
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot update layer image/partitions. Layer %s does not belong to this state",
                layer.name,
            )
            return
        self._undo_stack.push(UpdateLayerImageCommand(self, layer, new_image, new_partitions, None))

    def crop_layer_to_content(
        self,
        layer: Layer,
        new_image: QImage,
        new_partitions: Mapping[str, Partition],
        new_position: tuple[float, float],
        *,
        preserve_custom_routing: bool = False,
    ) -> None:
        """Pushes an atomic undoable command cropping ``layer`` and adjusting its position."""
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot crop layer. Layer %s does not belong to this state",
                layer.name,
            )
            return
        self._undo_stack.push(
            CropLayerCommand(
                self,
                layer,
                new_image,
                new_partitions,
                new_position,
                preserve_custom_routing=preserve_custom_routing,
            )
        )

    @property
    def undo_stack(self) -> QUndoStack:
        """``QUndoStack`` tracking all reversible edits for this project."""
        return self._undo_stack

    @property
    def selected_layer(self) -> Layer | None:
        """Currently selected ``Layer``, or None if unselected or missing."""
        if self._properties.selected_layer_uuid is None:
            return None
        layer = self._layers.get(self._properties.selected_layer_uuid)
        if layer is not None:
            return layer
        logger.warning("selected_layer: Layer '%s' not found", self._properties.selected_layer_uuid)
        return None

    @property
    def selected_layer_uuid(self) -> str | None:
        """UUID of the currently selected layer, or None if none is selected."""
        return self._properties.selected_layer_uuid

    @selected_layer_uuid.setter
    def selected_layer_uuid(self, layer_uuid: str | None) -> None:
        if layer_uuid is None:
            if self._properties.selected_layer_uuid is not None:
                self._properties.selected_layer_uuid = None
                self.state_property_changed.emit(
                    StatePropertyFlags.SELECTED_LAYER_UUID, self.properties
                )
            return
        if layer_uuid not in self._layers:
            logger.error(
                "Failed to change selected_layer_uuid. Layer UUID '%s' not found in %s",
                layer_uuid,
                self._layers,
            )
            return
        if self._properties.selected_layer_uuid != layer_uuid:
            self._properties.selected_layer_uuid = layer_uuid
            self.state_property_changed.emit(
                StatePropertyFlags.SELECTED_LAYER_UUID, self.properties
            )

    def _set_layers(self, layers: Sequence[Layer]) -> None:
        self._layers = {layer.uuid: layer for layer in layers}
        self.layers_reordered.emit()

    def reorder_layers(self, layers: Sequence[Layer]) -> None:
        """Pushes an undoable command reordering the project's layer stack."""
        self._undo_stack.push(UpdateStateLayersCommand(self, layers, None))

    @property
    def layers(self) -> list[Layer]:
        """Ordered list of ``Layer`` objects from bottom to top."""
        return list(self._layers.values())

    @property
    def properties(self) -> StateProperties:
        """Project-wide ``StateProperties`` container."""
        return self._properties

    @property
    def zoom_factor(self) -> float:
        """Canvas zoom multiplier (1.0 equals 100%)."""
        return self._properties.zoom_factor

    @zoom_factor.setter
    def zoom_factor(self, zoom_factor: float) -> None:
        # Zoom is viewport/camera state, not a document edit, so skip the undo stack.
        val = float(zoom_factor)
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"zoom_factor must be a finite positive number, got {zoom_factor!r}")
        if self._properties.zoom_factor != val:
            self._set_zoom_factor(val)

    @property
    def project_filename(self) -> str | None:
        """Backing ``.pixemproj`` file path, or None if never saved or loaded."""
        return self._project_filename

    @project_filename.setter
    def project_filename(self, filename: str | None) -> None:
        self._project_filename = filename

    @property
    def hoop_size(self) -> tuple[float, float]:
        """Hoop width and height in inches."""
        return self._properties.hoop_size

    @hoop_size.setter
    def hoop_size(self, hoop_size: tuple[float, float]) -> None:
        if self._properties.hoop_size != hoop_size:
            self._undo_stack.push(
                UpdateStatePropertyCommand(
                    self,
                    f"Hoop Size: {hoop_size}",
                    self._properties.hoop_size,
                    hoop_size,
                    self._set_hoop_size,
                )
            )

    @property
    def hoop_visible(self) -> bool:
        """Whether the hoop boundary overlay is visible."""
        return self._properties.hoop_visible

    @property
    def thread_palette(self) -> str:
        """Active embroidery thread palette identifier for this project."""
        return self._properties.embroidery_thread_palette

    @thread_palette.setter
    def thread_palette(self, palette_id: str) -> None:
        if not has_thread_palette(palette_id):
            raise ValueError(f"Unknown thread palette: {palette_id!r}")
        if self._properties.embroidery_thread_palette != palette_id:
            self._undo_stack.push(
                UpdateStatePropertyCommand(
                    self,
                    f"Thread Palette: {palette_id}",
                    self._properties.embroidery_thread_palette,
                    palette_id,
                    self._set_thread_palette,
                )
            )

    @property
    def fabric_preset(self) -> str:
        """Default fabric preset ID for this project (``"custom"`` or built-in ID)."""
        return self._properties.fabric_preset

    @fabric_preset.setter
    def fabric_preset(self, preset_id: str) -> None:
        resolved = resolve_fabric_preset_id(preset_id)
        if self._properties.fabric_preset != resolved:
            self._undo_stack.push(
                UpdateStatePropertyCommand(
                    self,
                    f"Fabric Preset: {resolved}",
                    self._properties.fabric_preset,
                    resolved,
                    self._set_fabric_preset,
                )
            )

    @property
    def basting_box_enabled(self) -> bool:
        """Whether an automatic first-sewn basting box is enabled for this project."""
        return self._properties.basting_box_enabled

    @basting_box_enabled.setter
    def basting_box_enabled(self, enabled: bool) -> None:
        self.set_basting_box_settings(enabled=bool(enabled))

    @property
    def basting_box_margin_mm(self) -> float:
        """Outward margin from the design bounding box for the basting box (mm)."""
        return self._properties.basting_box_margin_mm

    @property
    def basting_box_stitch_length_mm(self) -> float:
        """Running stitch length along the basting box perimeter (mm)."""
        return self._properties.basting_box_stitch_length_mm

    @property
    def basting_box_color(self) -> str:
        """Hex color string for the basting box stitch block."""
        return self._properties.basting_box_color

    @property
    def basting_box_config(self) -> BastingBoxConfig:
        """Immutable ``BastingBoxConfig`` snapshot for stitch planning."""
        return BastingBoxConfig(
            enabled=bool(self._properties.basting_box_enabled),
            margin_mm=float(self._properties.basting_box_margin_mm),
            stitch_length_mm=float(self._properties.basting_box_stitch_length_mm),
            color_hex=str(self._properties.basting_box_color),
        )

    def set_basting_box_settings(
        self,
        *,
        enabled: bool | None = None,
        margin_mm: float | None = None,
        stitch_length_mm: float | None = None,
        color: str | None = None,
    ) -> None:
        """Updates document basting-box settings in one undoable command."""
        new_enabled = self._properties.basting_box_enabled if enabled is None else bool(enabled)
        new_margin = (
            self._properties.basting_box_margin_mm
            if margin_mm is None
            else max(1.0, min(25.0, float(margin_mm)))
        )
        new_length = (
            self._properties.basting_box_stitch_length_mm
            if stitch_length_mm is None
            else max(2.0, min(12.0, float(stitch_length_mm)))
        )
        if color is None:
            new_color = self._properties.basting_box_color
        else:
            qcolor = QColor(color)
            new_color = qcolor.name() if qcolor.isValid() else DEFAULT_BASTING_COLOR

        old_tuple = (
            self._properties.basting_box_enabled,
            self._properties.basting_box_margin_mm,
            self._properties.basting_box_stitch_length_mm,
            self._properties.basting_box_color,
        )
        new_tuple = (new_enabled, new_margin, new_length, new_color)
        if old_tuple == new_tuple:
            return
        label = (
            "Enable Basting Box"
            if new_enabled and not old_tuple[0]
            else ("Disable Basting Box" if not new_enabled and old_tuple[0] else "Basting Box")
        )
        self._undo_stack.push(
            UpdateStatePropertyCommand(
                self,
                label,
                old_tuple,
                new_tuple,
                self._set_basting_box_tuple,
            )
        )

    @property
    def remove_overlaps(self) -> bool:
        """Whether hidden lower-layer overlaps are suppressed during stitch planning."""
        return self._properties.remove_overlaps

    @remove_overlaps.setter
    def remove_overlaps(self, enabled: bool) -> None:
        self.set_remove_overlaps_settings(enabled=bool(enabled))

    @property
    def remove_overlaps_bleed_mm(self) -> float:
        """Tuck-under margin preserved at upper-layer edges when removing overlaps (mm)."""
        return self._properties.remove_overlaps_bleed_mm

    def set_remove_overlaps_settings(
        self,
        *,
        enabled: bool | None = None,
        bleed_mm: float | None = None,
    ) -> None:
        """Updates document overlap-removal settings in one undoable command."""
        new_enabled = self._properties.remove_overlaps if enabled is None else bool(enabled)
        new_bleed = (
            self._properties.remove_overlaps_bleed_mm
            if bleed_mm is None
            else max(0.0, min(3.0, float(bleed_mm)))
        )
        old_tuple = (
            self._properties.remove_overlaps,
            self._properties.remove_overlaps_bleed_mm,
        )
        new_tuple = (new_enabled, new_bleed)
        if old_tuple == new_tuple:
            return
        label = (
            "Enable Remove Overlaps"
            if new_enabled and not old_tuple[0]
            else (
                "Disable Remove Overlaps" if not new_enabled and old_tuple[0] else "Remove Overlaps"
            )
        )
        self._undo_stack.push(
            UpdateStatePropertyCommand(
                self,
                label,
                old_tuple,
                new_tuple,
                self._set_remove_overlaps_tuple,
            )
        )

    @hoop_visible.setter
    def hoop_visible(self, visible: bool) -> None:
        if self._properties.hoop_visible != visible:
            self._undo_stack.push(
                UpdateStatePropertyCommand(
                    self,
                    f"Hoop Visible: {visible}",
                    self._properties.hoop_visible,
                    visible,
                    self._set_hoop_visible,
                )
            )

    @property
    def hoop_color(self) -> str:
        """Hex color string for the hoop boundary overlay."""
        return self._properties.hoop_color

    @hoop_color.setter
    def hoop_color(self, color: str) -> None:
        if self._properties.hoop_color != color:
            self._undo_stack.push(
                UpdateStatePropertyCommand(
                    self,
                    f"Hoop Color: {color}",
                    self._properties.hoop_color,
                    color,
                    self._set_hoop_color,
                )
            )

    @property
    def canvas_background_color(self) -> str:
        """Hex color string for the canvas background."""
        return self._properties.canvas_background_color

    @canvas_background_color.setter
    def canvas_background_color(self, color: str) -> None:
        if self._properties.canvas_background_color != color:
            self._undo_stack.push(
                UpdateStatePropertyCommand(
                    self,
                    f"Canvas Background: {color}",
                    self._properties.canvas_background_color,
                    color,
                    self._set_canvas_background_color,
                )
            )

    @property
    def partition_foreground_color(self) -> str:
        """Hex color string for selected partition highlights."""
        return self._properties.partition_foreground_color

    @partition_foreground_color.setter
    def partition_foreground_color(self, color: str) -> None:
        if self._properties.partition_foreground_color != color:
            self._undo_stack.push(
                UpdateStatePropertyCommand(
                    self,
                    f"Partition Foreground: {color}",
                    self._properties.partition_foreground_color,
                    color,
                    self._set_partition_foreground_color,
                )
            )

    @property
    def partition_background_color(self) -> str:
        """Hex color string for unselected partition overlays."""
        return self._properties.partition_background_color

    @partition_background_color.setter
    def partition_background_color(self, color: str) -> None:
        if self._properties.partition_background_color != color:
            self._undo_stack.push(
                UpdateStatePropertyCommand(
                    self,
                    f"Partition Background: {color}",
                    self._properties.partition_background_color,
                    color,
                    self._set_partition_background_color,
                )
            )

    #
    # Private methods called by Undo Commands
    #
    def _set_layer_properties(self, layer: Layer, properties: LayerProperties) -> None:
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot set layer properties. Layer %s does not belong to this state", layer.name
            )
            return
        layer.properties = properties
        self.layer_property_changed.emit(layer)

    def _set_layer_embroidery_params(self, layer: Layer, params: EmbroideryParameters) -> None:
        """Applies deep-copied embroidery parameters and emits layer params signal."""
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot set embroidery params. Layer %s does not belong to this state",
                layer.name,
            )
            return
        target_layer = self._layers[layer.uuid]
        # Deep-copy params so undo snapshots cannot be mutated by later edits.
        target_layer.embroidery_params = copy.deepcopy(params)
        self.layer_embroidery_params_changed.emit(target_layer)

    def _update_partition_route(
        self, layer: Layer, partition: Partition, route: Sequence[Shape]
    ) -> None:
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot update partition route. Layer %s does not belong to this state",
                layer.name,
            )
            return
        if partition not in layer.partitions.values():
            logger.error("Partition %s does not belong to layer %s", partition.name, layer.name)
            return
        partition.route = list(route)
        self.partition_route_updated.emit(layer, partition)

    def _update_layer_partitions(self, layer: Layer, partitions: Mapping[str, Partition]) -> None:
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot update layer partitions. Layer %s does not belong to this state",
                layer.name,
            )
            return
        layer.partitions = dict(partitions)
        self.layer_partitions_changed.emit(layer)

    def _add_layer(self, layer: Layer, index: int | None = None) -> None:
        if index is None or layer.uuid in self._layers:
            self._layers[layer.uuid] = layer
        else:
            items = [(k, v) for k, v in self._layers.items() if k != layer.uuid]
            clamped_idx = max(0, min(index, len(items)))
            items.insert(clamped_idx, (layer.uuid, layer))
            self._layers = dict(items)
        self.selected_layer_uuid = layer.uuid
        self.layer_added.emit(layer)
        if index is not None and len(self._layers) > 1:
            self.layers_reordered.emit()

    def _delete_layer(self, layer: Layer) -> None:
        try:
            del self._layers[layer.uuid]
        except KeyError:
            logger.warning("Failed to remove layer, not found: %s", layer.name)
            return

        if self._layers:
            self.selected_layer_uuid = list(self._layers.keys())[-1]
        else:
            self.selected_layer_uuid = None

        self.layer_removed.emit(layer)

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

    def _set_thread_palette(self, palette_id: str) -> None:
        resolved = resolve_thread_palette_id(palette_id)
        if self._properties.embroidery_thread_palette != resolved:
            self._properties.embroidery_thread_palette = resolved
            self.state_property_changed.emit(StatePropertyFlags.THREAD_PALETTE, self.properties)

    def _set_fabric_preset(self, preset_id: str) -> None:
        resolved = resolve_fabric_preset_id(preset_id)
        if self._properties.fabric_preset != resolved:
            self._properties.fabric_preset = resolved
            self.state_property_changed.emit(StatePropertyFlags.FABRIC_PRESET, self.properties)

    def _set_basting_box_tuple(self, values: tuple[bool, float, float, str]) -> None:
        enabled, margin_mm, stitch_length_mm, color = values
        self._properties.basting_box_enabled = bool(enabled)
        self._properties.basting_box_margin_mm = float(margin_mm)
        self._properties.basting_box_stitch_length_mm = float(stitch_length_mm)
        self._properties.basting_box_color = str(color)
        self.state_property_changed.emit(StatePropertyFlags.BASTING_BOX, self.properties)

    def _set_remove_overlaps_tuple(self, values: tuple[bool, float]) -> None:
        enabled, bleed_mm = values
        self._properties.remove_overlaps = bool(enabled)
        self._properties.remove_overlaps_bleed_mm = float(bleed_mm)
        self.state_property_changed.emit(StatePropertyFlags.REMOVE_OVERLAPS, self.properties)

    def _set_partition_stop_after(
        self, layer: Layer, partition: Partition, stop_after: bool
    ) -> None:
        if layer.uuid not in self._layers or partition not in layer.partitions.values():
            return
        partition.stop_after = bool(stop_after)
        self.layer_partitions_changed.emit(layer)

    def _set_embroidery_export_settings(
        self,
        filename: str | None,
        origin_mode: str,
        snap_to_pec: bool,
        thread_palette: str | None = None,
    ) -> None:
        self._properties.embroidery_export_filename = filename
        self._properties.embroidery_origin_mode = origin_mode
        self._properties.embroidery_snap_to_pec = bool(snap_to_pec)
        if thread_palette is not None:
            resolved = resolve_thread_palette_id(thread_palette)
            if self._properties.embroidery_thread_palette != resolved:
                self._properties.embroidery_thread_palette = resolved
                self.state_property_changed.emit(StatePropertyFlags.THREAD_PALETTE, self.properties)

    #
    # Compatibility methods for PreferenceDialog
    #
    def get_hoop_size(self) -> tuple[float, float]:
        """Returns the hoop size in inches (``PreferenceDialog`` compatibility)."""
        return self.hoop_size

    def set_hoop_size(self, size: tuple[float, float]) -> None:
        """Sets the hoop size in inches (``PreferenceDialog`` compatibility)."""
        self.hoop_size = size

    def get_hoop_visible(self) -> bool:
        """Returns hoop visibility (``PreferenceDialog`` compatibility)."""
        return self.hoop_visible

    def set_hoop_visible(self, visible: bool) -> None:
        """Sets hoop visibility (``PreferenceDialog`` compatibility)."""
        self.hoop_visible = visible

    def get_hoop_color_name(self) -> str:
        """Returns the hoop hex color (``PreferenceDialog`` compatibility)."""
        return self.hoop_color

    def set_hoop_color_name(self, color: str) -> None:
        """Sets the hoop hex color (``PreferenceDialog`` compatibility)."""
        self.hoop_color = color

    def get_canvas_background_color_name(self) -> str:
        """Returns canvas background hex color (``PreferenceDialog`` compatibility)."""
        return self.canvas_background_color

    def set_canvas_background_color_name(self, color: str) -> None:
        """Sets canvas background hex color (``PreferenceDialog`` compatibility)."""
        self.canvas_background_color = color

    def get_partition_foreground_color_name(self) -> str:
        """Returns selected partition hex color (``PreferenceDialog`` compatibility)."""
        return self.partition_foreground_color

    def set_partition_foreground_color_name(self, color: str) -> None:
        """Sets selected partition hex color (``PreferenceDialog`` compatibility)."""
        self.partition_foreground_color = color

    def get_partition_background_color_name(self) -> str:
        """Returns unselected partition hex color (``PreferenceDialog`` compatibility)."""
        return self.partition_background_color

    def set_partition_background_color_name(self, color: str) -> None:
        """Sets unselected partition hex color (``PreferenceDialog`` compatibility)."""
        self.partition_background_color = color

    def get_thread_palette(self) -> str:
        """Returns the project thread palette ID (``PreferenceDialog`` compatibility)."""
        return self.thread_palette

    def set_thread_palette(self, palette_id: str) -> None:
        """Sets the project thread palette ID (``PreferenceDialog`` compatibility)."""
        self.thread_palette = palette_id

    def get_fabric_preset(self) -> str:
        """Returns the project default fabric preset ID."""
        return self.fabric_preset

    def set_fabric_preset(self, preset_id: str) -> None:
        """Sets the project default fabric preset ID."""
        self.fabric_preset = preset_id

    def _update_text_layer(self, new_layer: Layer) -> None:
        if new_layer.uuid not in self._layers:
            logger.error(
                "Cannot update text layer. Layer %s does not belong to this state",
                new_layer.name,
            )
            return
        self._layers[new_layer.uuid] = new_layer
        self.layer_pixels_changed.emit(new_layer)

    def _update_layer_image_and_partitions(
        self, layer: Layer, image: QImage, partitions: Mapping[str, Partition]
    ) -> None:
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot update layer image/partitions. Layer %s does not belong to this state",
                layer.name,
            )
            return
        layer.image = image
        layer.partitions = dict(partitions)
        self.layer_pixels_changed.emit(layer)

    def _apply_layer_crop(
        self,
        layer: Layer,
        image: QImage,
        partitions: Mapping[str, Partition],
        position: tuple[float, float],
    ) -> None:
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot apply layer crop. Layer %s does not belong to this state",
                layer.name,
            )
            return
        layer.image = image
        layer.partitions = dict(partitions)
        layer.properties.position = position
        self.layer_pixels_changed.emit(layer)
        self.layer_property_changed.emit(layer)

    def _apply_partition_color(
        self,
        layer: Layer,
        partition: Partition,
        image: QImage,
        color: str | None,
        name: str | None,
        text_color_name: str | None,
        *,
        update_text_color: bool = False,
    ) -> None:
        if layer.uuid not in self._layers:
            logger.error(
                "Cannot apply partition color. Layer %s does not belong to this state",
                layer.name,
            )
            return
        if partition not in layer.partitions.values():
            logger.error("Partition %s does not belong to layer %s", partition.name, layer.name)
            return
        layer.image = image
        partition.color = color
        partition.name = name
        if update_text_color and isinstance(layer, TextLayer):
            layer.color_name = text_color_name
        self.layer_pixels_changed.emit(layer)
