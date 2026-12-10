# Pixem
# Copyright 2025 - Ricardo Quesada

"""Project-wide state properties and change-notification flags."""

from dataclasses import dataclass
from enum import IntFlag, auto

from embroidery.threads import DEFAULT_THREAD_PALETTE_ID


class StatePropertyFlags(IntFlag):
    """Bitmask flags identifying which fields on ``StateProperties`` changed."""

    HOOP_SIZE = auto()
    ZOOM_FACTOR = auto()
    SELECTED_LAYER_UUID = auto()
    HOOP_VISIBLE = auto()
    HOOP_COLOR = auto()
    CANVAS_BACKGROUND_COLOR = auto()
    PARTITION_FOREGROUND_COLOR = auto()
    PARTITION_BACKGROUND_COLOR = auto()
    THREAD_PALETTE = auto()


@dataclass
class StateProperties:
    """Mutable project-level display and export settings for an open document.

    Attributes:
        hoop_size: Hoop width and height in inches.
        zoom_factor: Active canvas zoom multiplier (1.0 equals 100%).
        selected_layer_uuid: UUID of the currently selected layer, or None if
            no layer is selected.
        hoop_visible: Whether the embroidery hoop boundary is rendered.
        hoop_color: Hex color string for the hoop overlay.
        canvas_background_color: Hex color string for the workspace background.
        partition_foreground_color: Hex color string for selected partition UI.
        partition_background_color: Hex color string for unselected partition UI.
        export_filename: Last SVG export file path, or None if never exported.
        embroidery_export_filename: Last machine-embroidery export path, or
            None if never exported.
        embroidery_origin_mode: Coordinate origin mode for machine export
            (``"design_center"`` or ``"hoop_center"``).
        embroidery_snap_to_pec: Whether machine export quantizes colors to the
            selected embroidery thread palette.
        embroidery_thread_palette: Active thread palette identifier for matching
            and optional color snapping.
    """

    hoop_size: tuple[float, float]
    zoom_factor: float
    selected_layer_uuid: str | None
    hoop_visible: bool
    hoop_color: str
    canvas_background_color: str
    partition_foreground_color: str
    partition_background_color: str
    export_filename: str | None = None
    embroidery_export_filename: str | None = None
    embroidery_origin_mode: str = "design_center"
    embroidery_snap_to_pec: bool = False
    embroidery_thread_palette: str = DEFAULT_THREAD_PALETTE_ID

    @property
    def embroidery_snap_to_palette(self) -> bool:
        """Whether machine export quantizes colors to the active thread palette."""
        return self.embroidery_snap_to_pec

    @embroidery_snap_to_palette.setter
    def embroidery_snap_to_palette(self, value: bool) -> None:
        self.embroidery_snap_to_pec = bool(value)
