# Pixem
# Copyright 2025 - Ricardo Quesada
"""Interactive partition route editor dialog."""

import logging
import math
import weakref
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from enum import IntEnum, auto
from itertools import pairwise
from types import MappingProxyType
from typing import TypeVar, override

from PySide6.QtCore import (
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QLineF,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QFocusEvent,
    QGuiApplication,
    QIcon,
    QImage,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QUndoCommand,
    QUndoStack,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QSizePolicy,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from image_utils import create_icon_from_svg, create_toolbar_glyph_icon
from partition import Partition
from path_finder import PathFinder
from preferences import get_global_preferences
from qt_gc_guard import dispose_dialog
from shape import Path, Point, Rect, Shape
from viewport_zoom import (
    ViewportCamera2D,
    ViewportZoomController,
    draw_editor_desk_backdrop,
    wheel_event_pan_delta,
)

PAINT_SCALE_FACTOR = 16
MIN_PARTITION_ZOOM_FACTOR = 0.25 * PAINT_SCALE_FACTOR
MAX_PARTITION_ZOOM_FACTOR = 4.0 * PAINT_SCALE_FACTOR
ZOOM_STEP_FACTOR = 1.25
ICON_SIZE = 22

logger = logging.getLogger(__name__)

_ActionKeyT = TypeVar("_ActionKeyT")
_ShapeKey = Rect | tuple[Point, ...]


def _shape_key(shape: Shape) -> _ShapeKey:
    """Returns a hashable key for a `Rect` or `Path` shape.

    `Rect` is a frozen dataclass and directly hashable, whereas `Path` is
    mutable and unhashable (`__hash__ = None`). Keying `Path` by an immutable
    tuple of its `Point` vertices enables O(1) membership lookups while
    preserving `Shape.__eq__` semantics.
    """
    if isinstance(shape, Rect):
        return shape
    if isinstance(shape, Path):
        return tuple(shape.path)
    raise TypeError(f"Unknown shape: {shape}")


def _merge_selected_first(selected: list[Shape], original: list[Shape]) -> list[Shape]:
    """Returns `selected` followed by all shapes in `original` not already included."""
    seen_keys: set[_ShapeKey] = {_shape_key(shape) for shape in selected}
    merged = list(selected)
    for shape in original:
        key = _shape_key(shape)
        if key not in seen_keys:
            seen_keys.add(key)
            merged.append(shape)
    return merged


def _remove_shapes_preserving_order(source: list[Shape], to_remove: list[Shape]) -> list[Shape]:
    """Returns `source` with one occurrence removed for each entry in `to_remove`."""
    if not to_remove:
        return list(source)
    remove_counts = Counter(_shape_key(shape) for shape in to_remove)
    remaining: list[Shape] = []
    for shape in source:
        key = _shape_key(shape)
        if remove_counts[key] > 0:
            remove_counts[key] -= 1
            continue
        remaining.append(shape)
    return remaining


def _format_shape_label(index: int, shape: Shape) -> str:
    """Formats a display label for a partition shape in the list widget."""
    if isinstance(shape, Rect):
        return f"{index} - Rect({shape.x}, {shape.y})"
    if isinstance(shape, Path):
        return f"{index} - Path({shape.path})"
    raise TypeError(f"Unknown shape: {shape}")


def _count_route_metrics(shapes: Sequence[Shape]) -> tuple[int, int, int]:
    """Returns ``(shape_count, bridge_count, jump_count)`` for a partition route."""
    bridge_count = sum(1 for shape in shapes if isinstance(shape, Path))
    jump_count = sum(
        1
        for prev_shape, curr_shape in pairwise(shapes)
        if isinstance(prev_shape, Rect)
        and isinstance(curr_shape, Rect)
        and max(abs(curr_shape.x - prev_shape.x), abs(curr_shape.y - prev_shape.y)) > 1
    )
    return len(shapes), bridge_count, jump_count


class UpdateShapesCommand(QUndoCommand):
    """Local undo command capturing shape order and selection updates."""

    def __init__(
        self,
        dialog: "PartitionDialog",
        description: str,
        old_selected: list[Shape],
        old_original: list[Shape],
        new_selected: list[Shape],
        new_original: list[Shape],
    ):
        """Initializes the instance.

        Args:
            dialog: Parent partition dialog owning the image widget and shape list.
            description: Undo stack description text.
            old_selected: Selected shapes before the edit.
            old_original: Full ordered shape list before the edit.
            new_selected: Selected shapes after the edit.
            new_original: Full ordered shape list after the edit.
        """
        super().__init__(description)
        self._dialog = dialog
        self._old_selected = list(old_selected)
        self._old_original = list(old_original)
        self._new_selected = list(new_selected)
        self._new_original = list(new_original)

    @override
    def undo(self) -> None:
        self._dialog._image_widget.set_original_shapes(self._old_original)
        self._dialog._image_widget._rebuild_cache()
        self._dialog._image_widget.set_selected_shapes(self._old_selected)
        self._dialog.update_shapes(self._old_selected, self._old_original)
        self._dialog._image_widget.update()

    @override
    def redo(self) -> None:
        self._dialog._image_widget.set_original_shapes(self._new_original)
        self._dialog._image_widget._rebuild_cache()
        self._dialog._image_widget.set_selected_shapes(self._new_selected)
        self._dialog.update_shapes(self._new_selected, self._new_original)
        self._dialog._image_widget.update()


class ImageWidget(QWidget):
    """Canvas widget for painting and path-editing partition shapes."""

    hover_position_changed = Signal(object, object)
    zoom_changed = Signal(float)

    class PrimitiveMode(IntEnum):
        """Supported geometric primitive types for partition editing."""

        RECT = auto()
        LINE = auto()

    class CoordMode(IntEnum):
        """Brush operation indicating whether coordinates are added or removed."""

        ADD = auto()
        REMOVE = auto()

    class EditMode(IntEnum):
        """Active interactive editing mode within the partition editor."""

        PAINT = auto()
        ADD_MANUAL_PATH = auto()
        ADD_AUTO_PATH = auto()
        SELECT = auto()

    _MODE_SHORTCUTS: Mapping[int, EditMode] = MappingProxyType(
        {
            Qt.Key.Key_P: EditMode.PAINT,
            Qt.Key.Key_S: EditMode.SELECT,
            Qt.Key.Key_A: EditMode.ADD_AUTO_PATH,
            Qt.Key.Key_M: EditMode.ADD_MANUAL_PATH,
        }
    )

    class CornerPosition(IntEnum):
        """Pixel corner snap anchor used when adding manual path vertices."""

        TOP_LEFT = auto()
        TOP_RIGHT = auto()
        BOTTOM_LEFT = auto()
        BOTTOM_RIGHT = auto()

    def __init__(
        self,
        partition_dialog: "PartitionDialog",
        image: QImage,
        shapes: list[Shape],
        partition_color_str: str,
    ):
        """Initializes the instance.

        Args:
            partition_dialog: Owning partition dialog coordinating undo and list state.
            image: Backing layer image for color validation and display.
            shapes: Initial ordered list of `Rect` and `Path` shapes in the partition.
            partition_color_str: Hex color string (`#RRGGBB`) for this partition, or empty.
        """
        super().__init__()
        # Store a weakref to avoid a strong cycle between PartitionDialog and ImageWidget.
        self._partition_dialog_ref: weakref.ref[PartitionDialog] = weakref.ref(partition_dialog)
        self._image = image
        self._pixmap = QPixmap.fromImage(self._image)
        self._path_finder = PathFinder(image)
        self._original_shapes = shapes
        self._selected_shapes: list[Shape] = []
        self._selected_keys: set[_ShapeKey] = set()
        self._undo_old_original: list[Shape] = []
        self._undo_old_selected: list[Shape] = []

        if partition_color_str:
            self._partition_color = int(partition_color_str.lstrip("#"), 16)
        else:
            self._partition_color = -1

        self.setMinimumSize(self._image.size())

        self._cached_rects_dict: dict[tuple[int, int], QRect] = {}
        self._cached_paths_dict: dict[tuple[Point, ...], QPainterPath] = {}
        self._original_keys: set[_ShapeKey] = set()
        self._cached_all_rects: list[QRect] = []
        self._cached_all_paths: list[QPainterPath] = []
        self._rebuild_cache()

        self._cached_selected_rects: list[QRect] = []
        self._cached_selected_paths: list[QPainterPath] = []
        self._current_building_path: list[Point] = []
        self._auto_path_points: list[tuple[int, int]] = []

        self._edit_mode = self.EditMode.PAINT
        self._corner_position = self.CornerPosition.TOP_LEFT
        self._coord_mode: ImageWidget.CoordMode = self.CoordMode.ADD
        self._show_grid = True

        prefs = get_global_preferences()
        self._background_color = QColor(prefs.get_partition_background_color_name())
        self._foreground_color = QColor(prefs.get_partition_foreground_color_name())

        self._camera = ViewportCamera2D(
            zoom=PAINT_SCALE_FACTOR,
            min_zoom=MIN_PARTITION_ZOOM_FACTOR,
            max_zoom=MAX_PARTITION_ZOOM_FACTOR,
            content_w=image.width(),
            content_h=image.height(),
        )
        self._zoom_factor: float = self._camera.zoom
        self._pan_last_pos: QPointF | None = None
        self._space_held = False
        self._hover_pos: QPoint | None = None
        self._is_painting = False

        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.updateGeometry()

    @property
    def zoom_factor(self) -> float:
        """Current magnification factor of the partition editor canvas."""
        return self._camera.zoom

    @property
    def view_center(self) -> QPointF:
        """Image-pixel coordinate currently centered in the viewport."""
        return QPointF(self._camera.view_center)

    def set_view_center(self, center: QPointF) -> None:
        """Centers the camera on ``center`` in image pixels within generous overscroll bounds."""
        if self._camera.set_view_center(center, self._image.width(), self._image.height()):
            self.update()

    def center_view(self) -> None:
        """Centers the image inside the partition editor viewport."""
        self._camera.center_on(self._image.width(), self._image.height())
        self.update()

    def pan_by_pixels(self, dx_px: float, dy_px: float) -> None:
        """Pans the partition editor view by ``(dx_px, dy_px)`` screen pixels."""
        if self._camera.pan_by_pixels(dx_px, dy_px, self._image.width(), self._image.height()):
            self.update()

    @Slot(float, float)
    def _on_pan_by(self, dx_px: float, dy_px: float) -> None:
        self.pan_by_pixels(dx_px, dy_px)

    def screen_to_image(self, pos_px: QPointF) -> QPointF:
        """Maps widget pixel coordinates into image pixel coordinates."""
        return self._camera.screen_to_image(pos_px, float(self.width()), float(self.height()))

    def image_to_screen(self, point_img: QPointF) -> QPointF:
        """Maps image pixel coordinates into widget pixel coordinates."""
        return self._camera.image_to_screen(point_img, float(self.width()), float(self.height()))

    @property
    def _partition_dialog(self) -> "PartitionDialog":
        """The owning ``PartitionDialog`` (raises RuntimeError if already destroyed)."""
        dialog = self._partition_dialog_ref()
        if dialog is None:
            raise RuntimeError("Owning PartitionDialog has already been destroyed.")
        return dialog

    def _rebuild_cache(self) -> None:
        old_rects = self._cached_rects_dict
        old_paths = self._cached_paths_dict
        self._cached_rects_dict = {}
        self._cached_paths_dict = {}
        self._original_keys = set()

        for shape in self._original_shapes:
            if isinstance(shape, Rect):
                coord = (shape.x, shape.y)
                self._cached_rects_dict[coord] = old_rects.get(coord) or QRect(
                    shape.x, shape.y, 1, 1
                )
                self._original_keys.add(shape)
            elif isinstance(shape, Path):
                point_list = shape.path
                if len(point_list) < 2:
                    continue
                path_key = tuple(point_list)
                cached_path = old_paths.get(path_key)
                if cached_path is None:
                    cached_path = QPainterPath()
                    cached_path.moveTo(point_list[0].x, point_list[0].y)
                    for point in point_list[1:]:
                        cached_path.lineTo(point.x, point.y)
                self._cached_paths_dict[path_key] = cached_path
                self._original_keys.add(path_key)

        self._cached_all_rects = list(self._cached_rects_dict.values())
        self._cached_all_paths = list(self._cached_paths_dict.values())

    def set_zoom_factor(
        self,
        target_zoom: float,
        anchor_viewport_pos: QPointF | None = None,
    ) -> None:
        """Sets the partition editor zoom factor, anchored at ``anchor_viewport_pos``."""
        changed = self._camera.set_zoom(
            target_zoom,
            float(self.width()),
            float(self.height()),
            float(self._image.width()),
            float(self._image.height()),
            anchor_viewport_pos,
        )
        if not changed:
            return
        self._zoom_factor = self._camera.zoom
        self.updateGeometry()
        self.update()
        self.zoom_changed.emit(self._zoom_factor)

    def zoom_in(self) -> None:
        """Increases the zoom factor by 25%, clamped at 4.0x default scale."""
        self.set_zoom_factor(self._camera.zoom * ZOOM_STEP_FACTOR)

    def zoom_out(self) -> None:
        """Decreases the zoom factor by 20%, clamped at 0.25x default scale."""
        self.set_zoom_factor(self._camera.zoom / ZOOM_STEP_FACTOR)

    def zoom_reset(self) -> None:
        """Resets zoom to `PAINT_SCALE_FACTOR` and recenters the image."""
        self.set_zoom_factor(PAINT_SCALE_FACTOR)
        self.center_view()

    def zoom_fit(self, viewport_size: QSize | None = None) -> None:
        """Fits the full image inside ``viewport_size`` (or current size) and recenters."""
        target = viewport_size if viewport_size is not None else self.size()
        fit_zoom = self._camera.compute_fit_zoom(
            float(target.width()),
            float(target.height()),
            float(self._image.width()),
            float(self._image.height()),
        )
        if fit_zoom is None:
            return
        self.set_zoom_factor(fit_zoom)
        self.center_view()

    @Slot(float, object, bool)
    def zoom_by(
        self,
        multiplier: float,
        anchor_viewport_pos: QPointF | None = None,
        _interactive: bool = False,
    ) -> None:
        """Scales the partition editor zoom factor multiplicatively around an anchor."""
        self.set_zoom_factor(self._camera.zoom * multiplier, anchor_viewport_pos)

    @Slot(object)
    def smart_zoom(self, anchor_viewport_pos: QPointF | None = None) -> None:
        """Toggles between default scale and 2x magnification around the cursor."""
        if abs(self._camera.zoom - PAINT_SCALE_FACTOR) <= 0.5:
            self.set_zoom_factor(2.0 * PAINT_SCALE_FACTOR, anchor_viewport_pos)
        else:
            self.set_zoom_factor(PAINT_SCALE_FACTOR, anchor_viewport_pos)

    @override
    def wheelEvent(self, event: QWheelEvent) -> None:
        pan_delta = wheel_event_pan_delta(event)
        if pan_delta is not None:
            dx, dy = pan_delta
            self.pan_by_pixels(dx, dy)
            self._update_hover_from_screen_pos(event.position())
            event.accept()
            return
        super().wheelEvent(event)

    @override
    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        is_shift_pressed = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        dialog_actions = self._partition_dialog._mode_actions

        target_mode = self._MODE_SHORTCUTS.get(key)
        if target_mode is not None:
            dialog_actions[target_mode].trigger()
            event.accept()
            return

        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_in()
            event.accept()
        elif key == Qt.Key.Key_Minus:
            self.zoom_out()
            event.accept()
        elif key in (Qt.Key.Key_0, Qt.Key.Key_1):
            self.zoom_reset()
            event.accept()
        elif key == Qt.Key.Key_Escape:
            if self._current_building_path:
                self._current_building_path = []
                self.update()
            else:
                self.set_selected_shapes([])
                self._partition_dialog.update_shapes([], self._original_shapes)
            event.accept()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._edit_mode == self.EditMode.ADD_MANUAL_PATH:
                self._finalize_current_manual_path()
            event.accept()
        elif (
            key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right)
            and is_shift_pressed
        ):
            self.handle_shift_selection(key)
            event.accept()
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.delete_selection()
            event.accept()
        elif key == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self._space_held = True
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
        else:
            super().keyPressEvent(event)

    @override
    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self._space_held = False
                if self._pan_last_pos is None:
                    self.unsetCursor()
            event.accept()
            return
        super().keyReleaseEvent(event)

    @override
    def focusOutEvent(self, event: QFocusEvent) -> None:
        self._space_held = False
        self._pan_last_pos = None
        self._is_painting = False
        self.unsetCursor()
        super().focusOutEvent(event)

    def handle_shift_selection(self, key: Qt.Key) -> None:
        """Updates ordered shape selection when Shift plus an arrow key is pressed.

        Args:
            key: Qt arrow key pressed alongside Shift.
        """
        old_original = list(self._original_shapes)
        old_selected = list(self._selected_shapes)

        new_selected = list(self._selected_shapes)
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Left):
            new_selected = new_selected[:-1]
        elif key in (Qt.Key.Key_Down, Qt.Key.Key_Right):
            selected_keys = {_shape_key(shape) for shape in new_selected}
            for shape in self._original_shapes:
                if _shape_key(shape) not in selected_keys:
                    new_selected.append(shape)
                    break

        new_original = _merge_selected_first(new_selected, self._original_shapes)

        if new_original != old_original or new_selected != old_selected:
            command = UpdateShapesCommand(
                self._partition_dialog,
                self.tr("Reorder Shapes"),
                old_selected,
                old_original,
                new_selected,
                new_original,
            )
            self._partition_dialog.undo_stack.push(command)
            self._partition_dialog.mark_dirty()

    def _update_shape(self, shape: Shape) -> None:
        key = _shape_key(shape)
        if isinstance(shape, Rect):
            in_partition = (shape.x, shape.y) in self._cached_rects_dict
        else:
            in_partition = key in self._original_keys
        if not in_partition:
            logger.debug("Coordinate outside of color: %s", shape)
            return

        if self._coord_mode == self.CoordMode.ADD:
            if key in self._selected_keys:
                return
            self._selected_shapes.append(shape)
            self._selected_keys.add(key)
            if isinstance(shape, Rect):
                self._cached_selected_rects.append(self._cached_rects_dict[(shape.x, shape.y)])
                self.update()
                return
        elif self._coord_mode == self.CoordMode.REMOVE:
            if key not in self._selected_keys:
                return
            self._selected_shapes.remove(shape)
            if not any(_shape_key(existing) == key for existing in self._selected_shapes):
                self._selected_keys.discard(key)
        else:
            logger.warning("Invalid coord mode: %s", self._coord_mode)
            return

        self._update_selected_shapes_cache()

    def _update_selected_shapes_cache(self) -> None:
        self._cached_selected_rects = []
        self._cached_selected_paths = []
        for shape in self._selected_shapes:
            if isinstance(shape, Rect):
                rect = self._cached_rects_dict.get((shape.x, shape.y))
                if rect is None:
                    rect = QRect(shape.x, shape.y, 1, 1)
                self._cached_selected_rects.append(rect)
            elif isinstance(shape, Path):
                point_list = shape.path
                if len(point_list) < 2:
                    continue
                path_key = tuple(point_list)
                path = self._cached_paths_dict.get(path_key)
                if path is None:
                    path = QPainterPath()
                    path.moveTo(point_list[0].x, point_list[0].y)
                    for point in point_list[1:]:
                        path.lineTo(point.x, point.y)
                self._cached_selected_paths.append(path)
            else:
                raise TypeError(f"Unknown shape: {shape}")
        self.update()

    def set_selected_shapes(self, shapes: Sequence[Shape]) -> None:
        """Sets the currently selected shapes and refreshes cached highlights."""
        self._selected_shapes = list(shapes)
        self._selected_keys = {_shape_key(shape) for shape in shapes}
        self._update_selected_shapes_cache()

    def set_original_shapes(self, shapes: Sequence[Shape]) -> None:
        """Updates the full ordered list of shapes and triggers a repaint."""
        self._original_shapes = list(shapes)
        self.update()

    def delete_selection(self) -> None:
        """Deletes currently selected shapes allowed by preferences via an undo command."""
        if not self._selected_shapes:
            return

        delete_point_enabled = get_global_preferences().get_delete_point_enabled()
        old_original = list(self._original_shapes)
        old_selected = list(self._selected_shapes)

        shapes_to_remove: list[Shape] = []
        for shape in self._selected_shapes:
            if isinstance(shape, Rect) and not delete_point_enabled:
                logger.info("Point deletion is disabled in preferences.")
                continue
            shapes_to_remove.append(shape)

        new_original = _remove_shapes_preserving_order(old_original, shapes_to_remove)

        if new_original != old_original:
            command = UpdateShapesCommand(
                self._partition_dialog,
                self.tr("Delete Selection"),
                old_selected,
                old_original,
                [],
                new_original,
            )
            self._partition_dialog.undo_stack.push(command)
            self._partition_dialog.mark_dirty()

    def set_edit_mode(self, mode: EditMode) -> None:
        """Switches the active editing mode and clears any in-progress path overlays."""
        if self._auto_path_points:
            self._auto_path_points = []
            self.update()
        if self._current_building_path:
            self._current_building_path = []
            self.update()
        self._edit_mode = mode

    def set_corner_position(self, position: CornerPosition) -> None:
        """Sets the pixel corner offset used when placing manual path vertices."""
        self._corner_position = position

    def set_show_grid(self, show: bool) -> None:
        """Shows or hides the pixel grid overlay."""
        self._show_grid = show
        self.update()

    def _draw_grid(self, painter: QPainter, clip_rect: QRect, origin: QPointF) -> None:
        painter.save()
        pen = QPen(QColor(100, 100, 100, 80), 1)
        pen.setCosmetic(True)
        painter.setPen(pen)

        w = self._image.width()
        h = self._image.height()
        zoom = self._camera.zoom
        x0 = max(0, math.floor((clip_rect.left() - origin.x()) / zoom))
        x1 = min(w, math.ceil((clip_rect.right() + 1 - origin.x()) / zoom))
        y0 = max(0, math.floor((clip_rect.top() - origin.y()) / zoom))
        y1 = min(h, math.ceil((clip_rect.bottom() + 1 - origin.y()) / zoom))

        lines = [QLineF(x, 0.0, x, float(h)) for x in range(x0, x1 + 1)]
        lines.extend(QLineF(0.0, y, float(w), y) for y in range(y0, y1 + 1))
        if lines:
            painter.drawLines(lines)
        painter.restore()

    def _draw_shapes(self, painter: QPainter) -> None:
        painter.setPen(QPen(Qt.GlobalColor.gray, 0.1, Qt.PenStyle.SolidLine))
        brush = painter.brush()
        brush.setStyle(Qt.BrushStyle.SolidPattern)
        brush.setColor(self._background_color)
        painter.setBrush(brush)
        painter.drawRects(self._cached_all_rects)

        painter.save()
        painter.setPen(QPen(self._background_color, 2.0 / self._zoom_factor, Qt.PenStyle.DotLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for path in self._cached_all_paths:
            painter.drawPath(path)
        painter.restore()

        painter.save()
        brush = painter.brush()
        brush.setColor(self._foreground_color)
        painter.setBrush(brush)
        painter.drawRects(self._cached_selected_rects)
        painter.restore()

        painter.save()
        painter.setPen(QPen(self._foreground_color, 4.0 / self._zoom_factor, Qt.PenStyle.DotLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for path in self._cached_selected_paths:
            painter.drawPath(path)
        painter.restore()

    def _draw_building_and_auto_paths(self, painter: QPainter) -> None:
        if self._current_building_path:
            painter.save()
            painter.setPen(
                QPen(self._foreground_color, 2.0 / self._zoom_factor, Qt.PenStyle.DashLine)
            )
            painter.setBrush(Qt.BrushStyle.NoBrush)

            path = QPainterPath()
            p0 = self._current_building_path[0]
            path.moveTo(p0.x, p0.y)
            for point in self._current_building_path[1:]:
                path.lineTo(point.x, point.y)
            painter.drawPath(path)

            painter.setBrush(self._foreground_color)
            radius = 4.0 / self._zoom_factor
            for point in self._current_building_path:
                painter.drawEllipse(QPointF(point.x, point.y), radius, radius)
            painter.restore()

        if self._auto_path_points:
            painter.save()
            painter.setBrush(Qt.GlobalColor.red)
            painter.setPen(Qt.NoPen)
            radius = 5.0 / self._zoom_factor
            for point in self._auto_path_points:
                painter.drawEllipse(QPointF(point[0] + 0.5, point[1] + 0.5), radius, radius)
            painter.restore()

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        zoom = self._camera.zoom
        origin = self._camera.viewport_origin_px(float(self.width()), float(self.height()))
        artboard_rect = QRectF(
            origin.x(),
            origin.y(),
            self._image.width() * zoom,
            self._image.height() * zoom,
        )
        draw_editor_desk_backdrop(painter, self, artboard_rect)

        painter.translate(origin.x(), origin.y())
        painter.scale(zoom, zoom)
        painter.drawPixmap(0, 0, self._pixmap)

        if self._show_grid:
            self._draw_grid(painter, event.rect(), origin)
        self._draw_shapes(painter)
        self._draw_building_and_auto_paths(painter)
        painter.end()

    def _next_insert_index(self, shapes_list: list[Shape]) -> int:
        if not self._selected_shapes:
            return len(shapes_list)
        first_index_by_key: dict[_ShapeKey, int] = {}
        for i, shape in enumerate(shapes_list):
            first_index_by_key.setdefault(_shape_key(shape), i)
        indices = [
            first_index_by_key[key]
            for shape in self._selected_shapes
            if (key := _shape_key(shape)) in first_index_by_key
        ]
        return max(indices) + 1 if indices else len(shapes_list)

    def _finalize_current_manual_path(self) -> None:
        if len(self._current_building_path) >= 2:
            new_path = Path(self._current_building_path)
            old_original = list(self._original_shapes)
            old_selected = list(self._selected_shapes)

            new_original = list(self._original_shapes)
            new_original.insert(self._next_insert_index(new_original), new_path)

            command = UpdateShapesCommand(
                self._partition_dialog,
                self.tr("Add Manual Path"),
                old_selected,
                old_original,
                list(self._selected_shapes),
                new_original,
            )
            self._partition_dialog.undo_stack.push(command)
            self._partition_dialog.mark_dirty()
        self._current_building_path = []
        self.update()

    def _handle_manual_path_click(self, event: QMouseEvent, x: float, y: float) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            if self._current_building_path:
                self._current_building_path.pop()
                self.update()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return

        px_x = math.floor(x)
        px_y = math.floor(y)
        if self._corner_position == ImageWidget.CornerPosition.TOP_RIGHT:
            px_x += 1
        elif self._corner_position == ImageWidget.CornerPosition.BOTTOM_LEFT:
            px_y += 1
        elif self._corner_position == ImageWidget.CornerPosition.BOTTOM_RIGHT:
            px_x += 1
            px_y += 1
        self._current_building_path.append(Point(px_x, px_y))
        self.update()

    def _handle_auto_path_click(self, event: QMouseEvent, x: float, y: float) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        px, py = math.floor(x), math.floor(y)
        pixel_color = self._path_finder.get_pixel_color(px, py)
        if pixel_color != self._partition_color:
            logger.debug(
                "Ignoring point: color=%#x != partition=%#x",
                pixel_color,
                self._partition_color,
            )
            return

        self._auto_path_points.append((px, py))
        self.update()

        if len(self._auto_path_points) < 2:
            return

        start_node, end_node = self._auto_path_points
        path_nodes = self._path_finder.find_shortest_pixel_path(
            self._partition_color, start_node, end_node, use_weights=True
        )
        if path_nodes:
            trimmed = self._path_finder.remove_redundant_points_from_start_and_end_nodes(path_nodes)
            new_path = Path(self._path_finder.simplify_path_to_points(trimmed))

            old_original = list(self._original_shapes)
            old_selected = list(self._selected_shapes)
            new_original = list(self._original_shapes)
            new_original.insert(self._next_insert_index(new_original), new_path)

            new_selected = list(self._selected_shapes)
            if new_path not in new_selected:
                new_selected.append(new_path)

            command = UpdateShapesCommand(
                self._partition_dialog,
                self.tr("Add Auto Path"),
                old_selected,
                old_original,
                new_selected,
                new_original,
            )
            self._partition_dialog.undo_stack.push(command)
            self._partition_dialog.mark_dirty()
            self._partition_dialog._mode_actions[self.EditMode.PAINT].trigger()

        self._auto_path_points = []
        self.update()

    def _update_hover_from_screen_pos(self, pos_px: QPointF) -> tuple[int, int]:
        img_pt = self.screen_to_image(pos_px)
        px = math.floor(img_pt.x())
        py = math.floor(img_pt.y())
        if 0 <= px < self._image.width() and 0 <= py < self._image.height():
            new_hover: QPoint | None = QPoint(px, py)
        else:
            new_hover = None

        if new_hover != self._hover_pos:
            self._hover_pos = new_hover
            if new_hover is None:
                self.hover_position_changed.emit(None, None)
            else:
                self.hover_position_changed.emit(new_hover.x(), new_hover.y())
        return (px, py)

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and self._space_held
        ):
            self._pan_last_pos = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if self._edit_mode not in (
            ImageWidget.EditMode.PAINT,
            ImageWidget.EditMode.ADD_MANUAL_PATH,
            ImageWidget.EditMode.ADD_AUTO_PATH,
        ):
            event.ignore()
            return

        if self._edit_mode == ImageWidget.EditMode.PAINT:
            self._undo_old_original = list(self._original_shapes)
            self._undo_old_selected = list(self._selected_shapes)

        event.accept()
        img_pt = self.screen_to_image(event.position())
        x = img_pt.x()
        y = img_pt.y()
        shape = Rect(math.floor(x), math.floor(y))

        if (shape.x, shape.y) not in self._cached_rects_dict and self._edit_mode not in (
            ImageWidget.EditMode.ADD_MANUAL_PATH,
            ImageWidget.EditMode.ADD_AUTO_PATH,
        ):
            event.ignore()
            return

        match self._edit_mode:
            case ImageWidget.EditMode.PAINT:
                self._is_painting = True
                self._coord_mode = (
                    self.CoordMode.ADD if event.button() == Qt.LeftButton else self.CoordMode.REMOVE
                )
                self._update_shape(shape)
            case ImageWidget.EditMode.ADD_MANUAL_PATH:
                self._handle_manual_path_click(event, x, y)
            case ImageWidget.EditMode.ADD_AUTO_PATH:
                self._handle_auto_path_click(event, x, y)

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        is_panning = (event.buttons() & Qt.MouseButton.MiddleButton) or (
            (event.buttons() & Qt.MouseButton.LeftButton) and self._space_held
        )
        if is_panning and self._pan_last_pos is not None:
            pos = event.position()
            delta = pos - self._pan_last_pos
            self.pan_by_pixels(delta.x(), delta.y())
            self._pan_last_pos = pos
            event.accept()
            return

        px, py = self._update_hover_from_screen_pos(event.position())

        if self._edit_mode != ImageWidget.EditMode.PAINT:
            event.ignore()
            return

        if not (
            self._is_painting
            or (event.buttons() & (Qt.MouseButton.LeftButton | Qt.MouseButton.RightButton))
        ):
            event.ignore()
            return

        event.accept()
        self._update_shape(Rect(px, py))

    @override
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton
            and self._pan_last_pos is not None
            and self._space_held
        ):
            self._pan_last_pos = None
            if self._space_held:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.unsetCursor()
            event.accept()
            return

        if self._edit_mode != ImageWidget.EditMode.PAINT:
            event.ignore()
            return

        self._is_painting = False
        event.accept()

        full_shapes = _merge_selected_first(self._selected_shapes, self._original_shapes)

        if (self._undo_old_original != full_shapes) or (
            self._undo_old_selected != self._selected_shapes
        ):
            new_selected = list(self._selected_shapes)

            # Restore lists temporarily so UpdateShapesCommand.redo() applies the new state.
            self._original_shapes = list(self._undo_old_original)
            self._selected_shapes = list(self._undo_old_selected)
            self._selected_keys = {_shape_key(shape) for shape in self._undo_old_selected}

            command = UpdateShapesCommand(
                self._partition_dialog,
                self.tr("Paint Partition"),
                self._undo_old_selected,
                self._undo_old_original,
                new_selected,
                full_shapes,
            )
            self._partition_dialog.undo_stack.push(command)
            self._partition_dialog.mark_dirty()

    @override
    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if self._edit_mode != ImageWidget.EditMode.ADD_MANUAL_PATH:
            event.ignore()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            self._finalize_current_manual_path()
            event.accept()

    @override
    def leaveEvent(self, event: QEvent) -> None:
        if self._hover_pos is not None:
            self._hover_pos = None
            self.hover_position_changed.emit(None, None)
        super().leaveEvent(event)

    @override
    def sizeHint(self) -> QSize:
        return QSize(
            int(self._image.size().width() * self._zoom_factor),
            int(self._image.size().height() * self._zoom_factor),
        )


_MODE_HINTS: Mapping[ImageWidget.EditMode, str] = MappingProxyType(
    {
        ImageWidget.EditMode.PAINT: "Paint (P): Left-drag adds pixels to front; Right-drag removes.",
        ImageWidget.EditMode.ADD_AUTO_PATH: (
            "Auto Path (A): Click start and end pixels to route a travel stitch."
        ),
        ImageWidget.EditMode.ADD_MANUAL_PATH: (
            "Manual Path (M): Click vertices, Right-click undoes, Enter/Double-click finishes."
        ),
        ImageWidget.EditMode.SELECT: (
            "Select (S): Drag list rows or Shift+Arrows to reorder; Del removes."
        ),
    }
)


class OptimizeRouteDialog(QDialog):
    """Modal options dialog for choosing automatic travel-path bridge policies.

    Attributes:
        use_covered_checkbox: Checkbox enabling travel paths under later-stitched
            partitions in the same layer.
        allow_foreign_checkbox: Checkbox allowing travel paths over
            already-stitched colors, ordered least-contrasting first.
    """

    def __init__(
        self,
        parent: QWidget | None,
        pixel_count: int,
        is_subset: bool,
        has_covered_colors: bool,
    ):
        """Initializes the optimize-route options dialog.

        Args:
            parent: Parent widget (typically the owning `PartitionDialog`).
            pixel_count: Number of `Rect` pixels targeted by optimization.
            is_subset: True when optimizing a user-selected subset of shapes.
            has_covered_colors: True when later-stitched partitions exist in the layer.
        """
        super().__init__(parent)
        self.setWindowTitle(self.tr("Optimize Stitch Route"))

        if is_subset:
            scope_text = (
                self.tr("Optimize 1 selected pixel")
                if pixel_count == 1
                else self.tr("Optimize {} selected pixels").format(pixel_count)
            )
        else:
            scope_text = (
                self.tr("Optimize the 1 pixel in this partition")
                if pixel_count == 1
                else self.tr("Optimize all {} pixels in this partition").format(pixel_count)
            )

        scope_label = QLabel(scope_text, self)

        self.use_covered_checkbox = QCheckBox(
            self.tr("Create automatic paths underneath later-stitched colors"),
            self,
        )
        self.use_covered_checkbox.setEnabled(has_covered_colors)
        self.use_covered_checkbox.setChecked(has_covered_colors)
        if has_covered_colors:
            self.use_covered_checkbox.setToolTip(
                self.tr("Hide travel paths beneath partitions that stitch after this one.")
            )
        else:
            self.use_covered_checkbox.setToolTip(
                self.tr("No later-stitched partitions in this layer")
            )

        self.allow_foreign_checkbox = QCheckBox(
            self.tr(
                "Create automatic paths over already-stitched colors (least-contrasting first)"
            ),
            self,
        )
        self.allow_foreign_checkbox.setChecked(False)
        self.allow_foreign_checkbox.setToolTip(
            self.tr(
                "Connect disconnected islands over already-stitched colors instead of "
                "jumping or trimming. Leaves a visible running stitch on top of completed "
                "embroidery, preferring the least-contrasting colors first."
            )
        )

        button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(scope_label)
        layout.addWidget(self.use_covered_checkbox)
        layout.addWidget(self.allow_foreign_checkbox)
        layout.addWidget(button_box)


class PartitionDialog(QDialog):
    """Modal dialog for editing, reordering, and optimizing partition stitch routes."""

    def __init__(
        self,
        image: QImage,
        partition: Partition,
        covered_colors: Collection[int] | None = None,
    ):
        """Initializes the instance.

        Args:
            image: Backing layer bitmap image.
            partition: Partition whose route and color are edited.
            covered_colors: Optional 24-bit RGB integers for later-stitched
                partitions in the same layer beneath which travel stitches may hide.
        """
        super().__init__()
        self.setWindowTitle(self.tr("Partition Editor"))
        shapes = partition.route
        self._covered_colors: frozenset[int] = frozenset(covered_colors or ())

        self._undo_stack = QUndoStack(self)
        self._image_widget = ImageWidget(self, image, shapes, partition.color or "")

        self._zoom_controller = ViewportZoomController(parent=self)
        self._zoom_controller.set_viewport(self._image_widget)
        self._zoom_controller.zoom_by.connect(self._image_widget.zoom_by)
        self._zoom_controller.pan_by.connect(self._image_widget._on_pan_by)
        self._zoom_controller.smart_zoom_requested.connect(self._image_widget.smart_zoom)
        self._zoom_controller.attach(self._image_widget)

        self._list_widget = QListWidget()
        self._list_widget.setUniformItemSizes(True)
        self._list_widget.installEventFilter(self)
        self._list_widget.viewport().installEventFilter(self)
        self._list_shapes: list[Shape] = []
        self._populate_list_widget(shapes)
        self._connect_list_widget()

        self._mode_actions: dict[ImageWidget.EditMode, QAction] = {}
        self._corner_actions: dict[ImageWidget.CornerPosition, QAction] = {}
        self._hover_coords: tuple[int | None, int | None] = (None, None)
        self._hint_label = QLabel()
        self._status_label = QLabel()

        self._edit_mode: ImageWidget.EditMode | None = None
        self._set_edit_mode(ImageWidget.EditMode.PAINT)
        self._is_dirty = False

        toolbar = self._build_toolbar()
        self._setup_layout(toolbar)
        self._image_widget.hover_position_changed.connect(self._on_hover_position_changed)
        self._image_widget.zoom_changed.connect(self._on_zoom_changed)
        self._resize_dialog()
        self._update_status_label()

    def _build_toolbar(self) -> QToolBar:
        toolbar = QToolBar()
        self._add_mode_actions(toolbar)
        toolbar.addSeparator()
        self._add_corner_actions(toolbar)
        toolbar.addSeparator()

        zoom_actions = (
            (self.tr("Zoom In"), "zoom-in", QKeySequence.StandardKey.ZoomIn, self._on_zoom_in),
            (
                self.tr("Zoom Out"),
                "zoom-out",
                QKeySequence.StandardKey.ZoomOut,
                self._on_zoom_out,
            ),
        )
        for text, icon_name, key_sequence, slot in zoom_actions:
            action = QAction(QIcon.fromTheme(icon_name), text, self)
            action.setShortcut(key_sequence)
            action.triggered.connect(slot)
            toolbar.addAction(action)

        self._action_zoom_reset = QAction(
            QIcon.fromTheme("zoom-original"),
            self.tr("Reset Zoom"),
            self,
        )
        self._action_zoom_reset.setShortcut(QKeySequence("Ctrl+0"))
        self._action_zoom_reset.setToolTip(self.tr("Reset Zoom (0 / Ctrl+0)"))
        self._action_zoom_reset.triggered.connect(self._on_zoom_reset)
        toolbar.addAction(self._action_zoom_reset)

        self._action_zoom_fit = QAction(
            create_toolbar_glyph_icon("zoom_fit", ICON_SIZE),
            self.tr("Zoom to Fit"),
            self,
        )
        self._action_zoom_fit.setShortcut(QKeySequence("Ctrl+9"))
        self._action_zoom_fit.setToolTip(self.tr("Zoom to Fit (Ctrl+9)"))
        self._action_zoom_fit.triggered.connect(self._on_zoom_fit)
        toolbar.addAction(self._action_zoom_fit)

        self._action_show_grid = QAction(
            create_icon_from_svg(":/icons/svg/actions/show-grid-symbolic.svg", ICON_SIZE),
            self.tr("Show Grid"),
            self,
        )
        self._action_show_grid.setCheckable(True)
        self._action_show_grid.setChecked(True)
        self._action_show_grid.toggled.connect(self._on_action_show_grid)
        toolbar.addAction(self._action_show_grid)

        self._action_optimize = QAction(
            create_icon_from_svg(":/icons/svg/actions/simplify-symbolic.svg", ICON_SIZE),
            self.tr("Optimize Route"),
            self,
        )
        self._action_optimize.setShortcut(QKeySequence("O"))
        self._action_optimize.setToolTip(self.tr("Optimize Stitch Route (O)"))
        self._action_optimize.triggered.connect(self._on_action_optimize)
        toolbar.addAction(self._action_optimize)
        toolbar.addSeparator()

        undo_action = self._undo_stack.createUndoAction(self, self.tr("Undo"))
        undo_action.setShortcut(QKeySequence.StandardKey.Undo)
        undo_action.setIcon(QIcon.fromTheme("edit-undo"))
        toolbar.addAction(undo_action)

        redo_action = self._undo_stack.createRedoAction(self, self.tr("Redo"))
        redo_action.setShortcut(QKeySequence.StandardKey.Redo)
        redo_action.setIcon(QIcon.fromTheme("edit-redo"))
        toolbar.addAction(redo_action)
        return toolbar

    def _add_mode_actions(self, toolbar: QToolBar) -> None:
        action_modes = (
            (ImageWidget.EditMode.PAINT, self.tr("Paint"), "draw-freehand-symbolic.svg", "P"),
            (
                ImageWidget.EditMode.ADD_AUTO_PATH,
                self.tr("Add Auto Path"),
                "rectangle-make-corners-sharp-symbolic.svg",
                "A",
            ),
            (
                ImageWidget.EditMode.ADD_MANUAL_PATH,
                self.tr("Add Manual Path"),
                "path-mode-polyline-symbolic.svg",
                "M",
            ),
            (ImageWidget.EditMode.SELECT, self.tr("Select"), "dialog-layers-symbolic.svg", "S"),
        )
        for mode_id, label, icon_file, shortcut in action_modes:
            icon = create_icon_from_svg(f":/icons/svg/actions/{icon_file}", ICON_SIZE)
            action = QAction(icon, label, self)
            action.setShortcut(QKeySequence(shortcut))
            action.setToolTip(f"{label} ({shortcut})")
            action.setCheckable(True)
            action.setData(mode_id)
            action.triggered.connect(self._on_action_edit_mode)
            toolbar.addAction(action)
            self._mode_actions[mode_id] = action
        self._mode_actions[ImageWidget.EditMode.PAINT].setChecked(True)

    def _add_corner_actions(self, toolbar: QToolBar) -> None:
        corner_positions = (
            (
                ImageWidget.CornerPosition.TOP_LEFT,
                self.tr("Top-Left"),
                "boundingbox_top_left-symbolic.svg",
            ),
            (
                ImageWidget.CornerPosition.TOP_RIGHT,
                self.tr("Top-Right"),
                "boundingbox_top_right-symbolic.svg",
            ),
            (
                ImageWidget.CornerPosition.BOTTOM_LEFT,
                self.tr("Bottom-Left"),
                "boundingbox_bottom_left-symbolic.svg",
            ),
            (
                ImageWidget.CornerPosition.BOTTOM_RIGHT,
                self.tr("Bottom-Right"),
                "boundingbox_bottom_right-symbolic.svg",
            ),
        )
        for pos_id, label, icon_file in corner_positions:
            icon = create_icon_from_svg(f":/icons/svg/actions/{icon_file}", ICON_SIZE)
            action = QAction(icon, label, self)
            action.setCheckable(True)
            action.setData(pos_id)
            action.setEnabled(False)
            action.triggered.connect(self._on_action_corner_position)
            toolbar.addAction(action)
            self._corner_actions[pos_id] = action
        self._corner_actions[ImageWidget.CornerPosition.TOP_LEFT].setChecked(True)

    def _setup_layout(self, toolbar: QToolBar) -> None:
        image_list_layout = QHBoxLayout()
        image_list_layout.addWidget(self._image_widget, 1)
        image_list_layout.addWidget(self._list_widget, 0)

        button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)

        footer_layout = QHBoxLayout()
        footer_layout.setContentsMargins(10, 0, 10, 0)
        footer_layout.addWidget(self._hint_label, 1)
        footer_layout.addWidget(self._status_label, 0)
        footer_layout.addWidget(button_box)

        main_layout = QVBoxLayout()
        main_layout.setContentsMargins(0, 0, 0, 10)
        main_layout.addWidget(toolbar)
        main_layout.addLayout(image_list_layout)
        main_layout.addLayout(footer_layout)
        self.setLayout(main_layout)

        self._toolbar = toolbar
        self._button_box = button_box
        self._image_list_layout = image_list_layout
        self._main_layout = main_layout

    @property
    def undo_stack(self) -> QUndoStack:
        """The local undo stack for partition edits."""
        return self._undo_stack

    def _connect_list_widget(self) -> None:
        self._list_widget.model().rowsMoved.connect(self._on_rows_moved)
        self._list_widget.itemSelectionChanged.connect(self._on_item_selection_changed)

    def _disconnect_list_widget(self) -> None:
        self._list_widget.model().rowsMoved.disconnect(self._on_rows_moved)
        self._list_widget.itemSelectionChanged.disconnect(self._on_item_selection_changed)

    def _populate_list_widget(self, shapes: list[Shape]) -> None:
        # Precondition: list widget signals must be disconnected.
        self._list_widget.setUpdatesEnabled(False)
        try:
            for i, shape in enumerate(shapes):
                item = QListWidgetItem(_format_shape_label(i, shape))
                item.setData(Qt.UserRole, shape)
                self._list_widget.addItem(item)
            self._list_shapes = list(shapes)
        finally:
            self._list_widget.setUpdatesEnabled(True)

    def set_edit_mode(self, mode: ImageWidget.EditMode) -> None:
        """Switches the active partition editing mode and updates toolbar state and hints."""
        for action_mode, action in self._mode_actions.items():
            action.setChecked(action_mode == mode)
        self._set_edit_mode(mode)

    def _set_edit_mode(self, mode: ImageWidget.EditMode) -> None:
        self._hint_label.setText(self.tr(_MODE_HINTS[mode]))
        if mode == self._edit_mode:
            return
        self._edit_mode = mode
        self._image_widget.set_edit_mode(mode)

        if mode == ImageWidget.EditMode.SELECT:
            self._list_widget.setDragDropMode(QListWidget.InternalMove)
            self._list_widget.setSelectionMode(QListWidget.ExtendedSelection)
        else:
            self._list_widget.setDragDropMode(QListWidget.NoDragDrop)
            self._list_widget.setSelectionMode(QListWidget.ContiguousSelection)

        self._enable_corner_actions(mode == ImageWidget.EditMode.ADD_MANUAL_PATH)

    def _enable_corner_actions(self, enabled: bool) -> None:
        for action in self._corner_actions.values():
            action.setEnabled(enabled)

    def _set_corner_position(self, position: ImageWidget.CornerPosition) -> None:
        self._image_widget.set_corner_position(position)

    def _select_exclusive_action(
        self,
        actions: dict[_ActionKeyT, QAction],
        setter: Callable[[_ActionKeyT], None],
    ) -> None:
        sender = self.sender()
        if not isinstance(sender, QAction) or sender not in actions.values():
            logger.warning("Unknown action: %s", sender)
            return
        for action in actions.values():
            action.setChecked(False)
        sender.setChecked(True)
        setter(sender.data())

    @Slot()
    def _on_zoom_in(self) -> None:
        self._image_widget.zoom_in()

    @Slot()
    def _on_zoom_out(self) -> None:
        self._image_widget.zoom_out()

    @Slot()
    def _on_zoom_reset(self) -> None:
        self._image_widget.zoom_reset()

    @Slot()
    def _on_zoom_fit(self) -> None:
        self._image_widget.zoom_fit(self._image_widget.size())

    def _update_status_label(self) -> None:
        x, y = self._hover_coords
        zoom_pct = round(self._image_widget.zoom_factor * 100)
        if x is not None and y is not None:
            self._status_label.setText(f"X: {x}, Y: {y} · {zoom_pct}%")
        else:
            self._status_label.setText(f"{zoom_pct}%")

    @Slot(object, object)
    def _on_hover_position_changed(self, x: int | None, y: int | None) -> None:
        self._hover_coords = (x, y)
        self._update_status_label()

    @Slot(float)
    def _on_zoom_changed(self, _zoom: float) -> None:
        self._update_status_label()

    @Slot()
    def _on_action_edit_mode(self, value: bool = False) -> None:
        self._select_exclusive_action(self._mode_actions, self._set_edit_mode)

    @Slot()
    def _on_action_corner_position(self, value: bool = False) -> None:
        self._select_exclusive_action(self._corner_actions, self._set_corner_position)

    @Slot(bool)
    def _on_action_show_grid(self, checked: bool) -> None:
        self._image_widget.set_show_grid(checked)

    def _resolve_optimize_target(
        self,
    ) -> tuple[list[Shape], list[Shape], int, list[Rect]]:
        """Resolves current shapes and target `Rect` pixels for optimization.

        Returns:
            Tuple `(old_original, old_selected, insert_index, rects)` where
            `insert_index` is the position in `old_original` of the first
            selected shape (or `0` when optimizing the whole partition), and
            `rects` contains the `Rect` items extracted from the target scope.
        """
        old_original = list(self._image_widget._original_shapes)
        old_selected = list(self._image_widget._selected_shapes)

        if old_selected:
            target_shapes = old_selected
            selected_keys = {_shape_key(shape) for shape in old_selected}
            insert_index = next(
                (i for i, shape in enumerate(old_original) if _shape_key(shape) in selected_keys),
                0,
            )
        else:
            target_shapes = old_original
            insert_index = 0

        rects = [s for s in target_shapes if isinstance(s, Rect)]
        return old_original, old_selected, insert_index, rects

    @Slot()
    def _on_action_optimize(self) -> None:
        """Prompts for bridge policy options and optimizes selected or all pixels."""
        _, old_selected, _, rects = self._resolve_optimize_target()
        # Skip opening the options modal when the partition or selection has no Rect pixels.
        if not rects:
            logger.info("No pixels (Rect shapes) selected for optimization.")
            return

        dialog = OptimizeRouteDialog(
            self,
            len(rects),
            is_subset=bool(old_selected),
            has_covered_colors=bool(self._covered_colors),
        )
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            use_covered = dialog.use_covered_checkbox.isChecked()
            allow_foreign = dialog.allow_foreign_checkbox.isChecked()
        finally:
            dispose_dialog(dialog)

        self.optimize_route(
            use_covered_colors=use_covered,
            allow_foreign_bridges=allow_foreign,
        )

    def optimize_route(
        self,
        *,
        use_covered_colors: bool = True,
        allow_foreign_bridges: bool = False,
    ) -> None:
        """Optimizes the stitch route for selected shapes, or all shapes when none are selected.

        Pushes an `UpdateShapesCommand` onto the local undo stack and marks the
        dialog dirty only when the resulting shape list differs from the current
        route.

        Args:
            use_covered_colors: Whether travel paths may route underneath
                later-stitched colors (`self._covered_colors`).
            allow_foreign_bridges: Whether travel paths may cross already-stitched
                colors (preferring least-contrasting colors first).
        """
        old_original, old_selected, insert_index, rects = self._resolve_optimize_target()
        if not rects:
            logger.info("No pixels (Rect shapes) selected for optimization.")
            return

        color = self._image_widget._partition_color
        covered = self._covered_colors if use_covered_colors else frozenset()
        new_sub_route = self._image_widget._path_finder.optimize_route(
            color,
            rects,
            covered_colors=covered,
            allow_foreign_bridges=allow_foreign_bridges,
        )

        if old_selected:
            # Remove all previously selected shapes (including old Paths) and splice
            # the newly optimized sub-route back at the first selected slot.
            new_original = _remove_shapes_preserving_order(old_original, old_selected)
            new_original[insert_index:insert_index] = new_sub_route
            new_selected = list(new_sub_route)
        else:
            new_original = new_sub_route
            new_selected = list(new_sub_route)

        if new_original != old_original:
            command = UpdateShapesCommand(
                self,
                self.tr("Optimize Route"),
                old_selected,
                old_original,
                new_selected,
                new_original,
            )
            self._undo_stack.push(command)
            self.mark_dirty()
            before_shapes, before_bridges, before_jumps = _count_route_metrics(old_original)
            after_shapes, after_bridges, after_jumps = _count_route_metrics(new_original)
            self._hint_label.setText(
                self.tr(
                    "Optimized route: {} -> {} shapes (bridges: {} -> {}, jumps: {} -> {})."
                ).format(
                    before_shapes,
                    after_shapes,
                    before_bridges,
                    after_bridges,
                    before_jumps,
                    after_jumps,
                )
            )
        else:
            self._hint_label.setText(self.tr("Route is already optimal."))

    @Slot()
    def _on_rows_moved(self, parent: object, start: int, end: int, destination: object) -> None:
        new_shapes = [
            self._list_widget.item(row).data(Qt.UserRole)
            for row in range(self._list_widget.count())
        ]

        old_original = list(self._image_widget._original_shapes)
        old_selected = list(self._image_widget._selected_shapes)

        if old_original != new_shapes:
            # Force update_shapes to refresh row index labels after Qt drag-and-drop.
            self._list_shapes = []
            command = UpdateShapesCommand(
                self,
                self.tr("Reorder Shapes"),
                old_selected,
                old_original,
                old_selected,
                new_shapes,
            )
            self.undo_stack.push(command)
            self.mark_dirty()

    @Slot()
    def _on_item_selection_changed(self) -> None:
        selected_shapes: list[Shape] = []
        for selection_range in self._list_widget.selectionModel().selection():
            for row in range(selection_range.top(), selection_range.bottom() + 1):
                item = self._list_widget.item(row)
                if item is not None:
                    selected_shapes.append(item.data(Qt.UserRole))
        self._image_widget.set_selected_shapes(selected_shapes)

    def mark_dirty(self) -> None:
        """Marks the partition editor as having unsaved route modifications."""
        self._is_dirty = True

    @override
    def reject(self) -> None:
        if not self._undo_stack.isClean():
            ret = QMessageBox.question(
                self,
                self.tr("Unsaved Changes"),
                self.tr("You have unsaved changes. Are you sure you want to discard them?"),
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if ret == QMessageBox.StandardButton.Cancel:
                return

        super().reject()

    def _apply_list_selection(self, selected_shapes: list[Shape], full_shapes: list[Shape]) -> None:
        """Applies `selected_shapes` to the list widget via contiguous row ranges."""
        selection_model = self._list_widget.selectionModel()
        if not selected_shapes:
            selection_model.clearSelection()
            return

        model = self._list_widget.model()
        selected_keys = {_shape_key(shape) for shape in selected_shapes}
        selection = QItemSelection()
        range_start = -1
        latest_selected_row = -1

        for i, shape in enumerate(full_shapes):
            if _shape_key(shape) in selected_keys:
                if range_start == -1:
                    range_start = i
                latest_selected_row = i
            elif range_start != -1:
                selection.select(model.index(range_start, 0), model.index(i - 1, 0))
                range_start = -1

        if range_start != -1:
            selection.select(model.index(range_start, 0), model.index(len(full_shapes) - 1, 0))

        selection_model.select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        if latest_selected_row >= 0:
            selection_model.setCurrentIndex(
                model.index(latest_selected_row, 0),
                QItemSelectionModel.SelectionFlag.Current,
            )

    def update_shapes(self, selected_shapes: Sequence[Shape], full_shapes: Sequence[Shape]) -> None:
        """Synchronizes the shape list widget with updated selection and route order.

        Args:
            selected_shapes: Shapes currently highlighted in the editor.
            full_shapes: Complete ordered list of shapes in the partition.
        """
        self._disconnect_list_widget()
        self._list_widget.setUpdatesEnabled(False)
        try:
            model = self._list_widget.model()
            prev_count = self._list_widget.count()
            new_count = len(full_shapes)
            can_diff = len(self._list_shapes) == prev_count

            if prev_count > new_count:
                model.removeRows(new_count, prev_count - new_count)
                existing_count = new_count
            else:
                existing_count = prev_count

            for i, shape in enumerate(full_shapes):
                if i < existing_count:
                    if can_diff and (
                        self._list_shapes[i] is shape
                        or (isinstance(shape, Rect) and self._list_shapes[i] == shape)
                    ):
                        continue
                    item = self._list_widget.item(i)
                    item.setText(_format_shape_label(i, shape))
                    item.setData(Qt.UserRole, shape)
                else:
                    item = QListWidgetItem(_format_shape_label(i, shape))
                    item.setData(Qt.UserRole, shape)
                    self._list_widget.addItem(item)

            self._list_shapes = list(full_shapes)
            self._apply_list_selection(selected_shapes, full_shapes)
        finally:
            self._list_widget.setUpdatesEnabled(True)
            self._connect_list_widget()

    def get_route(self) -> Sequence[Shape]:
        """Returns the current ordered shape route from the list widget."""
        return [
            self._list_widget.item(i).data(Qt.UserRole) for i in range(self._list_widget.count())
        ]

    @override
    def eventFilter(self, source: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.KeyPress
            and source is self._list_widget
            and isinstance(event, QKeyEvent)
        ):
            key = event.key()
            is_shift_pressed = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)

            if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                self._image_widget.delete_selection()
                return True
            if (
                key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right)
                and is_shift_pressed
            ):
                self._image_widget.handle_shift_selection(key)
                return True
        elif (
            event.type() == QEvent.Type.MouseButtonPress
            and (source is self._list_widget or source is self._list_widget.viewport())
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.RightButton
        ):
            item = self._list_widget.itemAt(event.position().toPoint())
            if item:
                row = self._list_widget.row(item)
                self._disconnect_list_widget()

                top_index = self._list_widget.model().index(0, 0)
                bottom_index = self._list_widget.model().index(row, 0)
                selection = QItemSelection(top_index, bottom_index)

                self._list_widget.selectionModel().select(
                    selection, QItemSelectionModel.ClearAndSelect
                )
                self._list_widget.selectionModel().setCurrentIndex(
                    bottom_index, QItemSelectionModel.Current
                )
                self._on_item_selection_changed()
                self._connect_list_widget()
                return True
        return super().eventFilter(source, event)

    def _resize_dialog(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        screen_geometry = screen.availableGeometry()
        max_width = int(screen_geometry.width() * 0.9)
        max_height = int(screen_geometry.height() * 0.9)

        main_margins = self._main_layout.contentsMargins()
        row_margins = self._image_list_layout.contentsMargins()

        non_image_w = (
            self._list_widget.sizeHint().width()
            + max(0, self._image_list_layout.spacing())
            + row_margins.left()
            + row_margins.right()
            + main_margins.left()
            + main_margins.right()
        )
        footer_h = max(
            self._hint_label.sizeHint().height(),
            self._status_label.sizeHint().height(),
            self._button_box.sizeHint().height(),
        )
        non_image_h = (
            self._toolbar.sizeHint().height()
            + footer_h
            + 2 * max(0, self._main_layout.spacing())
            + row_margins.top()
            + row_margins.bottom()
            + main_margins.top()
            + main_margins.bottom()
        )

        viewport_budget = QSize(
            max(1024, max_width - non_image_w),
            max(1024, max_height - non_image_h),
        )
        img_size = self._image_widget._image.size()
        if (
            img_size.width() * PAINT_SCALE_FACTOR > viewport_budget.width()
            or img_size.height() * PAINT_SCALE_FACTOR > viewport_budget.height()
        ):
            self._image_widget.zoom_fit(viewport_budget)

        width = self._image_widget.sizeHint().width() + non_image_w
        height = (
            max(self._image_widget.sizeHint().height(), self._list_widget.sizeHint().height())
            + non_image_h
        )

        self.resize(min(width, max_width), min(height, max_height))
