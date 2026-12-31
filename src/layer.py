# Pixem
# Copyright 2025 - Ricardo Quesada

"""Layer data models, alignment math, serialization, and embroidery parameters."""

import copy
import logging
import math
import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from enum import IntEnum, auto
from types import MappingProxyType
from typing import Any, Self, overload, override

from PySide6.QtCore import QPointF, QRect, QRectF, QSizeF, Qt
from PySide6.QtGui import QColor, QImage, QTransform

import image_utils
from embroidery import DEFAULT_FILL_PARAMS, SUPPORTED_FILL_METHODS
from image_parser import ImageParser
from partition import Partition
from shape import Path, Point, Rect, Shape

logger = logging.getLogger(__name__)

INCHES_TO_MM = 25.4

VALID_PIXEL_ASPECT_RATIO_MODES: frozenset[str] = frozenset(
    {"Square", "VGA / NTSC", "PAL-N", "Freeform"}
)
PIXEL_ASPECT_RATIOS: Mapping[str, float] = MappingProxyType(
    {
        "Square": 1.0,
        "VGA / NTSC": 1.2,
        "PAL-N": 0.83,
    }
)


def _is_finite_number(value: object) -> bool:
    """Returns True if ``value`` is a finite int or float and not a ``bool``."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _parse_float_pair(raw: object, name: str, *, positive: bool = False) -> tuple[float, float]:
    """Validates and normalizes a 2-element coordinate/size pair."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise ValueError(f"Expected 2-element pair for {name}, got {raw!r}")
    a, b = raw[0], raw[1]
    if not (_is_finite_number(a) and _is_finite_number(b)):
        raise ValueError(f"Expected finite numbers for {name}, got {raw!r}")
    fa, fb = float(a), float(b)
    if positive and (fa <= 0.0 or fb <= 0.0):
        raise ValueError(f"Expected positive numbers for {name}, got {raw!r}")
    return (fa, fb)


class LayerAlign(IntEnum):
    """Alignment targets relative to the active embroidery hoop."""

    HORIZONTAL_LEFT = auto()
    HORIZONTAL_CENTER = auto()
    HORIZONTAL_RIGHT = auto()

    VERTICAL_TOP = auto()
    VERTICAL_CENTER = auto()
    VERTICAL_BOTTOM = auto()


@dataclass
class EmbroideryParameters:
    """Per-layer machine embroidery digitization parameters.

    Attributes:
        pull_compensation_mm: Half-width expansion per pixel edge in mm.
        max_stitch_length_mm: Maximum stitch step before subdividing in mm.
        fill_method: Pixel fill generator key.
        odd_pixel_angle_degrees: Scanline angle for odd checkerboard pixels.
        even_pixel_angle_degrees: Scanline angle for even checkerboard pixels.
        min_jump_stitch_length_mm: Jump length threshold below which trims are
            skipped.
        fill_underlay: Whether perpendicular underlay runs under scanline fills.
        row_spacing_mm: Row or ring spacing in mm.
        cross_stitch_passes: Number of passes per diagonal in cross-stitch mode.
    """

    pull_compensation_mm: float = DEFAULT_FILL_PARAMS.pull_compensation_mm
    max_stitch_length_mm: float = DEFAULT_FILL_PARAMS.max_stitch_length_mm
    fill_method: str = DEFAULT_FILL_PARAMS.fill_method
    odd_pixel_angle_degrees: int = DEFAULT_FILL_PARAMS.odd_pixel_angle_degrees
    even_pixel_angle_degrees: int = DEFAULT_FILL_PARAMS.even_pixel_angle_degrees
    min_jump_stitch_length_mm: float = DEFAULT_FILL_PARAMS.min_jump_stitch_length_mm
    fill_underlay: bool = DEFAULT_FILL_PARAMS.fill_underlay
    row_spacing_mm: float = DEFAULT_FILL_PARAMS.row_spacing_mm
    cross_stitch_passes: int = DEFAULT_FILL_PARAMS.cross_stitch_passes


@dataclass
class LayerProperties:
    """Mutable geometric and display properties of a ``Layer``.

    Attributes:
        position: Top-left world position ``(x_mm, y_mm)``.
        rotation: Clockwise rotation around the layer center in degrees.
        pixel_size: Width and height of one pixel cell in millimeters.
        visible: Whether the layer is shown and included in export.
        opacity: Display opacity from ``0.0`` to ``1.0``.
        name: Human-readable layer name, or None if unnamed.
        pixel_aspect_ratio_mode: Aspect ratio preset name (e.g., ``"Square"``).
    """

    position: tuple[float, float] = (0.0, 0.0)
    rotation: int = 0
    pixel_size: tuple[float, float] = (2.5, 2.5)
    visible: bool = True
    opacity: float = 1.0
    name: str | None = None
    pixel_aspect_ratio_mode: str = "Square"
    locked: bool = False


EMBROIDERY_FLOAT_BOUNDS: Mapping[str, tuple[float, float]] = MappingProxyType(
    {
        "pull_compensation_mm": (0.0, 5.0),
        "max_stitch_length_mm": (0.2, 2000.0),
        "min_jump_stitch_length_mm": (0.0, 2000.0),
        "row_spacing_mm": (0.15, 2.0),
    }
)

EMBROIDERY_INT_BOUNDS: Mapping[str, tuple[int, int]] = MappingProxyType(
    {
        "odd_pixel_angle_degrees": (0, 360),
        "even_pixel_angle_degrees": (0, 360),
        "cross_stitch_passes": (1, 2),
    }
)


def _sanitize_embroidery_params_dict(
    raw: object,
) -> dict[str, float | int | str | bool]:
    """Sanitizes loaded ``embroidery_params`` fields against corruption or schema drift."""
    if not isinstance(raw, Mapping):
        return {}

    defaults = EmbroideryParameters()
    valid_fields = {field.name for field in fields(EmbroideryParameters)}
    sanitized: dict[str, float | int | str | bool] = {}

    for key, value in raw.items():
        if key not in valid_fields:
            continue

        if key == "fill_method":
            sanitized[key] = (
                value
                if isinstance(value, str) and value in SUPPORTED_FILL_METHODS
                else defaults.fill_method
            )
            continue

        if key == "fill_underlay":
            sanitized[key] = value if isinstance(value, bool) else defaults.fill_underlay
            continue

        is_num = (
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        )
        default_val = getattr(defaults, key)
        if not is_num:
            sanitized[key] = default_val
            continue

        float_bounds = EMBROIDERY_FLOAT_BOUNDS.get(key)
        if float_bounds is not None:
            lo, hi = float_bounds
            sanitized[key] = max(lo, min(hi, float(value)))
            continue

        int_bounds = EMBROIDERY_INT_BOUNDS.get(key)
        if int_bounds is not None:
            lo_i, hi_i = int_bounds
            if key == "cross_stitch_passes":
                sanitized[key] = max(lo_i, min(hi_i, round(value)))
            else:
                angle = round(value) % 360 if abs(value) > 360 else round(value)
                if angle < 0:
                    angle %= 360
                sanitized[key] = max(lo_i, min(hi_i, angle))

    return sanitized


class Layer:
    """Base pixel-art embroidery layer holding image pixels and color partitions."""

    def __init__(self, image: QImage):
        """Initializes the instance with a raster ``QImage``.

        Args:
            image: Source pixel image for this layer.
        """
        self._image: QImage = image
        self._uuid = str(uuid.uuid4())
        self._properties = LayerProperties()
        self._partitions: dict[str, Partition] = {}
        self._selected_partition_uuid: str | None = None
        self._embroidery_params = EmbroideryParameters()
        self._has_custom_routing: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        """Creates a concrete ``Layer`` subclass from a serialized project dict.

        Args:
            data: Serialized layer mapping containing ``image`` and optional
                ``layer_type``, ``properties``, ``partitions``, and
                ``embroidery_params``.

        Returns:
            Populated ``Layer``, ``ImageLayer``, or ``TextLayer`` instance.
        """
        if not isinstance(data, Mapping):
            raise TypeError(f"Expected layer mapping, got {type(data).__name__}")
        raw_image = data.get("image")
        if not isinstance(raw_image, str) or not raw_image:
            raise ValueError("Layer mapping missing valid Base64 image string")
        image = image_utils.base64_string_to_qimage(raw_image)
        if image.isNull():
            raise ValueError("Failed to decode valid image from layer data")
        layer_type = data.get("layer_type", "Layer")
        match layer_type:
            case "ImageLayer":
                layer: Layer = ImageLayer(image)
            case "TextLayer":
                layer = TextLayer(image)
            case _:
                layer = Layer(image)
        layer.populate_from_dict(data)
        return layer  # type: ignore[return-value]

    def populate_from_dict(self, data: Mapping[str, Any]) -> None:
        """Populates this layer's properties, parameters, and partitions from ``data``.

        Args:
            data: Serialized layer mapping loaded from a project file.

        Raises:
            ValueError: If serialized fields have invalid types or out-of-range bounds.
        """
        if not isinstance(data, Mapping):
            raise TypeError(f"Expected layer mapping, got {type(data).__name__}")
        props_data = data.get("properties")
        if props_data is not None:
            if not isinstance(props_data, Mapping):
                raise ValueError(f"Expected properties mapping, got {type(props_data).__name__}")
            valid_prop_fields = {field.name for field in fields(LayerProperties)}
            filtered_props = {
                key: value for key, value in props_data.items() if key in valid_prop_fields
            }
            self._properties = LayerProperties(**filtered_props)
        emb_data = data.get("embroidery_params")
        if emb_data is not None:
            filtered_emb = _sanitize_embroidery_params_dict(emb_data)
            self._embroidery_params = EmbroideryParameters(**filtered_emb)
        # Validate and normalize layer properties loaded from TOML/JSON.
        self._properties.position = _parse_float_pair(self._properties.position, "position")
        self._properties.pixel_size = _parse_float_pair(
            self._properties.pixel_size, "pixel_size", positive=True
        )
        if not _is_finite_number(self._properties.rotation):
            raise ValueError(f"Invalid layer rotation: {self._properties.rotation!r}")
        self._properties.rotation = round(self._properties.rotation)
        if not _is_finite_number(self._properties.opacity):
            raise ValueError(f"Invalid layer opacity: {self._properties.opacity!r}")
        self._properties.opacity = max(0.0, min(1.0, float(self._properties.opacity)))
        if not isinstance(self._properties.visible, bool):
            self._properties.visible = bool(self._properties.visible)
        if not isinstance(self._properties.locked, bool):
            self._properties.locked = bool(self._properties.locked)
        if self._properties.name is not None and not isinstance(self._properties.name, str):
            self._properties.name = str(self._properties.name)
        if self._properties.pixel_aspect_ratio_mode not in VALID_PIXEL_ASPECT_RATIO_MODES:
            self._properties.pixel_aspect_ratio_mode = "Square"

        partitions_data = data.get("partitions")
        if partitions_data is not None:
            if not isinstance(partitions_data, Mapping):
                raise ValueError(
                    f"Expected partitions mapping, got {type(partitions_data).__name__}"
                )
            self._partitions = {}
            for key, part_dict in partitions_data.items():
                if not isinstance(key, str):
                    raise TypeError(f"Partition key must be str, got {type(key).__name__}")
                self._partitions[key] = Partition.from_dict(part_dict)
        if "has_custom_routing" in data:
            self._has_custom_routing = bool(data["has_custom_routing"])
        else:
            self._has_custom_routing = bool(self._partitions)
        if "selected_partition_uuid" in data:
            sel_uuid = data["selected_partition_uuid"]
            self._selected_partition_uuid = (
                sel_uuid if isinstance(sel_uuid, str) and sel_uuid in self._partitions else None
            )
        if "uuid" in data:
            raw_uuid = data["uuid"]
            if not isinstance(raw_uuid, str) or not raw_uuid:
                raise ValueError(f"Invalid layer uuid: {raw_uuid!r}")
            self._uuid = raw_uuid

    def to_dict(self) -> dict[str, Any]:
        """Serializes this layer to a project-file dictionary.

        Returns:
            Dictionary containing UUID, properties, embroidery parameters,
            Base64 PNG image data, partitions, ``has_custom_routing``, and
            concrete ``layer_type``.
        """
        return {
            "uuid": self._uuid,
            "properties": asdict(self._properties),
            "embroidery_params": asdict(self._embroidery_params),
            "partitions": {key: partition.to_dict() for key, partition in self._partitions.items()},
            "image": image_utils.qimage_to_base64_string(self._image),
            "selected_partition_uuid": self._selected_partition_uuid,
            "has_custom_routing": self._has_custom_routing,
            "layer_type": self.__class__.__name__,
        }

    def create_partitions(self, background_color: QColor | None = None) -> None:
        """Analyzes ``self._image`` and populates ``self._partitions``.

        Args:
            background_color: Optional canvas background color used to order
                partitions from furthest to closest, or None to sort by
                lightness.
        """
        parser = ImageParser(self._image, background_color)
        self._partitions = parser.partitions
        self._has_custom_routing = False

    @property
    def image(self) -> QImage:
        """Raster ``QImage`` backing this layer."""
        return self._image

    @image.setter
    def image(self, value: QImage) -> None:
        self._image = value

    @property
    def properties(self) -> LayerProperties:
        """Mutable geometric and display properties for this layer."""
        return self._properties

    @properties.setter
    def properties(self, value: LayerProperties) -> None:
        self._properties = value

    @property
    def uuid(self) -> str:
        """Unique identifier string for this layer."""
        return self._uuid

    @property
    def name(self) -> str | None:
        """Display name of the layer, or None if unnamed."""
        return self._properties.name

    @name.setter
    def name(self, value: str | None) -> None:
        self._properties.name = value

    @property
    def visible(self) -> bool:
        """Whether the layer is visible in the workspace and export."""
        return self._properties.visible

    @visible.setter
    def visible(self, value: bool) -> None:
        self._properties.visible = value

    @property
    def locked(self) -> bool:
        """Whether the layer is locked against accidental edits and transforms."""
        return self._properties.locked

    @locked.setter
    def locked(self, value: bool) -> None:
        self._properties.locked = bool(value)

    @property
    def opacity(self) -> float:
        """Display opacity in the range ``[0.0, 1.0]``."""
        return self._properties.opacity

    @opacity.setter
    def opacity(self, value: float) -> None:
        self._properties.opacity = value

    @property
    def pixel_size(self) -> QSizeF:
        """Physical pixel width and height in millimeters."""
        return QSizeF(self._properties.pixel_size[0], self._properties.pixel_size[1])

    @pixel_size.setter
    def pixel_size(self, value: QSizeF) -> None:
        self._properties.pixel_size = (value.width(), value.height())

    @property
    def position(self) -> QPointF:
        """Top-left world position of the layer in millimeters."""
        return QPointF(self._properties.position[0], self._properties.position[1])

    @position.setter
    def position(self, value: QPointF) -> None:
        self._properties.position = (value.x(), value.y())

    @property
    def rotation(self) -> int:
        """Clockwise rotation angle in degrees."""
        return self._properties.rotation

    @rotation.setter
    def rotation(self, value: int) -> None:
        self._properties.rotation = value

    @property
    def pixel_aspect_ratio_mode(self) -> str:
        """Active pixel aspect ratio preset name."""
        return self._properties.pixel_aspect_ratio_mode

    @pixel_aspect_ratio_mode.setter
    def pixel_aspect_ratio_mode(self, value: str) -> None:
        self._properties.pixel_aspect_ratio_mode = value

    @property
    def selected_partition(self) -> Partition | None:
        """Currently selected ``Partition``, or None if unset or not found."""
        if self._selected_partition_uuid is None:
            return None

        partition = self._partitions.get(self._selected_partition_uuid)
        if partition is None:
            logger.warning("Partition %s not found", self._selected_partition_uuid)
            return None
        return partition

    @property
    def selected_partition_uuid(self) -> str | None:
        """UUID of the currently selected partition, or None if cleared."""
        return self._selected_partition_uuid

    @selected_partition_uuid.setter
    def selected_partition_uuid(self, value: str | None) -> None:
        if value is not None and value not in self.partitions:
            raise ValueError(f"Invalid partition uuid: {value} for layer {self.uuid}")
        self._selected_partition_uuid = value

    @property
    def partitions(self) -> dict[str, Partition]:
        """Mapping of partition UUIDs to ``Partition`` instances."""
        return self._partitions

    @partitions.setter
    def partitions(self, value: Mapping[str, Partition]) -> None:
        self._partitions = dict(value)
        if (
            self._selected_partition_uuid is not None
            and self._selected_partition_uuid not in self._partitions
        ):
            self._selected_partition_uuid = None

    @property
    def embroidery_params(self) -> EmbroideryParameters:
        """Machine embroidery digitization parameters for this layer."""
        return self._embroidery_params

    @embroidery_params.setter
    def embroidery_params(self, value: EmbroideryParameters) -> None:
        self._embroidery_params = value

    @property
    def has_custom_routing(self) -> bool:
        """Whether this layer's partition routes or order were customized after creation."""
        return self._has_custom_routing

    @has_custom_routing.setter
    def has_custom_routing(self, value: bool) -> None:
        self._has_custom_routing = bool(value)

    def is_point_inside(self, point: QPointF) -> bool:
        """Tests whether a world-space point falls inside this rotated layer.

        Args:
            point: World-space point in millimeters.

        Returns:
            True if ``point`` lies within the layer's rotated bounding box.
        """
        rect = QRectF(
            self._properties.position[0],
            self._properties.position[1],
            self._image.width() * self._properties.pixel_size[0],
            self._image.height() * self._properties.pixel_size[1],
        )

        transform = QTransform()
        transform.translate(rect.center().x(), rect.center().y())
        transform.rotate(self._properties.rotation)
        transform.translate(-rect.center().x(), -rect.center().y())

        inverse_transform, invertible = transform.inverted()
        if not invertible:
            return False

        return rect.contains(inverse_transform.map(point))

    def calculate_pos_for_align(
        self, align_mode: LayerAlign, hoop_size: tuple[float, float]
    ) -> tuple[float, float]:
        """Computes the top-left position needed to align this layer to the hoop.

        Args:
            align_mode: Edge or center alignment target.
            hoop_size: Hoop width and height in inches.

        Returns:
            Target ``(x_mm, y_mm)`` layer position accounting for rotation.
        """
        orig_w = self._image.width() * self._properties.pixel_size[0]
        orig_h = self._image.height() * self._properties.pixel_size[1]
        rot_w, rot_h = image_utils.rotated_rectangle_dimensions(
            orig_w, orig_h, self._properties.rotation
        )

        # Rotation pivots around the center while position stores top-left.
        diff_w = (orig_w - rot_w) / 2
        diff_h = (orig_h - rot_h) / 2
        old_pos = self._properties.position

        match align_mode:
            case LayerAlign.HORIZONTAL_LEFT:
                return (0.0 - diff_w, old_pos[1])
            case LayerAlign.HORIZONTAL_CENTER:
                return ((hoop_size[0] * INCHES_TO_MM - rot_w) / 2 - diff_w, old_pos[1])
            case LayerAlign.HORIZONTAL_RIGHT:
                return (hoop_size[0] * INCHES_TO_MM - rot_w - diff_w, old_pos[1])
            case LayerAlign.VERTICAL_TOP:
                return (old_pos[0], 0.0 - diff_h)
            case LayerAlign.VERTICAL_CENTER:
                return (old_pos[0], (hoop_size[1] * INCHES_TO_MM - rot_h) / 2 - diff_h)
            case LayerAlign.VERTICAL_BOTTOM:
                return (old_pos[0], hoop_size[1] * INCHES_TO_MM - rot_h - diff_h)

    def flipped_image_and_partitions(
        self, horizontal: bool, vertical: bool
    ) -> tuple[QImage, dict[str, Partition]]:
        """Creates mirrored copies of the layer's image and partitions without mutation.

        Args:
            horizontal: Whether to mirror horizontally.
            vertical: Whether to mirror vertically.

        Returns:
            Tuple ``(flipped_image, flipped_partitions)``.
        """
        orient = Qt.Orientation(0)
        if horizontal:
            orient |= Qt.Orientation.Horizontal
        if vertical:
            orient |= Qt.Orientation.Vertical
        flipped_image = self._image.flipped(orient)
        width = self._image.width()
        height = self._image.height()

        flipped_partitions: dict[str, Partition] = {}
        for uuid_str, partition in self._partitions.items():
            new_route: list[Shape] = []
            for shape in partition.route:
                if isinstance(shape, Rect):
                    new_x = width - 1 - shape.x if horizontal else shape.x
                    new_y = height - 1 - shape.y if vertical else shape.y
                    new_route.append(Rect(new_x, new_y))
                elif isinstance(shape, Path):
                    new_points = [
                        Point(
                            width - point.x if horizontal else point.x,
                            height - point.y if vertical else point.y,
                        )
                        for point in shape.path
                    ]
                    new_route.append(Path(new_points))

            flipped_partitions[uuid_str] = Partition(new_route, partition.name, partition.color)

        return flipped_image, flipped_partitions

    def calculate_cropped_position(self, crop_rect: QRect) -> tuple[float, float]:
        """Computes the top-left world position keeping cropped pixels pinned in place.

        Accounts for ``pixel_size`` and clockwise ``rotation`` around the layer center
        so trimming outer pixels does not shift remaining artwork on the canvas.

        Args:
            crop_rect: Content rectangle in source pixel coordinates.

        Returns:
            Updated ``(x_mm, y_mm)`` layer position.
        """
        pw, ph = self._properties.pixel_size
        pos_x, pos_y = self._properties.position
        orig_w = self._image.width()
        orig_h = self._image.height()
        old_cx = pos_x + (orig_w * pw) / 2.0
        old_cy = pos_y + (orig_h * ph) / 2.0

        dx_local = (crop_rect.x() + crop_rect.width() / 2.0 - orig_w / 2.0) * pw
        dy_local = (crop_rect.y() + crop_rect.height() / 2.0 - orig_h / 2.0) * ph
        rotated_delta = (
            QTransform().rotate(self._properties.rotation).map(QPointF(dx_local, dy_local))
        )

        new_x = old_cx + rotated_delta.x() - (crop_rect.width() * pw) / 2.0
        new_y = old_cy + rotated_delta.y() - (crop_rect.height() * ph) / 2.0
        return (new_x, new_y)

    def cropped_image_and_partitions(
        self, crop_rect: QRect
    ) -> tuple[QImage, dict[str, Partition] | None]:
        """Creates a cropped image copy and translates partitions when safely contained.

        Args:
            crop_rect: Non-empty target rectangle within ``self._image``.

        Returns:
            Tuple ``(cropped_image, shifted_partitions)``. ``shifted_partitions`` is
            ``None`` when any partition pixel or travel-path point lies outside
            ``crop_rect`` (for example, when solid border pixels were removed),
            indicating that partitions must be re-parsed from ``cropped_image``.
        """
        cropped_image = self._image.copy(crop_rect)
        left = crop_rect.x()
        top = crop_rect.y()
        right_excl = left + crop_rect.width()
        bottom_excl = top + crop_rect.height()

        shifted_partitions: dict[str, Partition] = {}
        for uuid_str, partition in self._partitions.items():
            new_route: list[Shape] = []
            for shape in partition.route:
                if isinstance(shape, Rect):
                    if not (left <= shape.x < right_excl and top <= shape.y < bottom_excl):
                        return cropped_image, None
                    new_route.append(Rect(shape.x - left, shape.y - top))
                elif isinstance(shape, Path):
                    new_points: list[Point] = []
                    for point in shape.path:
                        if not (left <= point.x <= right_excl and top <= point.y <= bottom_excl):
                            return cropped_image, None
                        new_points.append(Point(point.x - left, point.y - top))
                    new_route.append(Path(new_points))

            shifted_partitions[uuid_str] = Partition(new_route, partition.name, partition.color)

        return cropped_image, shifted_partitions

    def _copy_common_fields_to(self, target: "Layer") -> None:
        """Copies shared properties, embroidery params, and partitions to ``target``."""
        target._properties = copy.deepcopy(self._properties)
        target._embroidery_params = copy.deepcopy(self._embroidery_params)
        target._partitions = {
            key: copy.deepcopy(partition) for key, partition in self._partitions.items()
        }
        target._has_custom_routing = self._has_custom_routing

    def clone(self) -> "Layer":
        """Returns a deep copy of this layer with a fresh UUID."""
        new_layer = Layer(self._image.copy())
        self._copy_common_fields_to(new_layer)
        return new_layer

    def calculate_fit_to_hoop_properties(
        self, hoop_size_inches: tuple[float, float]
    ) -> LayerProperties:
        """Computes properties that uniformly scale and center this layer inside the hoop.

        Args:
            hoop_size_inches: Hoop width and height in inches.

        Returns:
            Copied ``LayerProperties`` with updated ``pixel_size`` and
            ``position``.
        """
        hoop_w_mm = hoop_size_inches[0] * INCHES_TO_MM
        hoop_h_mm = hoop_size_inches[1] * INCHES_TO_MM

        curr_pixel_size = self._properties.pixel_size
        orig_w = self._image.width() * curr_pixel_size[0]
        orig_h = self._image.height() * curr_pixel_size[1]

        rot_w, rot_h = image_utils.rotated_rectangle_dimensions(
            orig_w, orig_h, self._properties.rotation
        )
        if rot_w == 0 or rot_h == 0:
            return copy.deepcopy(self._properties)

        scale = min(hoop_w_mm / rot_w, hoop_h_mm / rot_h)
        new_pixel_size = (curr_pixel_size[0] * scale, curr_pixel_size[1] * scale)

        new_orig_w = self._image.width() * new_pixel_size[0]
        new_orig_h = self._image.height() * new_pixel_size[1]
        new_rot_w, new_rot_h = image_utils.rotated_rectangle_dimensions(
            new_orig_w, new_orig_h, self._properties.rotation
        )

        diff_w = (new_orig_w - new_rot_w) / 2
        diff_h = (new_orig_h - new_rot_h) / 2
        new_x = (hoop_w_mm - new_rot_w) / 2 - diff_w
        new_y = (hoop_h_mm - new_rot_h) / 2 - diff_h

        new_props = copy.deepcopy(self._properties)
        new_props.pixel_size = new_pixel_size
        new_props.position = (new_x, new_y)
        return new_props


class ImageLayer(Layer):
    """Layer backed by an imported raster image file or ``QImage``."""

    @overload
    def __init__(self, filename: str, *, crop_to_content: bool = False): ...

    @overload
    def __init__(
        self,
        image: QImage,
        *,
        image_file_name: str | None = None,
        crop_to_content: bool = False,
    ): ...

    def __init__(
        self,
        filename_or_image: str | QImage,
        *,
        image_file_name: str | None = None,
        crop_to_content: bool = False,
    ):
        """Initializes the instance from a file path or ``QImage``.

        Args:
            filename_or_image: Path to an image file, or an in-memory ``QImage``.
            image_file_name: Optional source filename preserved when passing a
                pre-loaded ``QImage``.
            crop_to_content: Whether to trim transparent margins or matching
                outer borders via ``image_utils.crop_image_to_content``.

        Raises:
            ValueError: If loading ``filename_or_image`` fails.
            TypeError: If ``filename_or_image`` is neither ``str`` nor ``QImage``.
        """
        self._image_file_name: str | None = None
        if isinstance(filename_or_image, QImage):
            self._image_file_name = image_file_name
            image = filename_or_image
        elif isinstance(filename_or_image, str):
            self._image_file_name = filename_or_image
            image = QImage(filename_or_image)
            if image.isNull():
                raise ValueError(f"Invalid image: {filename_or_image}")
        else:
            raise TypeError(f"Invalid image type: {filename_or_image}")
        if crop_to_content:
            image = image_utils.crop_image_to_content(image)
        super().__init__(image)

    @property
    def image_file_name(self) -> str | None:
        """Original source image file path, or None if created in-memory."""
        return self._image_file_name

    @override
    def populate_from_dict(self, data: Mapping[str, Any]) -> None:
        super().populate_from_dict(data)
        if "image_file_name" in data:
            self._image_file_name = data["image_file_name"]

    @override
    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data["image_file_name"] = self._image_file_name
        return data

    @override
    def clone(self) -> "ImageLayer":
        new_layer = ImageLayer(self._image.copy())
        new_layer._image_file_name = self._image_file_name
        self._copy_common_fields_to(new_layer)
        return new_layer


class TextLayer(Layer):
    """Layer rendered from ASCII text using an 8x8 bitmap font."""

    @overload
    def __init__(self, text: str, font_name: str, color_name: str): ...

    @overload
    def __init__(self, image: QImage): ...

    def __init__(
        self,
        text_or_image: str | QImage,
        font_name: str | None = None,
        color_name: str | None = None,
    ):
        """Initializes the instance from rendered text or a pre-rendered ``QImage``.

        Args:
            text_or_image: Source text string or pre-rendered ``QImage``.
            font_name: Bitmap font path or Qt resource path when passing text.
            color_name: Hex color string when passing text.

        Raises:
            ValueError: If ``text_or_image`` fails to render with ``font_name``.
            TypeError: If ``text_or_image`` is neither ``str`` nor ``QImage``.
        """
        self._text: str | None = None
        self._font_name = font_name
        self._color_name = color_name

        if isinstance(text_or_image, QImage):
            image = text_or_image
        elif isinstance(text_or_image, str):
            if color_name is None:
                raise ValueError("color_name is required when creating TextLayer from text")
            image = image_utils.text_to_qimage(text_or_image, font_name, color_name)
            if image is None:
                raise ValueError(f"Invalid font: {font_name}")
            self._text = text_or_image
            self._font_name = font_name
        else:
            raise TypeError(f"Invalid type for text_or_image: {text_or_image}")
        super().__init__(image)

    @override
    def populate_from_dict(self, data: Mapping[str, Any]) -> None:
        super().populate_from_dict(data)
        if "text" in data:
            self._text = data["text"]
        if "font_name" in data:
            self._font_name = data["font_name"]
        if "color_name" in data:
            self._color_name = data["color_name"]

    @property
    def text(self) -> str | None:
        """Original text string, or None when constructed directly from an image."""
        return self._text

    @property
    def font_name(self) -> str | None:
        """Bitmap font path or resource name, or None if unset."""
        return self._font_name

    @property
    def color_name(self) -> str | None:
        """Hex color string used to render the text, or None if unset."""
        return self._color_name

    @color_name.setter
    def color_name(self, value: str | None) -> None:
        self._color_name = value

    @override
    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data["text"] = self._text
        data["font_name"] = self._font_name
        data["color_name"] = self._color_name
        return data

    @override
    def clone(self) -> "TextLayer":
        # Pass the image directly to avoid re-rendering text during cloning.
        new_layer = TextLayer(self._image.copy())
        new_layer._text = self._text
        new_layer._font_name = self._font_name
        new_layer._color_name = self._color_name
        self._copy_common_fields_to(new_layer)
        return new_layer
