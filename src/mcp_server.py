# Pixem MCP Server
# Copyright 2026 - Ricardo Quesada

import asyncio
import json
import logging
from concurrent.futures import Future
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import WithJsonSchema
from PySide6.QtCore import QObject, QThread, Signal

logger = logging.getLogger(__name__)

# Constrain JSON schema to numbers/integers + null so FastMCP does not advertise
# boolean inputs, while keeping runtime coercion permissive enough for handlers
# to reject explicit True/False payloads with structured errors.
_OptFloat = Annotated[Any, WithJsonSchema({"anyOf": [{"type": "number"}, {"type": "null"}]})]
_OptInt = Annotated[Any, WithJsonSchema({"anyOf": [{"type": "integer"}, {"type": "null"}]})]


class McpBridge(QObject):
    # Signals to request actions on the main thread
    get_project_info_requested = Signal(Future)
    get_layer_details_requested = Signal(str, Future)
    get_layer_image_requested = Signal(str, Future)
    get_partition_route_requested = Signal(str, str, Future)
    find_auto_path_requested = Signal(str, str, int, int, int, int, bool, bool, Future)
    add_layer_requested = Signal(dict, Future)
    delete_layer_requested = Signal(str, Future)
    duplicate_layer_requested = Signal(str, Future)
    fit_layer_to_hoop_requested = Signal(str, Future)
    set_layer_properties_requested = Signal(str, dict, Future)
    set_layer_embroidery_params_requested = Signal(str, dict, Future)
    set_partition_route_requested = Signal(str, str, list, Future)
    delete_partition_requested = Signal(str, str, Future)
    update_layer_partitions_requested = Signal(str, list, Future)
    undo_requested = Signal(Future)
    redo_requested = Signal(Future)
    set_project_properties_requested = Signal(dict, Future)
    get_stitch_plan_summary_requested = Signal(Future)
    export_embroidery_requested = Signal(str, str, bool, Future)
    render_stitch_preview_requested = Signal(str, object, bool, Future)

    def __init__(self):
        super().__init__()

    async def _call_main_thread(self, signal: Signal, *args) -> any:
        future = Future()
        # Emit the signal. Qt will queue this connection across threads safely.
        signal.emit(*args, future)
        # Wait for the main thread to set the result
        return await asyncio.wrap_future(future)


class McpServerThread(QThread):
    def __init__(self, bridge: McpBridge, port: int = 8123):
        super().__init__()
        self.bridge = bridge
        self.port = port
        # Explicitly restrict MCP HTTP binding to localhost only.
        self.mcp = FastMCP("Pixem", host="127.0.0.1", port=self.port)
        self._setup_tools()

    def _setup_tools(self):
        @self.mcp.tool()
        async def pixem_get_project_info() -> str:
            """Get general project status, hoop size, and list of layers."""
            try:
                res = await self.bridge._call_main_thread(self.bridge.get_project_info_requested)
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_get_layer_details(layer_uuid: str) -> str:
            """Get detailed properties and partitions of a specific layer.

            Args:
                layer_uuid: The unique identifier (UUID) of the layer.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.get_layer_details_requested, layer_uuid
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_get_layer_image(layer_uuid: str) -> str:
            """Get the layer's image as a Base64-encoded PNG string.

            Args:
                layer_uuid: The unique identifier (UUID) of the layer.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.get_layer_image_requested, layer_uuid
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_get_partition_route(layer_uuid: str, partition_uuid: str) -> str:
            """Get the current route (ordered list of shapes) for a specific partition.

            Args:
                layer_uuid: The unique identifier (UUID) of the layer containing the partition.
                partition_uuid: The unique identifier (UUID) of the partition.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.get_partition_route_requested, layer_uuid, partition_uuid
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_find_auto_path(
            layer_uuid: str,
            partition_uuid: str,
            start_x: int,
            start_y: int,
            end_x: int,
            end_y: int,
            use_weights: bool = True,
            simplify: bool = True,
        ) -> str:
            """Find an optimal stitching path (sequence of points) between two pixels in a layer.

            This uses Pixem's internal pathfinding algorithm (which considers color distances to find
            the best path) and returns a list of points.

            Args:
                layer_uuid: The unique identifier (UUID) of the layer.
                partition_uuid: The unique identifier (UUID) of the partition.
                start_x: X coordinate of the start pixel.
                start_y: Y coordinate of the start pixel.
                end_x: X coordinate of the end pixel.
                end_y: Y coordinate of the end pixel.
                use_weights: If True, uses color distances as weights to find the best path.
                             If False, finds the path with the fewest segments.
                simplify: If True, simplifies the path by keeping only corner points (collinear reduction).
                          If False, returns all intermediate pixel vertices.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.find_auto_path_requested,
                    layer_uuid,
                    partition_uuid,
                    start_x,
                    start_y,
                    end_x,
                    end_y,
                    use_weights,
                    simplify,
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_add_layer(
            filepath: str | None = None,
            text: str | None = None,
            font_name: str | None = None,
            color_name: str | None = None,
        ) -> str:
            """Add a new image or text layer. Provide filepath for image layer, or text/font_name/color_name for text layer.

            Args:
                filepath: Path to the image file (for image layers).
                text: Text content (for text layers).
                font_name: Name or resource path of the font to use (for text layers,
                    defaults to ':/fonts/petscii-charset.bin').
                color_name: Hex color code, e.g., '#RRGGBB' (for text layers, defaults to black '#000000').
            """
            try:
                args = {
                    "filepath": filepath,
                    "text": text,
                    "font_name": font_name,
                    "color_name": color_name,
                }
                res = await self.bridge._call_main_thread(self.bridge.add_layer_requested, args)
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_delete_layer(layer_uuid: str) -> str:
            """Delete an existing layer.

            Args:
                layer_uuid: The unique identifier (UUID) of the layer to delete.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.delete_layer_requested, layer_uuid
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_duplicate_layer(layer_uuid: str) -> str:
            """Duplicate an existing layer.

            Args:
                layer_uuid: The unique identifier (UUID) of the layer to duplicate.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.duplicate_layer_requested, layer_uuid
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_fit_layer_to_hoop(layer_uuid: str) -> str:
            """Fit a layer to the hoop size.

            Args:
                layer_uuid: The unique identifier (UUID) of the layer.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.fit_layer_to_hoop_requested, layer_uuid
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_set_layer_properties(
            layer_uuid: str,
            position_x: _OptFloat = None,
            position_y: _OptFloat = None,
            rotation: _OptInt = None,
            opacity: _OptFloat = None,
            visible: bool | None = None,
            name: str | None = None,
            pixel_size_x: _OptFloat = None,
            pixel_size_y: _OptFloat = None,
            pixel_aspect_ratio_mode: str | None = None,
        ) -> str:
            """Update properties of a layer.

            Args:
                layer_uuid: The unique identifier (UUID) of the layer to update.
                position_x: New X position in millimeters.
                position_y: New Y position in millimeters.
                rotation: New rotation angle in degrees (0 to 359).
                opacity: New opacity value (0.0 for transparent to 1.0 for opaque).
                visible: New visibility state.
                name: New name of the layer.
                pixel_size_x: New pixel width in millimeters.
                pixel_size_y: New pixel height in millimeters.
                pixel_aspect_ratio_mode: Pixel aspect ratio mode (``'Square'``,
                    ``'VGA / NTSC'``, ``'PAL-N'``, or ``'Freeform'``).
            """
            try:
                if (position_x is None) != (position_y is None):
                    return json.dumps(
                        {
                            "success": False,
                            "error": "Both position_x and position_y must be provided together",
                        }
                    )
                if (pixel_size_x is None) != (pixel_size_y is None):
                    return json.dumps(
                        {
                            "success": False,
                            "error": "Both pixel_size_x and pixel_size_y must be provided together",
                        }
                    )

                props = {}
                if position_x is not None and position_y is not None:
                    props["position"] = (position_x, position_y)
                if rotation is not None:
                    props["rotation"] = rotation
                if opacity is not None:
                    props["opacity"] = opacity
                if visible is not None:
                    props["visible"] = visible
                if name is not None:
                    props["name"] = name
                if pixel_size_x is not None and pixel_size_y is not None:
                    props["pixel_size"] = (pixel_size_x, pixel_size_y)
                if pixel_aspect_ratio_mode is not None:
                    props["pixel_aspect_ratio_mode"] = pixel_aspect_ratio_mode

                res = await self.bridge._call_main_thread(
                    self.bridge.set_layer_properties_requested, layer_uuid, props
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_set_partition_route(
            layer_uuid: str, partition_uuid: str, route_json: str
        ) -> str:
            """Replace the entire route (list of shapes) of a partition.

            Args:
                layer_uuid: The unique identifier (UUID) of the layer containing the partition.
                partition_uuid: The unique identifier (UUID) of the partition.
                route_json: A JSON string representing a list of shapes. Each shape should have a 'type' ('rect' or 'path').
                           Example: '[{"type": "rect", "x": 10, "y": 12}, {"type": "path", "points": [{"x": 0, "y": 0}, {"x": 5, "y": 5}]}]'
            """
            try:
                route = json.loads(route_json)
                if not isinstance(route, list):
                    return json.dumps(
                        {"success": False, "error": "route_json must decode to a list"}
                    )
                res = await self.bridge._call_main_thread(
                    self.bridge.set_partition_route_requested, layer_uuid, partition_uuid, route
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_delete_partition(layer_uuid: str, partition_uuid: str) -> str:
            """Delete a partition from a layer.

            Args:
                layer_uuid: The unique identifier (UUID) of the layer containing the partition.
                partition_uuid: The unique identifier (UUID) of the partition to delete.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.delete_partition_requested, layer_uuid, partition_uuid
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_update_layer_partitions(layer_uuid: str, partition_uuids: list[str]) -> str:
            """Reorder or update the partitions of a layer.

            Args:
                layer_uuid: The unique identifier (UUID) of the layer.
                partition_uuids: An ordered list of partition UUIDs representing the new sequence.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.update_layer_partitions_requested, layer_uuid, partition_uuids
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_undo() -> str:
            """Undo the last action on the main undo stack."""
            try:
                res = await self.bridge._call_main_thread(self.bridge.undo_requested)
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_redo() -> str:
            """Redo the last undone action on the main undo stack."""
            try:
                res = await self.bridge._call_main_thread(self.bridge.redo_requested)
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_set_project_properties(
            hoop_size_x: _OptFloat = None,
            hoop_size_y: _OptFloat = None,
            hoop_visible: bool | None = None,
            hoop_color: str | None = None,
            canvas_background_color: str | None = None,
            partition_foreground_color: str | None = None,
            partition_background_color: str | None = None,
            zoom_factor: _OptFloat = None,
        ) -> str:
            """Set project-wide properties.

            Args:
                hoop_size_x: New hoop width in inches.
                hoop_size_y: New hoop height in inches.
                hoop_visible: Whether the embroidery hoop should be visible.
                hoop_color: Hex color code for the hoop boundary.
                canvas_background_color: Hex color code for the main canvas background.
                partition_foreground_color: Hex color code for the partition foreground color.
                partition_background_color: Hex color code for the partition background color.
                zoom_factor: New canvas zoom factor (e.g. 1.0 for 100%).
            """
            try:
                if (hoop_size_x is None) != (hoop_size_y is None):
                    return json.dumps(
                        {
                            "success": False,
                            "error": "Both hoop_size_x and hoop_size_y must be provided together",
                        }
                    )

                props = {}
                if hoop_size_x is not None and hoop_size_y is not None:
                    props["hoop_size"] = (hoop_size_x, hoop_size_y)
                if hoop_visible is not None:
                    props["hoop_visible"] = hoop_visible
                if hoop_color is not None:
                    props["hoop_color"] = hoop_color
                if canvas_background_color is not None:
                    props["canvas_background_color"] = canvas_background_color
                if partition_foreground_color is not None:
                    props["partition_foreground_color"] = partition_foreground_color
                if partition_background_color is not None:
                    props["partition_background_color"] = partition_background_color
                if zoom_factor is not None:
                    props["zoom_factor"] = zoom_factor

                res = await self.bridge._call_main_thread(
                    self.bridge.set_project_properties_requested, props
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_set_layer_embroidery_params(
            layer_uuid: str,
            pull_compensation_mm: _OptFloat = None,
            max_stitch_length_mm: _OptFloat = None,
            fill_method: str | None = None,
            odd_pixel_angle_degrees: _OptInt = None,
            even_pixel_angle_degrees: _OptInt = None,
            min_jump_stitch_length_mm: _OptFloat = None,
            fill_underlay: bool | None = None,
            row_spacing_mm: _OptFloat = None,
            cross_stitch_passes: _OptInt = None,
            params: dict[str, Any] | None = None,
        ) -> str:
            """Update embroidery digitization parameters for a layer with undo support.

            Args:
                layer_uuid: Unique identifier (UUID) of the target layer.
                pull_compensation_mm: Pull compensation expansion in millimetres (``0..5``).
                max_stitch_length_mm: Maximum stitch step in millimetres (``0.2..2000``).
                fill_method: Fill mode (``auto_fill``, ``legacy_fill``, ``contour_fill``,
                    ``circular_fill``, or ``cross_stitch``).
                odd_pixel_angle_degrees: Odd checkerboard pixel scanline angle (``0..360``).
                even_pixel_angle_degrees: Even checkerboard pixel scanline angle (``0..360``).
                min_jump_stitch_length_mm: Band 2 / Band 3 trim threshold in mm (``0..2000``).
                fill_underlay: Whether perpendicular underlay runs under scanline fills.
                row_spacing_mm: Row or ring spacing in millimetres (``0.15..2.0``).
                cross_stitch_passes: Passes per diagonal in ``cross_stitch`` mode (``1`` or ``2``).
                params: Optional parameter dictionary merged before explicit arguments.
            """
            try:
                payload: dict[str, Any] = {}
                if params is not None:
                    if not isinstance(params, dict):
                        return json.dumps({"success": False, "error": "params must be an object"})
                    payload.update(params)

                explicit_fields = {
                    "pull_compensation_mm": pull_compensation_mm,
                    "max_stitch_length_mm": max_stitch_length_mm,
                    "fill_method": fill_method,
                    "odd_pixel_angle_degrees": odd_pixel_angle_degrees,
                    "even_pixel_angle_degrees": even_pixel_angle_degrees,
                    "min_jump_stitch_length_mm": min_jump_stitch_length_mm,
                    "fill_underlay": fill_underlay,
                    "row_spacing_mm": row_spacing_mm,
                    "cross_stitch_passes": cross_stitch_passes,
                }
                for key, val in explicit_fields.items():
                    if val is not None:
                        payload[key] = val

                res = await self.bridge._call_main_thread(
                    self.bridge.set_layer_embroidery_params_requested,
                    layer_uuid,
                    payload,
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_get_stitch_plan_summary() -> str:
            """Flush stitch planning and return stats, warnings, and coalesced color blocks.

            Returns:
                JSON payload with stitch counts, trims, jumps, duration, bounds,
                hoop status, warnings, and coalesced color-block summaries.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.get_stitch_plan_summary_requested
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_export_embroidery(
            filepath: str,
            origin_mode: str = "design_center",
            snap_to_pec: bool = False,
        ) -> str:
            """Headlessly export the active document's stitch plan to an embroidery file.

            Args:
                filepath: Destination file path whose extension selects the format
                    (``.pes``, ``.dst``, ``.exp``, ``.jef``, ``.vp3``, ``.pec``,
                    ``.xxx``, ``.u01``, or ``.csv``).
                origin_mode: Coordinate origin (``"design_center"`` or ``"hoop_center"``).
                snap_to_pec: If True, quantize thread colors to the Brother PEC palette.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.export_embroidery_requested,
                    filepath,
                    origin_mode,
                    snap_to_pec,
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

        @self.mcp.tool()
        async def pixem_render_stitch_preview(
            view_mode: str = "realistic",
            max_stitches: _OptInt = None,
            show_hoop: bool = False,
        ) -> str:
            """Statelessly render the active document in pixel or stitch view as PNG Base64.

            Args:
                view_mode: Target render mode (``"pixel"``, ``"realistic"``, or ``"technical"``).
                max_stitches: Optional non-negative stitch limit for partial playback preview.
                show_hoop: Whether to render the hoop boundary overlay.
            """
            try:
                res = await self.bridge._call_main_thread(
                    self.bridge.render_stitch_preview_requested,
                    view_mode,
                    max_stitches,
                    show_hoop,
                )
                return json.dumps(res)
            except Exception as e:  # noqa: BLE001
                return json.dumps({"success": False, "error": str(e)})

    def run(self):
        logger.info(f"Starting MCP Server on port {self.port} using Streamable HTTP...")
        self.mcp.run(transport="streamable-http")
