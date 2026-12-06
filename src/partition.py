# Pixem
# Copyright 2025 - Ricardo Quesada

"""Same-color embroidery partition model and grid walk routing helpers."""

import logging
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import IntEnum, auto
from typing import Any, Self

from shape import Path, Point, Rect, Shape

logger = logging.getLogger(__name__)


def _rotate_offsets(offsets: list["Partition.Node"], direction: str) -> list["Partition.Node"]:
    """Rotates 4-neighbor offsets so ``direction`` sits at index 2."""
    while offsets[2].dir != direction:
        offsets = offsets[1:] + offsets[:1]
    return offsets


class Partition:
    """Ordered sequence of pixel rects and connecting paths sharing one color."""

    class WalkMode(IntEnum):
        """Traversal strategy used when re-ordering a partition's pixels."""

        SPIRAL_CW = auto()
        SPIRAL_CCW = auto()
        RANDOM = auto()

    @dataclass
    class Node:
        """Grid cell coordinate paired with the direction used to enter it.

        Attributes:
            coord: ``(x, y)`` pixel-grid coordinate.
            dir: Cardinal entry direction (``"N"``, ``"E"``, ``"S"``, ``"W"``).
        """

        coord: tuple[int, int]
        dir: str

    def __init__(
        self,
        route: Sequence[Shape],
        name: str | None = None,
        color: str | None = None,
    ):
        """Initializes the instance.

        Args:
            route: Ordered shapes (``Rect`` pixels and ``Path`` bridges) in the
                partition.
            name: Optional human-readable partition label, or None if unnamed.
            color: Optional hex color string (e.g., ``"#FFFFFF"``), or None.
        """
        for shape in route:
            if not isinstance(shape, Shape):
                raise TypeError(f"Expected Shape instance, got {type(shape).__name__}")
        self._route: list[Shape] = list(route)
        self._name: str | None = name
        self._color: str | None = color

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        """Deserializes a partition from a project dictionary.

        Args:
            data: Serialized partition mapping loaded from TOML/JSON.

        Returns:
            A populated ``Partition`` instance.

        Raises:
            ValueError: If a shape dict carries an unknown ``type`` value.
            TypeError: If a route entry has an unsupported shape representation.
        """
        shapes = data.get("route") or data.get("path") or ()
        route: list[Shape] = []
        for shape in shapes:
            if isinstance(shape, Mapping):
                shape_type = shape["type"]
                if shape_type == "rect":
                    route.append(Rect(shape["x"], shape["y"]))
                elif shape_type == "path":
                    # shape["path"] is a list of lists/tuples from TOML/JSON.
                    points = [Point(x=point[0], y=point[1]) for point in shape["path"]]
                    route.append(Path(points))
                else:
                    raise ValueError(f"Unknown shape type: {shape_type}")
            elif isinstance(shape, (list, tuple)):
                # Backward-compatible coordinate pair representation.
                if not (isinstance(shape[0], int) and isinstance(shape[1], int)):
                    raise TypeError(f"Expected integer coordinate pair, got {shape}")
                route.append(Rect(shape[0], shape[1]))
            else:
                raise TypeError(f"Unknown shape type: {shape}")

        part = cls(
            route,
            name=data.get("name"),
            color=data.get("color"),
        )
        if "size" in data and data["size"] != len(route):
            logger.warning(
                "Unexpected size in Partition. Wanted %d, got %s",
                len(route),
                data["size"],
            )
        return part

    def to_dict(self) -> dict[str, Any]:
        """Serializes this partition to a JSON/TOML-compatible dictionary.

        Returns:
            Dictionary containing ``route``, ``size``, ``name``, and ``color``.

        Raises:
            TypeError: If ``self._route`` contains an unsupported shape type.
        """
        route: list[dict[str, Any]] = []
        for shape in self._route:
            if isinstance(shape, Rect):
                entry: dict[str, Any] = {"type": "rect", "x": shape.x, "y": shape.y}
            elif isinstance(shape, Path):
                path_as_tuples = [(point.x, point.y) for point in shape.path]
                entry = {"type": "path", "path": path_as_tuples}
            else:
                raise TypeError(f"Unknown shape type: {shape}")
            route.append(entry)
        return {
            "route": route,
            "size": len(self._route),
            "name": self._name,
            "color": self._color,
        }

    def walk_route(self, mode: WalkMode, start_point: tuple[int, int]) -> None:
        """Reorders partition ``Rect`` pixels via DFS starting at ``start_point``.

        Args:
            mode: Neighbor expansion order (spiral CW/CCW or random).
            start_point: Starting ``(x, y)`` pixel-grid coordinate.
        """
        route_coords = {(shape.x, shape.y) for shape in self._route if isinstance(shape, Rect)}

        visited: set[tuple[int, int]] = set()
        stack: list[Partition.Node] = [Partition.Node(start_point, "N")]
        new_route_coords: list[tuple[int, int]] = []

        while stack:
            node = stack.pop()
            coord = node.coord
            if coord in visited:
                continue
            visited.add(coord)
            new_route_coords.append(coord)
            stack.extend(
                neighbor
                for neighbor in self._find_neighbors(mode, node, route_coords)
                if neighbor.coord not in visited
            )

        # Append any unreachable islands because diagonals are not traversed.
        for shape in self._route:
            if isinstance(shape, Rect):
                coord = (shape.x, shape.y)
                if coord not in visited:
                    new_route_coords.append(coord)

        self._route = [Rect(x, y) for x, y in new_route_coords]

    def _find_neighbors(
        self, mode: WalkMode, node: Node, route_coords: set[tuple[int, int]]
    ) -> list[Node]:
        offsets = [
            Partition.Node((0, 1), "S"),
            Partition.Node((-1, 0), "W"),
            Partition.Node((0, -1), "N"),
            Partition.Node((1, 0), "E"),
        ]
        if mode in (Partition.WalkMode.SPIRAL_CW, Partition.WalkMode.SPIRAL_CCW):
            offsets = _rotate_offsets(offsets, node.dir)
        elif mode == Partition.WalkMode.RANDOM:
            random.shuffle(offsets)

        neighbors: list[Partition.Node] = []
        for offset in offsets:
            neighbor = (node.coord[0] + offset.coord[0], node.coord[1] + offset.coord[1])
            if neighbor not in route_coords:
                continue
            new_node = Partition.Node(neighbor, offset.dir)
            if mode == Partition.WalkMode.SPIRAL_CW:
                neighbors.insert(0, new_node)
            else:
                neighbors.append(new_node)
        return neighbors

    @property
    def route(self) -> list[Shape]:
        """Ordered list of shapes belonging to this partition."""
        return self._route

    @route.setter
    def route(self, value: Sequence[Shape]) -> None:
        for shape in value:
            if not isinstance(shape, Shape):
                raise TypeError(f"Expected Shape instance, got {type(shape).__name__}")
        self._route = list(value)

    @property
    def name(self) -> str | None:
        """Partition display name, or None if unnamed."""
        return self._name

    @name.setter
    def name(self, value: str | None) -> None:
        self._name = value

    @property
    def color(self) -> str | None:
        """Hex color string for this partition, or None if unset."""
        return self._color

    @property
    def pixel_count(self) -> int:
        """Total number of shape entries in the partition route."""
        return len(self._route)
