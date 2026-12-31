# Pixem MCP Server
# Copyright 2026 - Ricardo Quesada

"""Localhost Streamable HTTP MCP server and Qt main-thread dispatch bridge."""

import asyncio
import datetime
import inspect
import json
import logging
import threading
import time
from collections.abc import Mapping
from concurrent.futures import Future
from typing import Annotated, Any, override

from mcp.server.fastmcp import FastMCP
from pydantic import WithJsonSchema
from PySide6.QtCore import QObject, QThread, Signal

from mcp_status_widget import McpCallRecord

logger = logging.getLogger(__name__)

# Constrain JSON schema to numbers/integers + null so FastMCP does not advertise
# boolean inputs, while keeping runtime coercion permissive enough for handlers
# to reject explicit True/False payloads with structured errors.
_OptFloat = Annotated[Any, WithJsonSchema({"anyOf": [{"type": "number"}, {"type": "null"}]})]
_OptInt = Annotated[Any, WithJsonSchema({"anyOf": [{"type": "integer"}, {"type": "null"}]})]


class McpBridge(QObject):
    """Thread-safe Qt signal bridge from the MCP asyncio loop to the GUI thread."""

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
    optimize_partition_route_requested = Signal(str, str, bool, bool, Future)
    delete_partition_requested = Signal(str, str, Future)
    update_layer_partitions_requested = Signal(str, list, Future)
    undo_requested = Signal(Future)
    redo_requested = Signal(Future)
    set_project_properties_requested = Signal(dict, Future)
    get_stitch_plan_summary_requested = Signal(Future)
    export_embroidery_requested = Signal(str, str, bool, object, Future)
    render_stitch_preview_requested = Signal(str, object, bool, Future)

    def __init__(self):
        """Initializes the instance."""
        super().__init__()
        self._pending_lock = threading.Lock()
        self._pending_futures: set[Future[object]] = set()
        self._shutting_down = False

    def cancel_pending(self) -> None:
        """Cancels all in-flight futures and rejects new dispatches during shutdown."""
        with self._pending_lock:
            self._shutting_down = True
            pending = list(self._pending_futures)
            self._pending_futures.clear()
        for future in pending:
            if not future.done():
                future.set_exception(RuntimeError("MCP server is shutting down"))

    def reset(self) -> None:
        """Clears the shutting-down flag before starting the server thread."""
        with self._pending_lock:
            self._shutting_down = False

    async def call_main_thread(
        self,
        signal: Signal,
        *args: object,
        timeout_s: float = 30.0,
    ) -> object:
        """Dispatches a request signal to the Qt main thread and awaits its Future.

        Args:
            signal: Bridge Qt ``Signal`` whose final argument is a ``Future``.
            *args: Positional arguments forwarded before the ``Future``.
            timeout_s: Maximum seconds to wait before aborting a stalled call.

        Returns:
            Result value resolved on ``future`` by the main-thread slot.
        """
        future: Future[object] = Future()
        with self._pending_lock:
            if self._shutting_down:
                raise RuntimeError("MCP server is shutting down")
            self._pending_futures.add(future)
        try:
            signal.emit(*args, future)
            return await asyncio.wait_for(asyncio.wrap_future(future), timeout=timeout_s)
        finally:
            with self._pending_lock:
                self._pending_futures.discard(future)


class McpServerThread(QThread):
    """Background ``QThread`` hosting Pixem's FastMCP Streamable HTTP server."""

    server_error = Signal(str)
    server_started = Signal(int)
    server_stopped = Signal()
    tool_called = Signal(object)  # emits McpCallRecord

    def __init__(self, bridge: McpBridge, port: int = 8123):
        """Initializes the instance and registers all Pixem MCP tools.

        Args:
            bridge: Signal bridge connected to ``MainWindow`` handlers.
            port: Localhost TCP port to listen on.
        """
        super().__init__()
        self.bridge = bridge
        self.port = port
        self._server_lock = threading.Lock()
        self._uvicorn_server: Any | None = None
        self._stop_requested = threading.Event()
        # Explicitly restrict MCP HTTP binding to localhost only.
        self.mcp = FastMCP("Pixem", host="127.0.0.1", port=self.port)
        self._setup_tools()

    async def _invoke_bridge(
        self,
        signal: Signal,
        *args: object,
        tool_name: str = "",
    ) -> str:
        """Calls a main-thread bridge signal, logs telemetry, and serializes JSON."""
        t0 = time.perf_counter()
        resolved_name = tool_name
        if not resolved_name:
            caller_frame = inspect.currentframe()
            if caller_frame is not None and caller_frame.f_back is not None:
                resolved_name = caller_frame.f_back.f_code.co_name.lstrip("_")
        if not resolved_name:
            resolved_name = "mcp_tool"
        args_preview = ""
        if args:
            try:
                raw_preview = json.dumps(args, default=str)
            except TypeError:
                raw_preview = str(args)
            args_preview = raw_preview[:240] + ("…" if len(raw_preview) > 240 else "")

        try:
            result = await self.bridge.call_main_thread(signal, *args)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            ok = not (isinstance(result, Mapping) and result.get("success") is False)
            err_text = (
                str(result.get("error", "")) if not ok and isinstance(result, Mapping) else ""
            )
            self.tool_called.emit(
                McpCallRecord(
                    timestamp_str=datetime.datetime.now().strftime("%H:%M:%S"),
                    tool_name=resolved_name,
                    args_preview=args_preview,
                    elapsed_ms=elapsed_ms,
                    success=ok,
                    error_text=err_text,
                )
            )
            return json.dumps(result)
        except Exception as exc:  # noqa: BLE001
            # MCP boundary catch so tool failures always return structured JSON errors.
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.tool_called.emit(
                McpCallRecord(
                    timestamp_str=datetime.datetime.now().strftime("%H:%M:%S"),
                    tool_name=resolved_name,
                    args_preview=args_preview,
                    elapsed_ms=elapsed_ms,
                    success=False,
                    error_text=str(exc),
                )
            )
            return json.dumps({"success": False, "error": str(exc)})

    def _setup_tools(self) -> None:
        """Registers bound Pixem tool methods on ``self.mcp``."""
        tools = (
            ("pixem_get_project_info", self._pixem_get_project_info),
            ("pixem_get_layer_details", self._pixem_get_layer_details),
            ("pixem_get_layer_image", self._pixem_get_layer_image),
            ("pixem_get_partition_route", self._pixem_get_partition_route),
            ("pixem_find_auto_path", self._pixem_find_auto_path),
            ("pixem_add_layer", self._pixem_add_layer),
            ("pixem_delete_layer", self._pixem_delete_layer),
            ("pixem_duplicate_layer", self._pixem_duplicate_layer),
            ("pixem_fit_layer_to_hoop", self._pixem_fit_layer_to_hoop),
            ("pixem_set_layer_properties", self._pixem_set_layer_properties),
            ("pixem_set_partition_route", self._pixem_set_partition_route),
            ("pixem_optimize_partition_route", self._pixem_optimize_partition_route),
            ("pixem_delete_partition", self._pixem_delete_partition),
            ("pixem_update_layer_partitions", self._pixem_update_layer_partitions),
            ("pixem_undo", self._pixem_undo),
            ("pixem_redo", self._pixem_redo),
            ("pixem_set_project_properties", self._pixem_set_project_properties),
            ("pixem_set_layer_embroidery_params", self._pixem_set_layer_embroidery_params),
            ("pixem_get_stitch_plan_summary", self._pixem_get_stitch_plan_summary),
            ("pixem_export_embroidery", self._pixem_export_embroidery),
            ("pixem_render_stitch_preview", self._pixem_render_stitch_preview),
        )
        for tool_name, handler in tools:
            self.mcp.add_tool(handler, name=tool_name)

    async def _pixem_get_project_info(self) -> str:
        """Get general project status, hoop size, and list of layers."""
        return await self._invoke_bridge(self.bridge.get_project_info_requested)

    async def _pixem_get_layer_details(self, layer_uuid: str) -> str:
        """Get detailed properties and partitions of a specific layer.

        Args:
            layer_uuid: The unique identifier (UUID) of the layer.
        """
        return await self._invoke_bridge(self.bridge.get_layer_details_requested, layer_uuid)

    async def _pixem_get_layer_image(self, layer_uuid: str) -> str:
        """Get the layer's image as a Base64-encoded PNG string.

        Args:
            layer_uuid: The unique identifier (UUID) of the layer.
        """
        return await self._invoke_bridge(self.bridge.get_layer_image_requested, layer_uuid)

    async def _pixem_get_partition_route(self, layer_uuid: str, partition_uuid: str) -> str:
        """Get the current route (ordered list of shapes) for a specific partition.

        Args:
            layer_uuid: The unique identifier (UUID) of the layer containing the partition.
            partition_uuid: The unique identifier (UUID) of the partition.
        """
        return await self._invoke_bridge(
            self.bridge.get_partition_route_requested, layer_uuid, partition_uuid
        )

    async def _pixem_find_auto_path(
        self,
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
            simplify: If True, simplifies the path by keeping only corner points
                      (collinear reduction). If False, returns all intermediate
                      pixel vertices.
        """
        return await self._invoke_bridge(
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

    async def _pixem_add_layer(
        self,
        filepath: str | None = None,
        text: str | None = None,
        font_name: str | None = None,
        color_name: str | None = None,
        crop_to_content: bool = False,
    ) -> str:
        """Add a new image or text layer.

        Provide ``filepath`` for an image layer, or ``text``/``font_name``/
        ``color_name`` for a text layer.

        Args:
            filepath: Path to the image file (for image layers).
            text: Text content (for text layers).
            font_name: Name or resource path of the font to use (for text layers,
                defaults to ':/fonts/petscii-charset.bin').
            color_name: Hex color code, e.g., '#RRGGBB' (for text layers,
                defaults to black '#000000').
            crop_to_content: When True for an image layer, trims transparent
                margins or matching solid outer borders around the artwork.
        """
        args = {
            "filepath": filepath,
            "text": text,
            "font_name": font_name,
            "color_name": color_name,
            "crop_to_content": crop_to_content,
        }
        return await self._invoke_bridge(self.bridge.add_layer_requested, args)

    async def _pixem_delete_layer(self, layer_uuid: str) -> str:
        """Delete an existing layer.

        Args:
            layer_uuid: The unique identifier (UUID) of the layer to delete.
        """
        return await self._invoke_bridge(self.bridge.delete_layer_requested, layer_uuid)

    async def _pixem_duplicate_layer(self, layer_uuid: str) -> str:
        """Duplicate an existing layer.

        Args:
            layer_uuid: The unique identifier (UUID) of the layer to duplicate.
        """
        return await self._invoke_bridge(self.bridge.duplicate_layer_requested, layer_uuid)

    async def _pixem_fit_layer_to_hoop(self, layer_uuid: str) -> str:
        """Fit a layer to the hoop size.

        Args:
            layer_uuid: The unique identifier (UUID) of the layer.
        """
        return await self._invoke_bridge(self.bridge.fit_layer_to_hoop_requested, layer_uuid)

    async def _pixem_set_layer_properties(
        self,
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

        props: dict[str, object] = {}
        if position_x is not None and position_y is not None:
            props["position"] = (position_x, position_y)
        if pixel_size_x is not None and pixel_size_y is not None:
            props["pixel_size"] = (pixel_size_x, pixel_size_y)

        optional_props = {
            "rotation": rotation,
            "opacity": opacity,
            "visible": visible,
            "name": name,
            "pixel_aspect_ratio_mode": pixel_aspect_ratio_mode,
        }
        props.update({k: v for k, v in optional_props.items() if v is not None})

        return await self._invoke_bridge(
            self.bridge.set_layer_properties_requested, layer_uuid, props
        )

    async def _pixem_set_partition_route(
        self, layer_uuid: str, partition_uuid: str, route_json: str
    ) -> str:
        """Replace the entire route (list of shapes) of a partition.

        Args:
            layer_uuid: The unique identifier (UUID) of the layer containing the partition.
            partition_uuid: The unique identifier (UUID) of the partition.
            route_json: A JSON string representing a list of shapes, each with
                a 'type' ('rect' or 'path'). Example:
                '[{"type": "rect", "x": 10, "y": 12}, {"type": "path", "points":
                [{"x": 0, "y": 0}, {"x": 5, "y": 5}]}]'
        """
        try:
            route = json.loads(route_json)
        except json.JSONDecodeError as exc:
            return json.dumps({"success": False, "error": str(exc)})
        if not isinstance(route, list):
            return json.dumps({"success": False, "error": "route_json must decode to a list"})
        return await self._invoke_bridge(
            self.bridge.set_partition_route_requested, layer_uuid, partition_uuid, route
        )

    async def _pixem_optimize_partition_route(
        self,
        layer_uuid: str,
        partition_uuid: str,
        use_covered_colors: bool = True,
        allow_foreign_bridges: bool = False,
    ) -> str:
        """Optimize a partition's stitch route using Pixem's 3-stage route optimizer.

        Runs Open-TSP island ordering, orthogonal-first Warnsdorff traversal,
        Open 2-Opt / Or-Opt refinement, intra-component corner-BFS escapes, and
        stitch-order-aware bridging. Pushes an undoable command only when the
        optimized route differs from the current route.

        Args:
            layer_uuid: The unique identifier (UUID) of the layer containing the partition.
            partition_uuid: The unique identifier (UUID) of the partition to optimize.
            use_covered_colors: If True, allow connecting travel paths to hide
                beneath colors belonging to later-stitched partitions in the same layer.
            allow_foreign_bridges: If True, allow connecting travel paths to cross
                already-stitched opaque colors weighted by CIEDE2000 delta-E.
        """
        return await self._invoke_bridge(
            self.bridge.optimize_partition_route_requested,
            layer_uuid,
            partition_uuid,
            use_covered_colors,
            allow_foreign_bridges,
        )

    async def _pixem_delete_partition(self, layer_uuid: str, partition_uuid: str) -> str:
        """Delete a partition from a layer.

        Args:
            layer_uuid: The unique identifier (UUID) of the layer containing the partition.
            partition_uuid: The unique identifier (UUID) of the partition to delete.
        """
        return await self._invoke_bridge(
            self.bridge.delete_partition_requested, layer_uuid, partition_uuid
        )

    async def _pixem_update_layer_partitions(
        self, layer_uuid: str, partition_uuids: list[str]
    ) -> str:
        """Reorder or update the partitions of a layer.

        Args:
            layer_uuid: The unique identifier (UUID) of the layer.
            partition_uuids: An ordered list of partition UUIDs representing the new sequence.
        """
        return await self._invoke_bridge(
            self.bridge.update_layer_partitions_requested, layer_uuid, partition_uuids
        )

    async def _pixem_undo(self) -> str:
        """Undo the last action on the main undo stack."""
        return await self._invoke_bridge(self.bridge.undo_requested)

    async def _pixem_redo(self) -> str:
        """Redo the last undone action on the main undo stack."""
        return await self._invoke_bridge(self.bridge.redo_requested)

    async def _pixem_set_project_properties(
        self,
        hoop_size_x: _OptFloat = None,
        hoop_size_y: _OptFloat = None,
        hoop_visible: bool | None = None,
        hoop_color: str | None = None,
        canvas_background_color: str | None = None,
        partition_foreground_color: str | None = None,
        partition_background_color: str | None = None,
        zoom_factor: _OptFloat = None,
        thread_palette: str | None = None,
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
            thread_palette: Thread palette ID (e.g., ``"brother_pec"``,
                ``"isacord_polyester"``, ``"floriani_polyester"``).
        """
        if (hoop_size_x is None) != (hoop_size_y is None):
            return json.dumps(
                {
                    "success": False,
                    "error": "Both hoop_size_x and hoop_size_y must be provided together",
                }
            )

        props: dict[str, object] = {}
        if hoop_size_x is not None and hoop_size_y is not None:
            props["hoop_size"] = (hoop_size_x, hoop_size_y)

        optional_props = {
            "hoop_visible": hoop_visible,
            "hoop_color": hoop_color,
            "canvas_background_color": canvas_background_color,
            "partition_foreground_color": partition_foreground_color,
            "partition_background_color": partition_background_color,
            "zoom_factor": zoom_factor,
            "thread_palette": thread_palette,
        }
        props.update({k: v for k, v in optional_props.items() if v is not None})

        return await self._invoke_bridge(self.bridge.set_project_properties_requested, props)

    async def _pixem_set_layer_embroidery_params(
        self,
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
        params: Mapping[str, object] | None = None,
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
        payload: dict[str, object] = {}
        if params is not None:
            if not isinstance(params, Mapping):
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
        payload.update({k: v for k, v in explicit_fields.items() if v is not None})

        return await self._invoke_bridge(
            self.bridge.set_layer_embroidery_params_requested, layer_uuid, payload
        )

    async def _pixem_get_stitch_plan_summary(self) -> str:
        """Flush stitch planning and return stats, warnings, and coalesced color blocks.

        Returns:
            JSON payload with stitch counts, trims, jumps, duration, bounds,
            hoop status, warnings, and coalesced color-block summaries.
        """
        return await self._invoke_bridge(self.bridge.get_stitch_plan_summary_requested)

    async def _pixem_export_embroidery(
        self,
        filepath: str,
        origin_mode: str = "design_center",
        snap_to_pec: bool = False,
        thread_palette: str | None = None,
    ) -> str:
        """Headlessly export the active document's stitch plan to an embroidery file.

        Args:
            filepath: Destination file path whose extension selects the format
                (``.pes``, ``.dst``, ``.exp``, ``.jef``, ``.vp3``, ``.pec``,
                ``.xxx``, ``.u01``, or ``.csv``).
            origin_mode: Coordinate origin (``"design_center"`` or ``"hoop_center"``).
            snap_to_pec: If True, quantize thread colors to the selected thread palette.
            thread_palette: Optional thread palette identifier overriding the
                project's active palette (e.g., ``"isacord_polyester"``,
                ``"floriani_polyester"``), or None to use the project setting.
        """
        return await self._invoke_bridge(
            self.bridge.export_embroidery_requested,
            filepath,
            origin_mode,
            snap_to_pec,
            thread_palette,
        )

    async def _pixem_render_stitch_preview(
        self,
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
        return await self._invoke_bridge(
            self.bridge.render_stitch_preview_requested, view_mode, max_stitches, show_hoop
        )

    def stop(self, timeout_ms: int = 3000) -> bool:
        """Signals the Streamable HTTP server to exit and waits for shutdown.

        Args:
            timeout_ms: Maximum milliseconds to wait for the thread to exit.

        Returns:
            True if the thread is no longer running after waiting, False otherwise.
        """
        self._stop_requested.set()
        self.bridge.cancel_pending()
        with self._server_lock:
            if self._uvicorn_server is not None:
                self._uvicorn_server.should_exit = True
        if self.isRunning():
            return self.wait(timeout_ms)
        return True

    @override
    def run(self) -> None:
        if self._stop_requested.is_set():
            return
        self.bridge.reset()
        logger.info("Starting MCP Server on port %s using Streamable HTTP...", self.port)
        import uvicorn

        starlette_app = self.mcp.streamable_http_app()
        config = uvicorn.Config(
            starlette_app,
            host=self.mcp.settings.host,
            port=self.mcp.settings.port,
            log_level=self.mcp.settings.log_level.lower(),
            timeout_graceful_shutdown=1,
        )
        server = uvicorn.Server(config)
        with self._server_lock:
            self._uvicorn_server = server
            if self._stop_requested.is_set():
                server.should_exit = True
        had_error = False
        try:
            self.server_started.emit(self.port)
            asyncio.run(server.serve())
        except SystemExit as exc:
            if exc.code not in (None, 0):
                had_error = True
                logger.error(
                    "MCP Server failed to start on 127.0.0.1:%d (port may already be in use)",
                    self.port,
                )
                self.server_error.emit(
                    f"MCP server could not bind to 127.0.0.1:{self.port} "
                    "(port may already be in use)."
                )
        except OSError as exc:
            had_error = True
            logger.error("MCP Server failed on 127.0.0.1:%d: %s", self.port, exc)
            self.server_error.emit(f"MCP server error on 127.0.0.1:{self.port}: {exc}")
        finally:
            with self._server_lock:
                self._uvicorn_server = None
            if not had_error:
                self.server_stopped.emit()
