# Pixem
# Copyright 2024 - Ricardo Quesada

"""Image-to-partition parser that groups pixels by color and routes stitches."""

import logging
import uuid
from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from coloraide import Color
from PySide6.QtGui import QColor, QImage

from partition import Partition
from path_finder import PathFinder
from shape import Rect

logger = logging.getLogger(__name__)

_DIRECTIONS = ("NW", "N", "NE", "E", "SE", "S", "SW", "W")


class ImageParser:
    """Parses a ``QImage`` into embroidery-ready ``Partition`` objects.

    Pixels are grouped by color, sorted against either luminance or delta-E
    distance from a background color, and ordered into stitchable sequences of
    ``Rect`` pixels and ``Path`` bridges.
    """

    OFFSETS: ClassVar[Mapping[str, tuple[int, int]]] = MappingProxyType(
        {
            "NW": (-1, -1),
            "N": (0, -1),
            "NE": (1, -1),
            "E": (1, 0),
            "SE": (1, 1),
            "S": (0, 1),
            "SW": (-1, 1),
            "W": (-1, 0),
        }
    )

    def __init__(self, image: QImage, background_color: QColor | None = None):
        """Initializes the instance and parses ``image`` into partitions.

        Args:
            image: Source ``QImage`` to analyze.
            background_color: Optional canvas background color used to sort
                color partitions from furthest to closest, or None to sort by
                OKLab lightness.
        """
        self._path_finder = PathFinder(image)
        width, height = image.width(), image.height()
        self._jump_stitches = 0
        self._partitions: dict[str, Partition] = {}

        color_graph = self._create_color_graph(width, height)

        if background_color is None:
            sorted_colors = sorted(
                color_graph.keys(),
                key=lambda color: Color(f"#{color:06x}").get("oklab.l"),
            )
        else:
            # Sort furthest from background first so foreground colors render last.
            bg_color = Color(background_color.name())
            sorted_colors = sorted(
                color_graph.keys(),
                key=lambda color: Color(f"#{color:06x}").delta_e(bg_color, method="2000"),
                reverse=True,
            )

        for idx, color in enumerate(sorted_colors):
            # Pass later-stitched colors so travel paths can hide beneath future fills.
            covered_colors = frozenset(sorted_colors[idx + 1 :])
            self._create_single_partition_for_color(
                color_graph[color], color, covered_colors=covered_colors
            )

    def _create_single_partition_for_color(
        self,
        image_graph: Mapping[tuple[int, int], list[tuple[int, int]]],
        color: int,
        covered_colors: frozenset[int] = frozenset(),
    ) -> None:
        """Creates and stores one ``Partition`` for a single RGB color.

        Args:
            image_graph: 8-connected pixel adjacency map for ``color``.
            color: Target 24-bit RGB integer (``0xRRGGBB``).
            covered_colors: 24-bit RGB integers of later-stitched partitions in
                this layer beneath which travel bridges may safely hide.
        """
        name = f"#{color:06x}_0"
        color_str = f"#{color:06x}"

        rects = [Rect(x, y) for x, y in image_graph]
        shapes = self._path_finder.optimize_route(color, rects, covered_colors=covered_colors)
        if not shapes:
            return

        partition = Partition(shapes, name, color_str)
        self._partitions[str(uuid.uuid4())] = partition

    def _create_color_graph(
        self, width: int, height: int
    ) -> dict[int, dict[tuple[int, int], list[tuple[int, int]]]]:
        """Builds an 8-neighbor adjacency graph keyed by 24-bit RGB integer."""
        color_graph: dict[int, dict[tuple[int, int], list[tuple[int, int]]]] = {}

        for x in range(width):
            for y in range(height):
                color = self._path_finder.get_pixel_color(x, y)
                if color == -1:
                    continue
                neighbors: list[tuple[int, int]] = []
                for direction in _DIRECTIONS:
                    dx, dy = self.OFFSETS[direction]
                    new_x = x + dx
                    new_y = y + dy
                    if self._path_finder.get_pixel_color(new_x, new_y) == color:
                        neighbors.append((new_x, new_y))
                color_graph.setdefault(color, {})[(x, y)] = neighbors
        return color_graph

    @property
    def partitions(self) -> dict[str, Partition]:
        """Mapping of generated partition UUIDs to ``Partition`` instances."""
        return self._partitions
