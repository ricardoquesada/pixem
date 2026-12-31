# Pixem
# Copyright 2025 Ricardo Quesada
"""Main-thread controller for Model Context Protocol (MCP) commands."""

from __future__ import annotations

import copy
import os.path
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import asdict
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QColor, QImageReader
from PySide6.QtWidgets import QMessageBox

from embroidery import (
    SUPPORTED_FILL_METHODS,
    EmbroideryExporter,
    EmbroideryExportError,
    has_thread_palette,
    list_thread_palettes,
    resolve_thread_palette_id,
)
from embroidery.exporter import VALID_ORIGIN_MODES, _validate_output_path
from embroidery.model import collect_stitch_plan_warnings
from image_utils import crop_image_to_content, qimage_to_base64_string
from layer import (
    EMBROIDERY_FLOAT_BOUNDS,
    EMBROIDERY_INT_BOUNDS,
    VALID_PIXEL_ASPECT_RATIO_MODES,
    EmbroideryParameters,
    ImageLayer,
    Layer,
    LayerProperties,
    TextLayer,
    _is_finite_number,
)
from mcp_server import McpBridge, McpServerThread
from mcp_status_widget import McpCallRecord, McpServerState
from partition import Partition
from path_finder import PathFinder
from shape import Path, Point, Rect
from stitch_rendering import ViewMode

if TYPE_CHECKING:
    from main_window import MainWindow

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

ALLOWED_MCP_FONT_NAMES: frozenset[str] = frozenset(
    {":/fonts/petscii-charset.bin", ":/fonts/atascii-charset.bin"}
)
MAX_MCP_TEXT_LENGTH = 512
MAX_MCP_IMAGE_DIM = 2048
MIN_MCP_PIXEL_SIZE_MM = 0.1
MAX_MCP_PIXEL_SIZE_MM = 100.0
MIN_MCP_POSITION_MM = -5000.0
MAX_MCP_POSITION_MM = 5000.0


def is_strict_int(value: object) -> bool:
    """Return True if ``value`` is an integer and not a ``bool``."""
    return isinstance(value, int) and not isinstance(value, bool)


def parse_partition_color_rgb(color_str: str | None) -> int:
    """Parse a partition hex color string into a 24-bit RGB int, or ``-1`` if invalid."""
    if not color_str:
        return -1
    qc = QColor(color_str)
    if not qc.isValid():
        return -1
    return qc.rgb() & 0xFFFFFF


def compute_covered_colors(
    layer: Layer, partition_uuid: str | None, partition: Partition
) -> frozenset[int]:
    """Collect 24-bit RGB colors of later-stitched partitions in ``layer``.

    Restricts ``covered_colors`` to later partitions in the same layer (since other
    layers use independent transforms and pixel grids) and excludes the target
    partition's own color so split same-color sibling partitions are not treated as
    contrasting future cover.
    """
    current_color_int = parse_partition_color_rgb(partition.color)
    later_colors: set[int] = set()
    seen_target = False

    for part_uuid, part in layer.partitions.items():
        if not seen_target:
            if part_uuid == partition_uuid or part is partition:
                seen_target = True
            continue
        part_color_int = parse_partition_color_rgb(part.color)
        if part_color_int != -1:
            later_colors.add(part_color_int)

    if current_color_int != -1:
        later_colors.discard(current_color_int)

    return frozenset(later_colors)


def validate_embroidery_param_updates(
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
            if not is_strict_int(val) or not (lo <= val <= hi):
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


class McpCommandController:
    """Validates and executes MCP bridge commands on the Qt GUI thread."""

    def __init__(self, window: MainWindow):
        """Initializes the controller bound to ``window``."""
        self._window = window
        self.bridge: McpBridge | None = None
        self.server_thread: McpServerThread | None = None

    def set_server_thread(self, server_thread: McpServerThread) -> None:
        """Registers the background MCP server thread for clean shutdown and telemetry."""
        self.server_thread = server_thread
        server_thread.server_error.connect(self.on_server_error)
        for sig_name, slot in (
            ("server_started", self._on_server_started),
            ("server_stopped", self._on_server_stopped),
            ("tool_called", self._on_tool_called),
        ):
            sig = getattr(server_thread, sig_name, None)
            connect_fn = getattr(sig, "connect", None)
            if callable(connect_fn):
                connect_fn(slot)
        running = server_thread.isRunning()
        port = getattr(server_thread, "port", None)
        if running is True and isinstance(port, int):
            self._on_server_started(port)

    def start_server(self, port: int = 8123) -> None:
        """Starts the local Streamable HTTP MCP server thread on ``port``."""
        if self.server_thread is not None and self.server_thread.isRunning():
            return
        if self.bridge is None:
            bridge = McpBridge()
            self.setup_bridge(bridge)
        assert self.bridge is not None
        server_thread = McpServerThread(self.bridge, port=port)
        self.set_server_thread(server_thread)
        server_thread.start()

    def stop_server(self) -> None:
        """Stops the registered MCP server thread if still active."""
        if self.server_thread is not None:
            self.server_thread.stop()
            self.server_thread = None
        self._window.on_mcp_status_changed(McpServerState.DISABLED)

    def _on_server_started(self, port: int) -> None:
        self._window.on_mcp_status_changed(McpServerState.LISTENING, port=port)

    def _on_server_stopped(self) -> None:
        self._window.on_mcp_status_changed(McpServerState.DISABLED)

    def _on_tool_called(self, record: McpCallRecord) -> None:
        self._window.on_mcp_tool_called(record)

    def on_server_error(self, message: str) -> None:
        """Clears thread handle and displays an error dialog when MCP server startup fails."""
        self.server_thread = None
        self._window.on_mcp_status_changed(McpServerState.ERROR, error_message=message)
        QMessageBox.warning(
            self._window,
            QCoreApplication.translate("MainWindow", "MCP Server Error"),
            message,
        )

    def setup_bridge(self, bridge: McpBridge) -> None:
        """Connects ``MainWindow`` MCP slots to signals emitted by ``bridge``."""
        self.bridge = bridge
        win = self._window
        bridge.get_project_info_requested.connect(win._on_mcp_get_project_info)
        bridge.get_layer_details_requested.connect(win._on_mcp_get_layer_details)
        bridge.get_layer_image_requested.connect(win._on_mcp_get_layer_image)
        bridge.get_partition_route_requested.connect(win._on_mcp_get_partition_route)
        bridge.find_auto_path_requested.connect(win._on_mcp_find_auto_path)
        bridge.add_layer_requested.connect(win._on_mcp_add_layer)
        bridge.delete_layer_requested.connect(win._on_mcp_delete_layer)
        bridge.duplicate_layer_requested.connect(win._on_mcp_duplicate_layer)
        bridge.fit_layer_to_hoop_requested.connect(win._on_mcp_fit_layer_to_hoop)
        bridge.set_layer_properties_requested.connect(win._on_mcp_set_layer_properties)
        bridge.set_layer_embroidery_params_requested.connect(
            win._on_mcp_set_layer_embroidery_params
        )
        bridge.set_partition_route_requested.connect(win._on_mcp_set_partition_route)
        bridge.optimize_partition_route_requested.connect(win._on_mcp_optimize_partition_route)
        bridge.delete_partition_requested.connect(win._on_mcp_delete_partition)
        bridge.update_layer_partitions_requested.connect(win._on_mcp_update_layer_partitions)
        bridge.undo_requested.connect(win._on_mcp_undo)
        bridge.redo_requested.connect(win._on_mcp_redo)
        bridge.set_project_properties_requested.connect(win._on_mcp_set_project_properties)
        bridge.get_stitch_plan_summary_requested.connect(win._on_mcp_get_stitch_plan_summary)
        bridge.export_embroidery_requested.connect(win._on_mcp_export_embroidery)
        bridge.render_stitch_preview_requested.connect(win._on_mcp_render_stitch_preview)

    @staticmethod
    def dispatch_future(
        future: Future,
        handler: Callable[[], dict[str, object] | None],
    ) -> None:
        """Runs a main-thread MCP handler and forwards its result or exception to ``future``."""
        try:
            result = handler()
            if result is not None and not future.done():
                future.set_result(result)
        except Exception as exc:  # noqa: BLE001
            # Cross-thread Future must receive any main-thread handler exception.
            if not future.done():
                future.set_exception(exc)

    def require_layer(self, layer_uuid: str) -> tuple[Layer | None, dict[str, object] | None]:
        """Returns the active ``Layer`` matching ``layer_uuid`` or an error payload."""
        state = self._window.state
        if state is None:
            return None, {"success": False, "error": "No project loaded"}
        layer = state.get_layer_for_uuid(layer_uuid)
        if layer is None:
            return None, {"success": False, "error": f"Layer {layer_uuid} not found"}
        return layer, None

    def require_partition(
        self, layer_uuid: str, partition_uuid: str
    ) -> tuple[Layer | None, Partition | None, dict[str, object] | None]:
        """Returns ``(layer, partition, None)`` or an error payload when missing."""
        layer, err = self.require_layer(layer_uuid)
        if err is not None or layer is None:
            return None, None, err
        partition = layer.partitions.get(partition_uuid)
        if partition is None:
            return (
                None,
                None,
                {
                    "success": False,
                    "error": f"Partition {partition_uuid} not found in layer {layer_uuid}",
                },
            )
        return layer, partition, None

    def get_project_info(self) -> dict[str, object]:
        """Returns summary metadata and layer descriptors for the active project."""
        state = self._window.state
        if state is None:
            return {"success": False, "error": "No project loaded"}
        layers = [
            {
                "uuid": layer.uuid,
                "name": layer.name,
                "type": "text" if isinstance(layer, TextLayer) else "image",
                "visible": layer.visible,
            }
            for layer in state.layers
        ]
        return {
            "success": True,
            "project_filename": state.project_filename,
            "hoop_size": state.hoop_size,
            "hoop_visible": state.hoop_visible,
            "hoop_color": state.hoop_color,
            "canvas_background_color": state.canvas_background_color,
            "partition_foreground_color": state.partition_foreground_color,
            "partition_background_color": state.partition_background_color,
            "zoom_factor": state.zoom_factor,
            "selected_layer_uuid": state.selected_layer_uuid,
            "thread_palette": state.thread_palette,
            "available_thread_palettes": [info.palette_id for info in list_thread_palettes()],
            "layers": layers,
        }

    def on_get_layer_details(self, layer_uuid: str, future: Future) -> None:
        """Handles ``get_layer_details`` MCP requests."""

        def run() -> dict[str, object]:
            layer, err = self.require_layer(layer_uuid)
            if err is not None or layer is None:
                return err or {"success": False, "error": "No project loaded"}
            partitions = [
                {"uuid": p_uuid, "name": partition.name, "color": partition.color}
                for p_uuid, partition in layer.partitions.items()
            ]
            res: dict[str, object] = {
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
            return res

        self.dispatch_future(future, run)

    def on_get_layer_image(self, layer_uuid: str, future: Future) -> None:
        """Handles ``get_layer_image`` MCP requests."""

        def run() -> dict[str, object]:
            layer, err = self.require_layer(layer_uuid)
            if err is not None or layer is None:
                return err or {"success": False, "error": "No project loaded"}
            return {
                "success": True,
                "image_base64": qimage_to_base64_string(layer.image, "PNG") or "",
                "width": layer.image.width(),
                "height": layer.image.height(),
            }

        self.dispatch_future(future, run)

    def on_get_partition_route(self, layer_uuid: str, partition_uuid: str, future: Future) -> None:
        """Handles ``get_partition_route`` MCP requests."""

        def run() -> dict[str, object]:
            _layer, partition, err = self.require_partition(layer_uuid, partition_uuid)
            if err is not None or partition is None:
                return err or {"success": False, "error": "No project loaded"}

            shapes: list[dict[str, object]] = []
            for shape in partition.route:
                if isinstance(shape, Rect):
                    shapes.append({"type": "rect", "x": shape.x, "y": shape.y})
                elif isinstance(shape, Path):
                    shapes.append(
                        {"type": "path", "points": [{"x": p.x, "y": p.y} for p in shape.path]}
                    )
            return {"success": True, "shapes": shapes}

        self.dispatch_future(future, run)

    def on_find_auto_path(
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
    ) -> None:
        """Handles ``find_auto_path`` MCP requests."""

        def run() -> dict[str, object]:
            layer, partition, err = self.require_partition(layer_uuid, partition_uuid)
            if err is not None or layer is None or partition is None:
                return err or {"success": False, "error": "No project loaded"}

            color_int = parse_partition_color_rgb(partition.color)
            if color_int < 0:
                return {"success": False, "error": "Partition has no valid color"}
            path_finder = PathFinder(layer.image)
            path_nodes = path_finder.find_shortest_pixel_path(
                color_int, (start_x, start_y), (end_x, end_y), use_weights=use_weights
            )
            if not path_nodes:
                return {"success": False, "error": "No path found"}

            trimmed = path_finder.remove_redundant_points_from_start_and_end_nodes(path_nodes)
            if simplify:
                points = path_finder.simplify_path_to_points(trimmed)
            else:
                points = [Point(n[0], n[1]) for n in trimmed]

            return {"success": True, "points": [{"x": p.x, "y": p.y} for p in points]}

        self.dispatch_future(future, run)

    @staticmethod
    def build_mcp_layer(
        args: dict[str, object],
    ) -> tuple[Layer | None, dict[str, object] | None]:
        """Validates arguments and constructs an ``ImageLayer`` or ``TextLayer`` for MCP."""
        filepath = args.get("filepath")
        text = args.get("text")
        crop_to_content = args.get("crop_to_content", False)
        if not isinstance(crop_to_content, bool):
            return None, {"success": False, "error": "crop_to_content must be a boolean"}

        if filepath is not None:
            if not isinstance(filepath, str) or not filepath.strip():
                return None, {"success": False, "error": "Invalid image file path"}
            if os.path.islink(filepath):
                return None, {
                    "success": False,
                    "error": f"Symlink image paths are not allowed: {filepath}",
                }
            if not os.path.isfile(filepath):
                return None, {"success": False, "error": f"Image file not found: {filepath}"}
            reader = QImageReader(filepath)
            declared_size = reader.size()
            if declared_size.isValid() and (
                declared_size.width() > MAX_MCP_IMAGE_DIM
                or declared_size.height() > MAX_MCP_IMAGE_DIM
            ):
                return None, {
                    "success": False,
                    "error": (
                        f"Image dimensions {declared_size.width()}x{declared_size.height()} "
                        f"exceed limit {MAX_MCP_IMAGE_DIM}x{MAX_MCP_IMAGE_DIM}"
                    ),
                }
            try:
                layer = ImageLayer(filepath)
            except ValueError:
                return None, {"success": False, "error": f"Failed to load image from {filepath}"}
            if layer.image.width() > MAX_MCP_IMAGE_DIM or layer.image.height() > MAX_MCP_IMAGE_DIM:
                return None, {
                    "success": False,
                    "error": (
                        f"Image dimensions {layer.image.width()}x{layer.image.height()} "
                        f"exceed limit {MAX_MCP_IMAGE_DIM}x{MAX_MCP_IMAGE_DIM}"
                    ),
                }
            if crop_to_content:
                layer.image = crop_image_to_content(layer.image)
            layer.name = os.path.basename(filepath) or "Image Layer"
            return layer, None

        if text is None:
            return None, {"success": False, "error": "Must provide either 'filepath' or 'text'"}

        if not isinstance(text, str) or not text:
            return None, {"success": False, "error": "text must be a non-empty string"}
        if len(text) > MAX_MCP_TEXT_LENGTH:
            return None, {
                "success": False,
                "error": f"text must be at most {MAX_MCP_TEXT_LENGTH} characters",
            }
        font_name = args.get("font_name") or ":/fonts/petscii-charset.bin"
        color_name = args.get("color_name") or "#000000"
        if not isinstance(font_name, str) or font_name not in ALLOWED_MCP_FONT_NAMES:
            allowed_fonts = ", ".join(sorted(ALLOWED_MCP_FONT_NAMES))
            return None, {"success": False, "error": f"font_name must be one of: {allowed_fonts}"}
        if not isinstance(color_name, str) or not QColor(color_name).isValid():
            return None, {"success": False, "error": f"Invalid color {color_name!r}"}
        try:
            return TextLayer(text, font_name, color_name), None
        except (OSError, TypeError, ValueError) as exc:
            return None, {"success": False, "error": str(exc)}

    def on_add_layer(self, args: dict, future: Future) -> None:
        """Handles ``add_layer`` MCP requests."""

        def run() -> dict[str, object] | None:
            target_state = self._window.state
            if target_state is None:
                return {"success": False, "error": "No project loaded"}

            layer, err = self.build_mcp_layer(args)
            if err is not None or layer is None:
                return err

            def on_added(layer_obj: Layer) -> None:
                if future.done():
                    return
                if self._window.state is not target_state:
                    future.set_result(
                        {
                            "success": False,
                            "error": "Active project changed before layer parsing completed",
                        }
                    )
                    return
                target_state.add_layer(layer_obj)
                future.set_result({"success": True, "layer_uuid": layer_obj.uuid})

            def on_parse_error(parse_err: str) -> None:
                if not future.done():
                    future.set_result(
                        {"success": False, "error": f"Failed to parse layer: {parse_err}"}
                    )

            def on_parse_cancelled() -> None:
                if not future.done():
                    future.set_result({"success": False, "error": "Layer parsing cancelled"})

            self._window._parse_layer_asynchronously(
                layer,
                QColor(target_state.canvas_background_color),
                on_added,
                error_callback=on_parse_error,
                target_state=target_state,
                cancel_callback=on_parse_cancelled,
            )
            return None

        self.dispatch_future(future, run)

    def on_delete_layer(self, layer_uuid: str, future: Future) -> None:
        """Handles ``delete_layer`` MCP requests."""

        def run() -> dict[str, object]:
            layer, err = self.require_layer(layer_uuid)
            state = self._window.state
            if err is not None or layer is None or state is None:
                return err or {"success": False, "error": "No project loaded"}
            state.delete_layer(layer)
            return {"success": True}

        self.dispatch_future(future, run)

    def on_duplicate_layer(self, layer_uuid: str, future: Future) -> None:
        """Handles ``duplicate_layer`` MCP requests."""

        def run() -> dict[str, object]:
            layer, err = self.require_layer(layer_uuid)
            state = self._window.state
            if err is not None or layer is None or state is None:
                return err or {"success": False, "error": "No project loaded"}
            state.duplicate_layer(layer)
            return {"success": True, "layer_uuid": state.selected_layer_uuid}

        self.dispatch_future(future, run)

    def on_fit_layer_to_hoop(self, layer_uuid: str, future: Future) -> None:
        """Handles ``fit_layer_to_hoop`` MCP requests."""

        def run() -> dict[str, object]:
            layer, err = self.require_layer(layer_uuid)
            state = self._window.state
            if err is not None or layer is None or state is None:
                return err or {"success": False, "error": "No project loaded"}
            state.fit_layer_to_hoop(layer)
            return {"success": True}

        self.dispatch_future(future, run)

    @staticmethod
    def validate_mcp_layer_properties(
        layer: Layer, props: dict[str, object]
    ) -> tuple[LayerProperties | None, str | None]:
        """Validates and merges partial MCP layer property updates onto a copy."""
        new_props = copy.deepcopy(layer.properties)

        if "position" in props:
            pos = props["position"]
            if (
                not isinstance(pos, (list, tuple))
                or len(pos) != 2
                or not all(
                    _is_finite_number(v) and MIN_MCP_POSITION_MM <= float(v) <= MAX_MCP_POSITION_MM
                    for v in pos
                )
            ):
                return None, "position must be a 2-tuple of finite numbers in [-5000.0, 5000.0]"
            new_props.position = (float(pos[0]), float(pos[1]))
        if "rotation" in props:
            rot = props["rotation"]
            if not is_strict_int(rot) or not (0 <= rot <= 360):
                return None, "rotation must be an integer in [0, 360]"
            new_props.rotation = int(rot)
        if "opacity" in props:
            opacity = props["opacity"]
            if not _is_finite_number(opacity) or not (0.0 <= float(opacity) <= 1.0):
                return None, "opacity must be a finite number in [0.0, 1.0]"
            new_props.opacity = float(opacity)
        if "visible" in props:
            vis = props["visible"]
            if not isinstance(vis, bool):
                return None, "visible must be a boolean"
            new_props.visible = vis
        if "name" in props:
            name = props["name"]
            if not isinstance(name, str):
                return None, "name must be a string"
            new_props.name = name
        if "pixel_size" in props:
            ps = props["pixel_size"]
            if (
                not isinstance(ps, (list, tuple))
                or len(ps) != 2
                or not all(
                    _is_finite_number(v)
                    and MIN_MCP_PIXEL_SIZE_MM <= float(v) <= MAX_MCP_PIXEL_SIZE_MM
                    for v in ps
                )
            ):
                return None, "pixel_size must be a 2-tuple of finite numbers in [0.1, 100.0]"
            new_props.pixel_size = (float(ps[0]), float(ps[1]))
        if "pixel_aspect_ratio_mode" in props:
            mode = props["pixel_aspect_ratio_mode"]
            if not isinstance(mode, str) or mode not in VALID_PIXEL_ASPECT_RATIO_MODES:
                allowed = ", ".join(sorted(VALID_PIXEL_ASPECT_RATIO_MODES))
                return None, f"pixel_aspect_ratio_mode must be one of: {allowed}"
            new_props.pixel_aspect_ratio_mode = mode

        return new_props, None

    def on_set_layer_properties(self, layer_uuid: str, props: dict, future: Future) -> None:
        """Handles ``set_layer_properties`` MCP requests."""

        def run() -> dict[str, object]:
            layer, err = self.require_layer(layer_uuid)
            state = self._window.state
            if err is not None or layer is None or state is None:
                return err or {"success": False, "error": "No project loaded"}
            new_props, error_msg = self.validate_mcp_layer_properties(layer, props)
            if error_msg is not None or new_props is None:
                return {"success": False, "error": error_msg or "Invalid properties"}
            state.set_layer_properties(layer, new_props)
            return {"success": True}

        self.dispatch_future(future, run)

    @staticmethod
    def parse_mcp_route_shapes(
        route_list: object,
    ) -> tuple[list[Rect | Path] | None, str | None]:
        """Parses and validates a serialized list of ``Rect`` and ``Path`` shapes."""
        if not isinstance(route_list, list):
            return None, "route must be a list"

        shapes: list[Rect | Path] = []
        for idx, shape_dict in enumerate(route_list):
            if not isinstance(shape_dict, dict):
                return None, f"Route item at index {idx} must be a dict"
            shape_type = shape_dict.get("type")
            if shape_type == "rect":
                rx = shape_dict.get("x")
                ry = shape_dict.get("y")
                if not (is_strict_int(rx) and is_strict_int(ry)):
                    return None, f"Rect at index {idx} must have integer 'x' and 'y' coordinates"
                shapes.append(Rect(int(rx), int(ry)))
            elif shape_type == "path":
                raw_points = shape_dict.get("points")
                if not isinstance(raw_points, list) or len(raw_points) < 1:
                    return None, f"Path at index {idx} must contain a non-empty 'points' list"
                points: list[Point] = []
                for pt_idx, pt in enumerate(raw_points):
                    if not isinstance(pt, dict):
                        return None, f"Path point {pt_idx} at index {idx} must be a dict"
                    px = pt.get("x")
                    py = pt.get("y")
                    if not (_is_finite_number(px) and _is_finite_number(py)):
                        error_msg = (
                            f"Path point {pt_idx} at index {idx} must have finite 'x' and 'y'"
                            " coordinates"
                        )
                        return None, error_msg
                    points.append(Point(float(px), float(py)))
                shapes.append(Path(points))
            else:
                return None, f"Unknown shape type: {shape_type}"
        return shapes, None

    def on_set_partition_route(
        self, layer_uuid: str, partition_uuid: str, route_list: list, future: Future
    ) -> None:
        """Handles ``set_partition_route`` MCP requests."""

        def run() -> dict[str, object]:
            layer, partition, err = self.require_partition(layer_uuid, partition_uuid)
            state = self._window.state
            if err is not None or layer is None or partition is None or state is None:
                return err or {"success": False, "error": "No project loaded"}
            shapes, error_msg = self.parse_mcp_route_shapes(route_list)
            if error_msg is not None or shapes is None:
                return {"success": False, "error": error_msg or "Invalid route"}
            state.update_partition_route(layer, partition, shapes)
            return {"success": True}

        self.dispatch_future(future, run)

    def on_optimize_partition_route(
        self,
        layer_uuid: str,
        partition_uuid: str,
        use_covered_colors: bool,
        allow_foreign_bridges: bool,
        future: Future,
    ) -> None:
        """Optimizes a partition's stitch route via ``PathFinder.optimize_route``."""

        def run() -> dict[str, object]:
            layer, partition, err = self.require_partition(layer_uuid, partition_uuid)
            state = self._window.state
            if err is not None or layer is None or partition is None or state is None:
                return err or {"success": False, "error": "No project loaded"}
            if not isinstance(use_covered_colors, bool):
                return {"success": False, "error": "use_covered_colors must be a boolean"}
            if not isinstance(allow_foreign_bridges, bool):
                return {"success": False, "error": "allow_foreign_bridges must be a boolean"}

            rects = [shape for shape in partition.route if isinstance(shape, Rect)]
            if not rects:
                return {
                    "success": True,
                    "changed": False,
                    "rect_count": 0,
                    "path_count": sum(isinstance(s, Path) for s in partition.route),
                    "shape_count": len(partition.route),
                    "covered_colors_count": 0,
                }

            color_int = parse_partition_color_rgb(partition.color)
            covered_colors = (
                compute_covered_colors(layer, partition_uuid, partition)
                if use_covered_colors
                else frozenset()
            )
            optimized = PathFinder(layer.image).optimize_route(
                color_int,
                rects,
                covered_colors=covered_colors,
                allow_foreign_bridges=allow_foreign_bridges,
            )

            changed = optimized != list(partition.route)
            if changed:
                state.update_partition_route(layer, partition, optimized)

            return {
                "success": True,
                "changed": changed,
                "rect_count": sum(isinstance(s, Rect) for s in optimized),
                "path_count": sum(isinstance(s, Path) for s in optimized),
                "shape_count": len(optimized),
                "covered_colors_count": len(covered_colors),
            }

        self.dispatch_future(future, run)

    def on_delete_partition(self, layer_uuid: str, partition_uuid: str, future: Future) -> None:
        """Handles ``delete_partition`` MCP requests."""

        def run() -> dict[str, object]:
            layer, partition, err = self.require_partition(layer_uuid, partition_uuid)
            state = self._window.state
            if err is not None or layer is None or partition is None or state is None:
                return err or {"success": False, "error": "No project loaded"}
            state.delete_partition(layer, partition)
            return {"success": True}

        self.dispatch_future(future, run)

    def on_update_layer_partitions(
        self, layer_uuid: str, partition_uuids: list, future: Future
    ) -> None:
        """Handles ``update_layer_partitions`` MCP reorder requests."""

        def run() -> dict[str, object]:
            layer, err = self.require_layer(layer_uuid)
            state = self._window.state
            if err is not None or layer is None or state is None:
                return err or {"success": False, "error": "No project loaded"}
            new_partitions: dict[str, Partition] = {}
            for p_uuid in partition_uuids:
                if p_uuid not in layer.partitions:
                    return {"success": False, "error": f"Partition {p_uuid} not found in layer"}
                new_partitions[p_uuid] = layer.partitions[p_uuid]
            state.update_layer_partitions(layer, new_partitions)
            return {"success": True}

        self.dispatch_future(future, run)

    def undo(self) -> dict[str, object]:
        """Undoes one command on the active document stack."""
        state = self._window.state
        if state is None:
            return {"success": False, "error": "No project loaded"}
        state.undo_stack.undo()
        return {"success": True}

    def redo(self) -> dict[str, object]:
        """Redoes one command on the active document stack."""
        state = self._window.state
        if state is None:
            return {"success": False, "error": "No project loaded"}
        state.undo_stack.redo()
        return {"success": True}

    @staticmethod
    def validate_mcp_project_properties(
        props: dict[str, object],
    ) -> tuple[dict[str, object] | None, str | None]:
        """Validates partial MCP project property updates."""
        validated: dict[str, object] = {}
        if "hoop_size" in props:
            hs = props["hoop_size"]
            if (
                not isinstance(hs, (list, tuple))
                or len(hs) != 2
                or not all(_is_finite_number(v) and 0.1 <= float(v) <= 100.0 for v in hs)
            ):
                return None, "hoop_size must be a 2-tuple of finite numbers in [0.1, 100.0]"
            validated["hoop_size"] = (float(hs[0]), float(hs[1]))
        if "hoop_visible" in props:
            hv = props["hoop_visible"]
            if not isinstance(hv, bool):
                return None, "hoop_visible must be a boolean"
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
                    return None, f"{color_key} must be a valid color string"
                validated[color_key] = cval
        if "zoom_factor" in props:
            zf = props["zoom_factor"]
            if not _is_finite_number(zf) or not (0.05 <= float(zf) <= 64.0):
                return None, "zoom_factor must be a finite number in [0.05, 64.0]"
            validated["zoom_factor"] = float(zf)
        if "thread_palette" in props:
            tp = props["thread_palette"]
            if not isinstance(tp, str) or not has_thread_palette(tp):
                available = ", ".join(info.palette_id for info in list_thread_palettes())
                return None, f"Unknown thread_palette {tp!r}; available palettes: {available}"
            validated["thread_palette"] = tp
        return validated, None

    def on_set_project_properties(self, props: dict, future: Future) -> None:
        """Handles ``set_project_properties`` MCP requests."""

        def run() -> dict[str, object]:
            state = self._window.state
            if state is None:
                return {"success": False, "error": "No project loaded"}
            validated, error_msg = self.validate_mcp_project_properties(props)
            if error_msg is not None or validated is None:
                return {"success": False, "error": error_msg or "Invalid properties"}

            for key, value in validated.items():
                setattr(state, key, value)
            return {"success": True}

        self.dispatch_future(future, run)

    def on_set_layer_embroidery_params(self, layer_uuid: str, params: dict, future: Future) -> None:
        """Validates and applies an MCP embroidery parameter update onto the undo stack."""

        def run() -> dict[str, object]:
            layer, err = self.require_layer(layer_uuid)
            state = self._window.state
            if err is not None or layer is None or state is None:
                return err or {"success": False, "error": "No project loaded"}
            try:
                updated = validate_embroidery_param_updates(layer.embroidery_params, params)
            except ValueError as exc:
                return {"success": False, "error": str(exc)}

            state.set_layer_embroidery_params(layer, updated)
            return {"success": True, "embroidery_params": asdict(layer.embroidery_params)}

        self.dispatch_future(future, run)

    def get_stitch_plan_summary(self) -> dict[str, object]:
        """Flushes digitization and returns stitch statistics, warnings, and color blocks."""
        doc = self._window.active_document
        state = self._window.state
        if state is None or doc is None:
            return {"success": False, "error": "No project loaded"}

        plan = self._window._flush_active_stitch_plan()
        if plan is None:
            return {"success": False, "error": "No project loaded"}
        stats = plan.compute_stats()
        coalesced = plan.coalesced_export_blocks()
        warnings = collect_stitch_plan_warnings(plan, stats=stats, hoop_size_mm=plan.hoop_size_mm)
        blocks = [
            {
                "index": idx,
                "color_hex": blk.color_hex,
                "thread_name": blk.thread.name,
                "thread_brand": blk.thread.brand,
                "thread_catalog_number": blk.thread.catalog_number,
                "thread_chart": blk.thread.chart,
                "stitch_count": blk.needle_stitch_count,
            }
            for idx, blk in enumerate(coalesced)
        ]
        return {
            "success": True,
            "thread_palette": state.thread_palette,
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

    def on_export_embroidery(
        self,
        filepath: str,
        origin_mode: str,
        snap_to_pec: bool,
        future: Future,
        thread_palette: object = None,
    ) -> None:
        """Validates MCP export arguments, flushes digitization, and writes a stitch file."""

        def run() -> dict[str, object]:
            doc = self._window.active_document
            state = self._window.state
            if state is None or doc is None:
                return {"success": False, "error": "No project loaded"}
            if not isinstance(filepath, str):
                return {"success": False, "error": "Invalid export file path"}
            try:
                _, ext = _validate_output_path(filepath)
            except EmbroideryExportError as exc:
                return {"success": False, "error": str(exc)}

            if not isinstance(origin_mode, str) or origin_mode not in VALID_ORIGIN_MODES:
                return {
                    "success": False,
                    "error": (
                        f"Invalid origin_mode {origin_mode!r}; expected 'design_center' or "
                        "'hoop_center'"
                    ),
                }
            if not isinstance(snap_to_pec, bool):
                return {"success": False, "error": "snap_to_pec must be a boolean"}
            if thread_palette is not None:
                if not isinstance(thread_palette, str) or not has_thread_palette(thread_palette):
                    available = ", ".join(info.palette_id for info in list_thread_palettes())
                    return {
                        "success": False,
                        "error": (
                            f"Unknown thread_palette {thread_palette!r}; "
                            f"available palettes: {available}"
                        ),
                    }
                effective_palette = thread_palette
            else:
                effective_palette = resolve_thread_palette_id(state.thread_palette)

            plan = self._window._flush_active_stitch_plan()
            if plan is None:
                return {"success": False, "error": "No project loaded"}

            abs_path = os.path.abspath(filepath)
            try:
                state.export_to_embroidery(
                    abs_path,
                    stitch_plan=plan,
                    origin_mode=origin_mode,
                    snap_to_pec=snap_to_pec,
                    remember_settings=False,
                    thread_palette=effective_palette,
                )
            except (EmbroideryExportError, OSError, ValueError) as exc:
                return {"success": False, "error": str(exc)}

            resolved_plan = EmbroideryExporter().resolve_export_plan(
                plan,
                snap_to_pec=snap_to_pec,
                thread_palette=effective_palette,
            )
            stats = resolved_plan.compute_stats()
            warnings = collect_stitch_plan_warnings(
                resolved_plan,
                stats=stats,
                hoop_size_mm=resolved_plan.hoop_size_mm,
            )
            return {
                "success": True,
                "filepath": abs_path,
                "format": ext,
                "origin_mode": origin_mode,
                "snap_to_pec": snap_to_pec,
                "thread_palette": effective_palette,
                "total_stitches": stats.total_stitches,
                "color_changes": stats.color_changes,
                "exceeds_hoop": stats.exceeds_hoop,
                "warnings": warnings,
            }

        self.dispatch_future(future, run)

    def on_render_stitch_preview(
        self, view_mode: str, max_stitches: object, show_hoop: bool, future: Future
    ) -> None:
        """Renders the active project in the requested view mode to a Base64 PNG."""

        def run() -> dict[str, object]:
            doc = self._window.active_document
            state = self._window.state
            if state is None or doc is None:
                return {"success": False, "error": "No project loaded"}

            mode_map = {
                "pixel": ViewMode.PIXEL,
                "realistic": ViewMode.REALISTIC_STITCH,
                "technical": ViewMode.TECHNICAL_STITCH,
            }
            if not isinstance(view_mode, str) or view_mode not in mode_map:
                return {
                    "success": False,
                    "error": "view_mode must be one of 'pixel', 'realistic', 'technical'",
                }
            if max_stitches is not None and (not is_strict_int(max_stitches) or max_stitches < 0):
                return {"success": False, "error": "max_stitches must be None or an integer >= 0"}
            if not isinstance(show_hoop, bool):
                return {"success": False, "error": "show_hoop must be a boolean"}

            target_mode = mode_map[view_mode]
            # Flush background stitch computation synchronously before offscreen render
            # because MCP image captures cannot wait for a deferred canvas repaint.
            if target_mode != ViewMode.PIXEL:
                self._window._flush_active_stitch_plan()

            qimage = doc.canvas.render_stitch_preview_qimage(
                target_mode,
                max_stitches=max_stitches,
                show_hoop=show_hoop,
            )
            if qimage is None or qimage.isNull():
                return {"success": False, "error": "Failed to render preview image"}

            return {
                "success": True,
                "view_mode": view_mode,
                "max_stitches": max_stitches,
                "width": qimage.width(),
                "height": qimage.height(),
                "image_base64": qimage_to_base64_string(qimage, "PNG") or "",
            }

        self.dispatch_future(future, run)
