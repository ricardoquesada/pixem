# Pixem
# Copyright 2024 - Ricardo Quesada

"""Image-to-partition parser that groups pixels by color and routes stitches."""

import logging
import threading
import uuid
from collections.abc import Callable, Iterable

from coloraide import Color
from PySide6.QtGui import QColor, QImage

from partition import Partition
from path_finder import ParseCancelledError, PathFinder
from shape import Rect

__all__ = ["ImageParser", "ParseCancelledError"]

logger = logging.getLogger(__name__)


class ImageParser:
    """Parses a ``QImage`` into embroidery-ready ``Partition`` objects.

    Pixels are grouped by color, sorted against either luminance or delta-E
    distance from a background color, and ordered into stitchable sequences of
    ``Rect`` pixels and ``Path`` bridges.
    """

    def __init__(
        self,
        image: QImage,
        background_color: QColor | None = None,
        *,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, int, int, str], None] | None = None,
    ):
        """Initializes the instance and parses ``image`` into partitions.

        Args:
            image: Source ``QImage`` to analyze.
            background_color: Optional canvas background color used to sort
                color partitions from furthest to closest, or None to sort by
                OKLab lightness.
            cancel_event: Optional cooperative cancellation event checked
                between and during partition routing.
            progress_callback: Optional callback invoked as
                ``(done_pixels, total_pixels, color_index, total_colors, color_hex)``
                before routing each color and once upon completion.

        Raises:
            ParseCancelledError: If ``cancel_event`` is set before or during
                parsing.
        """
        if cancel_event is not None and cancel_event.is_set():
            raise ParseCancelledError("Image parsing cancelled")

        self._path_finder = PathFinder(image)
        self._partitions: dict[str, Partition] = {}

        color_pixels = self._collect_pixels_by_color()

        if background_color is None:
            sorted_colors = sorted(
                color_pixels.keys(),
                key=lambda color: Color(f"#{color:06x}").get("oklab.l"),
            )
        else:
            # Sort furthest from background first so foreground colors render last.
            bg_color = Color(background_color.name())
            sorted_colors = sorted(
                color_pixels.keys(),
                key=lambda color: Color(f"#{color:06x}").delta_e(bg_color, method="2000"),
                reverse=True,
            )

        total_colors = len(sorted_colors)
        total_pixels = sum(len(pixels) for pixels in color_pixels.values())
        done_pixels = 0

        for idx, color in enumerate(sorted_colors):
            if cancel_event is not None and cancel_event.is_set():
                raise ParseCancelledError("Image parsing cancelled")
            pixels = color_pixels[color]
            if progress_callback is not None:
                progress_callback(
                    done_pixels,
                    total_pixels,
                    idx + 1,
                    total_colors,
                    f"#{color:06x}",
                )
            # Pass later-stitched colors so travel paths can hide beneath future fills.
            covered_colors = frozenset(sorted_colors[idx + 1 :])
            self._create_single_partition_for_color(
                pixels,
                color,
                covered_colors=covered_colors,
                cancel_event=cancel_event,
            )
            done_pixels += len(pixels)

        if progress_callback is not None:
            progress_callback(total_pixels, total_pixels, total_colors, total_colors, "")

    def _create_single_partition_for_color(
        self,
        pixels: Iterable[tuple[int, int]],
        color: int,
        covered_colors: frozenset[int] = frozenset(),
        *,
        cancel_event: threading.Event | None = None,
    ) -> None:
        """Creates and stores one ``Partition`` for a single RGB color.

        Args:
            pixels: Coordinates ``(x, y)`` of all pixels matching ``color``.
            color: Target 24-bit RGB integer (``0xRRGGBB``).
            covered_colors: 24-bit RGB integers of later-stitched partitions in
                this layer beneath which travel bridges may safely hide.
            cancel_event: Optional cooperative cancellation event.
        """
        name = f"#{color:06x}_0"
        color_str = f"#{color:06x}"

        rects = [Rect(x, y) for x, y in pixels]
        shapes = self._path_finder.optimize_route(
            color, rects, covered_colors=covered_colors, cancel_event=cancel_event
        )
        if not shapes:
            return

        partition = Partition(shapes, name, color_str)
        self._partitions[str(uuid.uuid4())] = partition

    def _collect_pixels_by_color(self) -> dict[int, list[tuple[int, int]]]:
        """Collects non-transparent pixel coordinates grouped by 24-bit RGB integer."""
        color_pixels: dict[int, list[tuple[int, int]]] = {}
        for x, y, color in self._path_finder.opaque_pixels:
            color_pixels.setdefault(color, []).append((x, y))
        return color_pixels

    @property
    def partitions(self) -> dict[str, Partition]:
        """Mapping of generated partition UUIDs to ``Partition`` instances."""
        return self._partitions
