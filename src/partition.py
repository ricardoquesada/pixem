# Pixem
# Copyright 2025 - Ricardo Quesada

"""Same-color embroidery partition model."""

import logging
from collections.abc import Mapping, Sequence
from typing import Any, Self

from shape import Path, Point, Rect, Shape

logger = logging.getLogger(__name__)


def _is_int(value: object) -> bool:
    """Returns True if ``value`` is an ``int`` and not a ``bool``."""
    return isinstance(value, int) and not isinstance(value, bool)


class Partition:
    """Ordered sequence of pixel rects and connecting paths sharing one color."""

    def __init__(
        self,
        route: Sequence[Shape],
        name: str | None = None,
        color: str | None = None,
        stop_after: bool = False,
    ):
        """Initializes the instance.

        Args:
            route: Ordered shapes (``Rect`` pixels and ``Path`` bridges) in the
                partition.
            name: Optional human-readable partition label, or None if unnamed.
            color: Optional hex color string (e.g., ``"#FFFFFF"``), or None.
            stop_after: Whether the embroidery machine should execute a stop/pause
                after sewing this partition.
        """
        for shape in route:
            if not isinstance(shape, Shape):
                raise TypeError(f"Expected Shape instance, got {type(shape).__name__}")
        self._route: list[Shape] = list(route)
        self._name: str | None = name
        self._color: str | None = color
        self._stop_after: bool = bool(stop_after)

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
        if not isinstance(data, Mapping):
            raise TypeError(f"Expected partition mapping, got {type(data).__name__}")

        shapes = data.get("route")
        if shapes is None:
            shapes = data.get("path")
        if shapes is None:
            shapes = ()
        if not isinstance(shapes, (list, tuple)):
            raise TypeError(f"Expected route sequence, got {type(shapes).__name__}")

        route: list[Shape] = []
        for shape in shapes:
            if isinstance(shape, Mapping):
                if "type" not in shape:
                    raise ValueError("Shape mapping missing required 'type' field")
                shape_type = shape["type"]
                if shape_type == "rect":
                    rx = shape.get("x")
                    ry = shape.get("y")
                    if not _is_int(rx) or not _is_int(ry):
                        raise ValueError(f"Invalid rect coordinates: {shape!r}")
                    route.append(Rect(int(rx), int(ry)))
                elif shape_type == "path":
                    raw_points = shape.get("path")
                    if not isinstance(raw_points, (list, tuple)):
                        raise ValueError(f"Invalid path points: {raw_points!r}")
                    points: list[Point] = []
                    for point in raw_points:
                        if not isinstance(point, (list, tuple)) or len(point) != 2:
                            raise ValueError(f"Invalid path point: {point!r}")
                        px, py = point[0], point[1]
                        if not _is_int(px) or not _is_int(py):
                            raise ValueError(f"Invalid path point coordinates: {point!r}")
                        points.append(Point(x=int(px), y=int(py)))
                    route.append(Path(points))
                else:
                    raise ValueError(f"Unknown shape type: {shape_type}")
            elif isinstance(shape, (list, tuple)):
                if len(shape) != 2 or not (_is_int(shape[0]) and _is_int(shape[1])):
                    raise ValueError(f"Expected integer coordinate pair, got {shape!r}")
                route.append(Rect(int(shape[0]), int(shape[1])))
            else:
                raise TypeError(f"Unknown shape type: {shape}")

        raw_name = data.get("name")
        if raw_name is not None and not isinstance(raw_name, str):
            raise ValueError(f"Partition name must be str or None, got {type(raw_name).__name__}")
        raw_color = data.get("color")
        if raw_color is not None and not isinstance(raw_color, str):
            raise ValueError(f"Partition color must be str or None, got {type(raw_color).__name__}")

        part = cls(
            route,
            name=raw_name,
            color=raw_color,
            stop_after=bool(data.get("stop_after", False)),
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
        payload: dict[str, Any] = {
            "route": route,
            "size": len(self._route),
            "name": self._name,
            "color": self._color,
        }
        if self._stop_after:
            payload["stop_after"] = True
        return payload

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
    def stop_after(self) -> bool:
        """Whether to insert an explicit machine stop after this partition."""
        return self._stop_after

    @stop_after.setter
    def stop_after(self, value: bool) -> None:
        self._stop_after = bool(value)

    @property
    def pixel_count(self) -> int:
        """Number of pixel ``Rect`` entries in the partition route."""
        return sum(isinstance(shape, Rect) for shape in self._route)
