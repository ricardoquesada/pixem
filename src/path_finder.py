# Pixem
# Copyright 2025 - Ricardo Quesada

"""Graph-based pixel pathfinding and route optimization for embroidery layers."""

import logging
import sys
from collections.abc import Sequence

import networkx as nx
from coloraide import Color
from PySide6.QtGui import QColor, QImage

from shape import Path, Point, Rect, Shape

logger = logging.getLogger(__name__)

_NEIGHBOR_DIRECTIONS = (
    (-1, -1),
    (0, -1),
    (1, -1),
    (1, 0),
    (1, 1),
    (0, 1),
    (-1, 1),
    (-1, 0),
)


def _find_closest_node(
    target_node: tuple[int, int], candidate_nodes: set[tuple[int, int]]
) -> tuple[int, int] | None:
    """Finds the node in ``candidate_nodes`` closest in L1 distance.

    Args:
        target_node: Reference ``(x, y)`` coordinate.
        candidate_nodes: Non-empty or empty set of candidate coordinates.

    Returns:
        Nearest ``(x, y)`` coordinate, or None if ``candidate_nodes`` is empty.
    """
    closest_node = None
    min_dist = float("inf")
    target_x, target_y = target_node
    for node in candidate_nodes:
        node_x, node_y = node
        dist = abs(target_x - node_x) + abs(target_y - node_y)
        if dist < min_dist:
            min_dist = dist
            closest_node = node
    return closest_node


def _build_pixel_adjacency_graph(
    pixel_coords: set[tuple[int, int]],
) -> dict[tuple[int, int], list[tuple[int, int]]]:
    """Builds an 8-connected adjacency map for the given pixel coordinates."""
    image_graph: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for x, y in pixel_coords:
        neighbors = [
            (x + dx, y + dy) for dx, dy in _NEIGHBOR_DIRECTIONS if (x + dx, y + dy) in pixel_coords
        ]
        image_graph[(x, y)] = neighbors
    return image_graph


class PathFinder:
    """Graph helper for computing weighted pixel-grid paths and stitch routes."""

    def __init__(self, image: QImage):
        """Initializes the instance from a ``QImage``.

        Args:
            image: Source ``QImage`` whose opaque pixels form traversable cells.
        """
        self._image_matrix: list[list[int]] = []
        self._vertex_graph: dict[tuple[int, bool], nx.Graph] = {}
        self._width = image.width()
        self._height = image.height()

        self._put_pixels_in_matrix(image)

    def _put_pixels_in_matrix(self, img: QImage) -> None:
        """Populates the internal 2D pixel matrix, marking transparent cells ``-1``."""
        width, height = self._width, self._height
        self._image_matrix = [[-1 for _ in range(height)] for _ in range(width)]

        for y in range(height):
            for x in range(width):
                color: QColor = img.pixelColor(x, y)
                argb = color.rgba()
                alpha = (argb >> 24) & 0xFF
                if alpha != 255:
                    continue
                self._image_matrix[x][y] = argb & 0xFFFFFF

    def _is_solid(self, pixel_x: int, pixel_y: int) -> bool:
        """Returns whether ``(pixel_x, pixel_y)`` is an in-bounds opaque pixel."""
        return (
            0 <= pixel_x < self._width
            and 0 <= pixel_y < self._height
            and self._image_matrix[pixel_x][pixel_y] != -1
        )

    def _compute_pixel_weight(
        self,
        target_color: int,
        pixel_x: int,
        pixel_y: int,
        use_weights: bool,
        weight_cache: dict[int, int],
    ) -> int:
        """Computes traversal edge weight adjacent to ``(pixel_x, pixel_y)``."""
        if not use_weights:
            return 1
        if not (0 <= pixel_x < self._width and 0 <= pixel_y < self._height):
            return sys.maxsize

        pixel_color = self._image_matrix[pixel_x][pixel_y]
        if pixel_color == -1:
            return sys.maxsize

        cached = weight_cache.get(pixel_color)
        if cached is not None:
            return cached

        color1 = Color(f"#{target_color:06x}")
        color2 = Color(f"#{pixel_color:06x}")
        delta_e = color1.delta_e(color2, method="2000")
        weight_val = int(1 + 0.1 * (delta_e**2))
        weight_cache[pixel_color] = weight_val
        return weight_val

    def get_pixel_color(self, x: int, y: int) -> int:
        """Returns the 24-bit RGB color at ``(x, y)``, or ``-1`` if transparent/OOB.

        Args:
            x: Horizontal pixel coordinate.
            y: Vertical pixel coordinate.

        Returns:
            24-bit ``0xRRGGBB`` integer, or ``-1`` when transparent or out of
            bounds.
        """
        if 0 <= x < self._width and 0 <= y < self._height:
            return self._image_matrix[x][y]
        return -1

    def get_vertex_graph(self, color: int, use_weights: bool) -> nx.Graph:
        """Builds and caches a ``networkx.Graph`` of valid pixel-grid vertices.

        An edge connects two adjacent vertices when at least one adjacent pixel
        is opaque.

        Args:
            color: Target 24-bit RGB color used to weight color differences.
            use_weights: When True, weight edges by CIEDE2000 delta-E from
                ``color``; otherwise all edges have weight 1.

        Returns:
            Cached ``networkx.Graph`` of traversable vertex edges.
        """
        graph_key = (color, use_weights)
        cached_graph = self._vertex_graph.get(graph_key)
        if cached_graph is not None:
            return cached_graph

        weight_cache: dict[int, int] = {}
        graph = nx.Graph()
        w_vertex, h_vertex = self._width + 1, self._height + 1

        for y in range(h_vertex):
            for x in range(w_vertex):
                if x + 1 < w_vertex and (self._is_solid(x, y - 1) or self._is_solid(x, y)):
                    weight = min(
                        self._compute_pixel_weight(color, x, y - 1, use_weights, weight_cache),
                        self._compute_pixel_weight(color, x, y, use_weights, weight_cache),
                    )
                    graph.add_edge((x, y), (x + 1, y), weight=weight)

                if y + 1 < h_vertex and (self._is_solid(x - 1, y) or self._is_solid(x, y)):
                    weight = min(
                        self._compute_pixel_weight(color, x - 1, y, use_weights, weight_cache),
                        self._compute_pixel_weight(color, x, y, use_weights, weight_cache),
                    )
                    graph.add_edge((x, y), (x, y + 1), weight=weight)

        self._vertex_graph[graph_key] = graph
        return graph

    def find_shortest_pixel_path(
        self,
        color: int,
        start_node: tuple[int, int],
        end_node: tuple[int, int],
        use_weights: bool,
    ) -> list[tuple[int, int]] | None:
        """Finds the shortest path between two vertices on the pixel grid.

        Args:
            color: Target 24-bit RGB color for weighted routing.
            start_node: Start vertex ``(x, y)``.
            end_node: Target vertex ``(x, y)``.
            use_weights: Whether to minimize color-weighted path cost via
                Dijkstra instead of fewest segments via BFS.

        Returns:
            Ordered list of ``(x, y)`` vertex coordinates, or None if either
            endpoint is missing from the graph or no path exists.
        """
        graph = self.get_vertex_graph(color, use_weights)
        if start_node not in graph or end_node not in graph:
            logger.warning(
                "Start or end node not in vertex graph. Start: %s, End: %s",
                start_node,
                end_node,
            )
            return None

        weight_arg = "weight" if use_weights else None
        try:
            return nx.shortest_path(graph, source=start_node, target=end_node, weight=weight_arg)
        except nx.NetworkXNoPath:
            logger.info("No path found between %s and %s", start_node, end_node)
            return None

    def remove_redundant_points_from_start_and_end_nodes(
        self, node_path: Sequence[tuple[int, int]]
    ) -> list[tuple[int, int]]:
        """Trims a vertex path to exit the start pixel and enter the end pixel cleanly.

        Args:
            node_path: Ordered sequence of grid vertices.

        Returns:
            Trimmed vertex list, or a single-point/original list when the path
            is too short to trim without overlap.
        """
        if len(node_path) < 2:
            return list(node_path)

        start_x, start_y = node_path[0]
        start_pixel_vertices = {
            (start_x, start_y),
            (start_x + 1, start_y),
            (start_x, start_y + 1),
            (start_x + 1, start_y + 1),
        }

        end_x, end_y = node_path[-1]
        end_pixel_vertices = {
            (end_x, end_y),
            (end_x + 1, end_y),
            (end_x, end_y + 1),
            (end_x + 1, end_y + 1),
        }

        start_idx = 0
        for i, point in enumerate(node_path):
            if point not in start_pixel_vertices:
                break
            start_idx = i

        end_idx = len(node_path) - 1
        for i, point in enumerate(reversed(node_path)):
            if point not in end_pixel_vertices:
                break
            end_idx = len(node_path) - 1 - i

        if start_idx >= end_idx:
            if node_path[0] == node_path[-1]:
                return [node_path[0]]
            return list(node_path)

        return list(node_path[start_idx : end_idx + 1])

    def simplify_path_to_points(self, node_path: Sequence[tuple[int, int]]) -> list[Point]:
        """Simplifies a vertex sequence by removing intermediate collinear vertices.

        Args:
            node_path: Ordered sequence of ``(x, y)`` vertex coordinates.

        Returns:
            List of corner, start, and end ``Point`` instances.
        """
        if len(node_path) < 2:
            return [Point(node[0], node[1]) for node in node_path]

        simplified = [Point(node_path[0][0], node_path[0][1])]
        for i in range(1, len(node_path) - 1):
            p_prev = node_path[i - 1]
            p_curr = node_path[i]
            p_next = node_path[i + 1]

            dx1 = p_curr[0] - p_prev[0]
            dy1 = p_curr[1] - p_prev[1]
            dx2 = p_next[0] - p_curr[0]
            dy2 = p_next[1] - p_curr[1]

            if dx1 != dx2 or dy1 != dy2:
                simplified.append(Point(p_curr[0], p_curr[1]))

        simplified.append(Point(node_path[-1][0], node_path[-1][1]))
        return simplified

    def _build_bridge_path(self, node_path: Sequence[tuple[int, int]]) -> Path:
        """Converts raw vertex nodes into a trimmed, corner-simplified ``Path``."""
        trimmed = self.remove_redundant_points_from_start_and_end_nodes(node_path)
        return Path(self.simplify_path_to_points(trimmed))

    def _traverse_connected_block(
        self,
        color: int,
        entry_pixel: tuple[int, int],
        block_nodes: set[tuple[int, int]],
        image_graph: dict[tuple[int, int], list[tuple[int, int]]],
        shapes: list[Shape],
    ) -> tuple[int, int]:
        """Traverses one connected pixel component, appending ``Rect`` and bridge ``Path``s."""
        unstitched = set(block_nodes)
        pixel = entry_pixel
        last_stitched = entry_pixel

        while unstitched:
            shapes.append(Rect(pixel[0], pixel[1]))
            unstitched.remove(pixel)
            last_stitched = pixel

            next_pixel = None
            for neighbor in sorted(image_graph.get(pixel, ()), reverse=True):
                if neighbor in unstitched:
                    next_pixel = neighbor
                    break

            if next_pixel is not None:
                pixel = next_pixel
                continue

            if not unstitched:
                break

            closest_remaining = _find_closest_node(pixel, unstitched)
            if closest_remaining is None:
                break

            path_nodes = self.find_shortest_pixel_path(
                color, pixel, closest_remaining, use_weights=True
            )
            if path_nodes:
                shapes.append(self._build_bridge_path(path_nodes))
            pixel = closest_remaining

        return last_stitched

    def _select_next_block(
        self,
        color: int,
        last_stitched: tuple[int, int],
        blocks: list[set[tuple[int, int]]],
    ) -> tuple[set[tuple[int, int]] | None, tuple[int, int] | None, Path | None]:
        """Picks the next connected block by shortest weighted path, or nearest island."""
        best_path_len = float("inf")
        best_path_nodes: list[tuple[int, int]] | None = None
        best_target_pixel: tuple[int, int] | None = None
        best_block_idx = -1

        for i, next_block in enumerate(blocks):
            candidate = _find_closest_node(last_stitched, next_block)
            if candidate is None:
                continue
            path_nodes = self.find_shortest_pixel_path(
                color, last_stitched, candidate, use_weights=True
            )
            if path_nodes and len(path_nodes) < best_path_len:
                best_path_len = len(path_nodes)
                best_path_nodes = path_nodes
                best_target_pixel = candidate
                best_block_idx = i

        if best_path_nodes is not None and best_block_idx != -1:
            return (
                blocks.pop(best_block_idx),
                best_target_pixel,
                self._build_bridge_path(best_path_nodes),
            )

        # No walkable path found; jump to the geometrically closest island.
        all_remaining_nodes: set[tuple[int, int]] = set()
        for block in blocks:
            all_remaining_nodes.update(block)
        closest_island = _find_closest_node(last_stitched, all_remaining_nodes)
        if closest_island is None:
            return None, None, None

        for i, block in enumerate(blocks):
            if closest_island in block:
                return blocks.pop(i), closest_island, None
        return None, None, None

    def optimize_route(self, color: int, rects: Sequence[Rect]) -> list[Shape]:
        """Orders pixel ``Rect`` shapes into a low-jump route with connecting ``Path``s.

        Args:
            color: Target 24-bit RGB color used for bridge path weights.
            rects: Unordered pixel rectangles sharing ``color``.

        Returns:
            Ordered sequence of ``Rect`` and ``Path`` shapes.
        """
        if not rects:
            return []

        pixel_coords = {(rect.x, rect.y) for rect in rects}
        image_graph = _build_pixel_adjacency_graph(pixel_coords)
        graph = nx.Graph(image_graph)
        blocks = list(nx.connected_components(graph))
        if not blocks:
            return []

        top_left_pixel = min(graph.nodes, key=lambda point: point[0] ** 2 + point[1] ** 2)
        start_block_idx = next(i for i, block in enumerate(blocks) if top_left_pixel in block)

        shapes: list[Shape] = []
        current_block = blocks.pop(start_block_idx)
        entry_pixel: tuple[int, int] | None = top_left_pixel

        while current_block and entry_pixel is not None:
            last_stitched = self._traverse_connected_block(
                color, entry_pixel, current_block, image_graph, shapes
            )
            if not blocks:
                break

            next_block, next_entry, bridge_path = self._select_next_block(
                color, last_stitched, blocks
            )
            if bridge_path is not None:
                shapes.append(bridge_path)
            if next_block is None or next_entry is None:
                break
            current_block = next_block
            entry_pixel = next_entry

        return shapes
