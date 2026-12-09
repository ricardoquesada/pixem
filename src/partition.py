# Pixem
# Copyright 2025 - Ricardo Quesada

"""Same-color embroidery partition model."""

import logging
from collections.abc import Mapping, Sequence
from typing import Any, Self

from shape import Path, Point, Rect, Shape

logger = logging.getLogger(__name__)


class Partition:
    """Ordered sequence of pixel rects and connecting paths sharing one color."""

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

    @color.setter
    def color(self, value: str | None) -> None:
        self._color = value

    @property
    def pixel_count(self) -> int:
        """Number of pixel ``Rect`` entries in the partition route."""
        return sum(isinstance(shape, Rect) for shape in self._route)
