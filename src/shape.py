# Pixem
# Copyright 2025 - Ricardo Quesada

"""Geometric shape primitives representing pixel stitches and connecting paths."""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import override


@dataclass(frozen=True)
class Point:
    """Immutable 2D integer point in pixel-grid space.

    Attributes:
        x: Horizontal grid coordinate.
        y: Vertical grid coordinate.
    """

    x: int
    y: int


class Shape(ABC):
    """Abstract base class for all shape types.

    Setting ``__hash__ = None`` makes mutable subclasses unhashable by default.
    Immutable subclasses can override this by implementing their own hash.
    """

    __hash__ = None

    @abstractmethod
    def __eq__(self, other: object) -> bool:
        """Compares this shape with another object for equality."""
        raise NotImplementedError


@dataclass(frozen=True)
class Rect(Shape):
    """Immutable pixel cell defined by its integer grid coordinates.

    This point represents a ``<rect>`` element when exported to Ink/Stitch.

    Attributes:
        x: Horizontal pixel-grid coordinate.
        y: Vertical pixel-grid coordinate.
    """

    x: int
    y: int


class Path(Shape):
    """Mutable running-stitch path composed of a sequence of grid points."""

    def __init__(self, path: Sequence[Point]):
        """Initializes the instance with a defensive copy of ``path``.

        Args:
            path: Ordered points defining the path vertices.
        """
        super().__init__()
        self._path: list[Point] = list(path)

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Path):
            return NotImplemented
        return self._path == other.path

    def append_point(self, point: Point) -> None:
        """Appends a point to the end of the path.

        Args:
            point: Grid vertex to append.
        """
        self._path.append(point)

    def delete_point(self, point: Point) -> None:
        """Deletes the first occurrence of ``point`` from the path.

        Args:
            point: Grid vertex to remove.
        """
        self._path.remove(point)

    @property
    def path(self) -> Sequence[Point]:
        """Ordered sequence of grid vertices along this path."""
        return self._path
