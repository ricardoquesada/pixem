# Pixem
# Copyright 2025 - Ricardo Quesada

"""Closed-form rigid 2D affine transforms for Pixem layers.

Replicates the exact Y-down translation and clockwise center-pivot rotation
used by ``Canvas``, ``Layer``, and ``ExportToSvg`` without importing Qt.
"""

import math
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LayerTransform:
    """Rigid 2D affine mapping between layer-local mm and world hoop mm (Y-down).

    Attributes:
        tx: Layer top-left X position in world hoop millimetres.
        ty: Layer top-left Y position in world hoop millimetres.
        cx: Unrotated layer center X in local millimetres.
        cy: Unrotated layer center Y in local millimetres.
        cos_a: Cosine of the clockwise rotation angle.
        sin_a: Sine of the clockwise rotation angle.

    Example:
        >>> tr = LayerTransform.from_layer((10.0, 20.0), 90.0, (2.0, 2.0), (4, 2))
        >>> tr.local_to_world(4.0, 2.0)
        (14.0, 22.0)
    """

    tx: float
    ty: float
    cx: float
    cy: float
    cos_a: float
    sin_a: float

    @classmethod
    def from_layer(
        cls,
        position_mm: tuple[float, float],
        rotation_deg: float,
        pixel_size_mm: tuple[float, float],
        image_size_px: tuple[int, int],
    ) -> "LayerTransform":
        """Build a transform from layer layout metadata.

        Args:
            position_mm: Layer top-left offset ``(x, y)`` in world millimetres.
            rotation_deg: Clockwise rotation angle in degrees around the center.
            pixel_size_mm: Physical pixel size ``(width, height)`` in millimetres.
            image_size_px: Bitmap dimensions ``(width, height)`` in pixels.

        Returns:
            Immutable ``LayerTransform`` for local-to-world and inverse mapping.
        """
        pw = float(pixel_size_mm[0])
        ph = float(pixel_size_mm[1])
        # Exact floating-point center matches Layer.is_point_inside and ExportToSvg.
        cx = float(image_size_px[0]) * pw / 2.0
        cy = float(image_size_px[1]) * ph / 2.0
        rad = math.radians(float(rotation_deg))
        return cls(
            tx=float(position_mm[0]),
            ty=float(position_mm[1]),
            cx=cx,
            cy=cy,
            cos_a=math.cos(rad),
            sin_a=math.sin(rad),
        )

    def local_to_world(self, lx: float, ly: float) -> tuple[float, float]:
        """Map layer-local coordinates to world hoop coordinates.

        Args:
            lx: Local X coordinate in millimetres.
            ly: Local Y coordinate in millimetres.

        Returns:
            World coordinate ``(wx, wy)`` in millimetres.
        """
        dx = lx - self.cx
        dy = ly - self.cy
        # Y-down screen space makes [[cos, -sin], [sin, cos]] a clockwise rotation.
        rx = self.cx + dx * self.cos_a - dy * self.sin_a
        ry = self.cy + dx * self.sin_a + dy * self.cos_a
        return (self.tx + rx, self.ty + ry)

    def world_to_local(self, wx: float, wy: float) -> tuple[float, float]:
        """Map world hoop coordinates back to layer-local coordinates.

        Args:
            wx: World X coordinate in millimetres.
            wy: World Y coordinate in millimetres.

        Returns:
            Layer-local coordinate ``(lx, ly)`` in millimetres.
        """
        rx = wx - self.tx - self.cx
        ry = wy - self.ty - self.cy
        # Apply transpose R^T (inverse of rigid rotation) before adding pivot (cx, cy).
        lx = self.cx + rx * self.cos_a + ry * self.sin_a
        ly = self.cy - rx * self.sin_a + ry * self.cos_a
        return (lx, ly)
