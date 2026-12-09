# Pixem
# Copyright 2026 - Ricardo Quesada
"""Pixel-level image editor dialog for modifying layer artwork."""

import logging
import math
import sys
from collections import deque
from collections.abc import Iterator
from enum import IntEnum, auto
from typing import override

from PySide6.QtCore import (
    QEvent,
    QLineF,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QBrush,
    QColor,
    QFocusEvent,
    QGuiApplication,
    QIcon,
    QImage,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QUndoCommand,
    QUndoStack,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QColorDialog,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from image_utils import create_icon_from_svg, create_toolbar_glyph_icon
from viewport_zoom import (
    ViewportCamera2D,
    ViewportZoomController,
    draw_editor_desk_backdrop,
    wheel_event_pan_delta,
)

logger = logging.getLogger(__name__)

MIN_PIXEL_ZOOM_FACTOR = 1.0
MAX_PIXEL_ZOOM_FACTOR = 64.0
DEFAULT_PIXEL_ZOOM_FACTOR = 16.0
ZOOM_STEP_FACTOR = 1.25
ICON_SIZE = 22


def _bresenham_line(x0: int, y0: int, x1: int, y1: int) -> Iterator[tuple[int, int]]:
    """Yields inclusive integer coordinates along a 2D pixel segment.

    Args:
        x0: Starting pixel X coordinate.
        y0: Starting pixel Y coordinate.
        x1: Ending pixel X coordinate.
        y1: Ending pixel Y coordinate.

    Yields:
        ``(x, y)`` integer pixel pairs from ``(x0, y0)`` through ``(x1, y1)``.
    """
    dx = abs(x1 - x0)
    dy = abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    cx, cy = x0, y0
    while True:
        yield (cx, cy)
        if cx == x1 and cy == y1:
            break
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            cx += sx
        if e2 < dx:
            err += dx
            cy += sy


def _create_checkerboard_brush(size: int = 8) -> QBrush:
    """Builds a repeating light/dark checkerboard ``QBrush`` for transparent pixels."""
    pixmap = QPixmap(size * 2, size * 2)
    painter = QPainter(pixmap)
    light_color = QColor(240, 240, 240)
    dark_color = QColor(200, 200, 200)
    painter.fillRect(0, 0, size, size, light_color)
    painter.fillRect(size, size, size, size, light_color)
    painter.fillRect(size, 0, size, size, dark_color)
    painter.fillRect(0, size, size, size, dark_color)
    painter.end()
    return QBrush(pixmap)


def _extract_unique_colors(image: QImage) -> list[QColor]:
    """Returns sorted non-transparent unique colors found in an image."""
    colors: set[int] = set()
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            if color.alpha() > 0:
                colors.add(color.rgba())
    return [QColor.fromRgba(c) for c in sorted(colors)]


class EditImageCommand(QUndoCommand):
    """Local undo command for drawing strokes on the image."""

    def __init__(
        self,
        widget: "PixelImageWidget",
        old_image: QImage,
        new_image: QImage,
        description: str = "Draw",
    ):
        """Initializes the instance.

        Args:
            widget: Pixel image widget whose canvas is modified.
            old_image: Snapshot of the image before the stroke.
            new_image: Snapshot of the image after the stroke.
            description: Undo stack entry text.
        """
        super().__init__(description)
        self._widget = widget
        self._old_image = old_image.copy()
        self._new_image = new_image.copy()

    @override
    def undo(self) -> None:
        self._widget.set_image(self._old_image)

    @override
    def redo(self) -> None:
        self._widget.set_image(self._new_image)


class PixelImageWidget(QWidget):
    """A widget for editing a QImage at the pixel level."""

    color_picked = Signal(QColor)
    hover_position_changed = Signal(object, object)
    zoom_changed = Signal(float)

    class Tool(IntEnum):
        """Interactive drawing and sampling tools for the pixel canvas."""

        PENCIL = auto()
        ERASER = auto()
        COLOR_PICKER = auto()
        FLOOD_FILL = auto()
        COLOR_REPLACE = auto()

    def __init__(self, image: QImage, parent: QWidget | None = None):
        """Initializes the instance.

        Args:
            image: Initial raster image to display and edit.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._image = image.convertToFormat(QImage.Format.Format_ARGB32)
        self._camera = ViewportCamera2D(
            zoom=DEFAULT_PIXEL_ZOOM_FACTOR,
            min_zoom=MIN_PIXEL_ZOOM_FACTOR,
            max_zoom=MAX_PIXEL_ZOOM_FACTOR,
            content_w=self._image.width(),
            content_h=self._image.height(),
        )
        self._zoom_factor = self._camera.zoom
        self._tool = self.Tool.PENCIL
        self._active_color = QColor(Qt.GlobalColor.black)
        self._show_grid = True
        self._is_drawing = False
        self._image_before_stroke: QImage | None = None
        self._last_draw_pos: QPoint | None = None
        self._pan_last_pos: QPointF | None = None
        self._space_held = False
        self._hover_pos: QPoint | None = None
        self._cached_pixmap: QPixmap | None = None
        self._checkerboard_brush = _create_checkerboard_brush()

        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.updateGeometry()

    @property
    def zoom_factor(self) -> float:
        """Current magnification factor of the pixel editor canvas."""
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
        """Centers the image inside the pixel editor viewport."""
        self._camera.center_on(self._image.width(), self._image.height())
        self.update()

    def pan_by_pixels(self, dx_px: float, dy_px: float) -> None:
        """Pans the pixel editor view by ``(dx_px, dy_px)`` screen pixels."""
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
    def tool(self) -> Tool:
        """Currently active pixel editing tool."""
        return self._tool

    @property
    def active_color(self) -> QColor:
        """Currently selected brush/fill color."""
        return self._active_color

    def get_image(self) -> QImage:
        """Returns the current edited QImage."""
        return self._image

    def set_image(self, image: QImage) -> None:
        """Replaces the displayed image with an ARGB32 copy of `image`."""
        self._image = image.convertToFormat(QImage.Format.Format_ARGB32)
        self._invalidate_pixmap_cache()
        self.update()

    def _invalidate_pixmap_cache(self) -> None:
        self._cached_pixmap = None

    def set_tool(self, tool: Tool) -> None:
        """Sets the active pixel editing tool."""
        self._tool = tool
        self.update()

    def set_active_color(self, color: QColor) -> None:
        """Sets the active drawing color for the pencil tool."""
        self._active_color = color

    def set_show_grid(self, show: bool) -> None:
        """Shows or hides the pixel grid overlay."""
        self._show_grid = show
        self.update()

    def set_zoom_factor(
        self,
        target_zoom: float,
        anchor_viewport_pos: QPointF | None = None,
    ) -> None:
        """Sets the pixel editor zoom factor, anchored at ``anchor_viewport_pos``."""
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
        """Increases zoom factor by 25%, clamped at 64x."""
        self.set_zoom_factor(self._camera.zoom * ZOOM_STEP_FACTOR)

    def zoom_out(self) -> None:
        """Decreases zoom factor by 20%, clamped at 1x."""
        self.set_zoom_factor(self._camera.zoom / ZOOM_STEP_FACTOR)

    def zoom_reset(self) -> None:
        """Resets zoom to 16x and recenters the image."""
        self.set_zoom_factor(DEFAULT_PIXEL_ZOOM_FACTOR)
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
        """Scales the pixel editor zoom factor multiplicatively around an anchor."""
        self.set_zoom_factor(self._camera.zoom * multiplier, anchor_viewport_pos)

    @Slot(object)
    def smart_zoom(self, anchor_viewport_pos: QPointF | None = None) -> None:
        """Toggles between 16x and 32x pixel magnification around the cursor."""
        if abs(self._camera.zoom - DEFAULT_PIXEL_ZOOM_FACTOR) <= 0.5:
            self.set_zoom_factor(DEFAULT_PIXEL_ZOOM_FACTOR * 2.0, anchor_viewport_pos)
        else:
            self.set_zoom_factor(DEFAULT_PIXEL_ZOOM_FACTOR, anchor_viewport_pos)

    @override
    def sizeHint(self) -> QSize:
        return QSize(
            int(self._image.width() * self._camera.zoom),
            int(self._image.height() * self._camera.zoom),
        )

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

        # 1. Draw Desk Backdrop + Checkerboard inside Sprite Bounds
        draw_editor_desk_backdrop(painter, self, artboard_rect)
        self._draw_checkerboard(painter, artboard_rect)

        # 2. Draw Image
        painter.save()
        painter.translate(origin.x(), origin.y())
        painter.scale(zoom, zoom)
        if self._cached_pixmap is None:
            self._cached_pixmap = QPixmap.fromImage(self._image)
        painter.drawPixmap(0, 0, self._cached_pixmap)
        painter.restore()

        # 3. Draw Grid
        if self._show_grid:
            self._draw_grid(painter, event.rect(), origin)

        # 4. Draw Hover Cursor
        if self._hover_pos is not None:
            self._draw_hover_cursor(painter, origin, zoom)

        painter.end()

    def _draw_checkerboard(self, painter: QPainter, rect: QRectF) -> None:
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._checkerboard_brush)
        painter.drawRect(rect)
        painter.restore()

    def _draw_grid(self, painter: QPainter, clip_rect: QRect, origin: QPointF) -> None:
        painter.save()
        pen = QPen(QColor(100, 100, 100, 80), 1)
        pen.setCosmetic(True)
        painter.setPen(pen)
        w = self._image.width()
        h = self._image.height()
        zoom = self._camera.zoom
        ox = origin.x()
        oy = origin.y()
        min_x_px = ox
        max_x_px = ox + w * zoom
        min_y_px = oy
        max_y_px = oy + h * zoom
        x0 = max(0, math.floor((clip_rect.left() - ox) / zoom))
        x1 = min(w, math.ceil((clip_rect.right() + 1 - ox) / zoom))
        y0 = max(0, math.floor((clip_rect.top() - oy) / zoom))
        y1 = min(h, math.ceil((clip_rect.bottom() + 1 - oy) / zoom))

        lines = [
            QLineF(ox + x * zoom, min_y_px, ox + x * zoom, max_y_px) for x in range(x0, x1 + 1)
        ]
        lines.extend(
            QLineF(min_x_px, oy + y * zoom, max_x_px, oy + y * zoom) for y in range(y0, y1 + 1)
        )
        if lines:
            painter.drawLines(lines)
        painter.restore()

    def _draw_hover_cursor(self, painter: QPainter, origin: QPointF, zoom: float) -> None:
        if self._hover_pos is None:
            return
        painter.save()
        x = origin.x() + self._hover_pos.x() * zoom
        y = origin.y() + self._hover_pos.y() * zoom
        rect = QRectF(x, y, zoom, zoom)

        # Draw a thin black and white dashed rect around the hovered pixel
        pen = QPen(Qt.GlobalColor.black, 1)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawRect(rect)

        pen.setColor(Qt.GlobalColor.white)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawRect(rect)
        painter.restore()

    def _apply_tool_at_pixel(self, x: int, y: int) -> bool:
        if x < 0 or x >= self._image.width() or y < 0 or y >= self._image.height():
            return False

        if self._tool == self.Tool.PENCIL:
            self._image.setPixelColor(x, y, self._active_color)
            self._invalidate_pixmap_cache()
        elif self._tool == self.Tool.ERASER:
            self._image.setPixelColor(x, y, QColor(Qt.GlobalColor.transparent))
            self._invalidate_pixmap_cache()
        elif self._tool == self.Tool.COLOR_PICKER:
            color = self._image.pixelColor(x, y)
            self.color_picked.emit(color)
        return True

    def _apply_tool(self, pos: QPoint) -> None:
        if self._apply_tool_at_pixel(pos.x(), pos.y()):
            self.update()

    def _push_image_command(self, before: QImage, description: str) -> None:
        dialog = self.window()
        if isinstance(dialog, PixelEditorDialog):
            command = EditImageCommand(self, before, self._image.copy(), description)
            dialog.undo_stack.push(command)

    def _apply_flood_fill(self, x: int, y: int) -> None:
        width = self._image.width()
        height = self._image.height()
        if x < 0 or x >= width or y < 0 or y >= height:
            return
        target_rgba = self._image.pixel(x, y)
        if target_rgba == self._active_color.rgba():
            return

        before = self._image.copy()
        queue: deque[tuple[int, int]] = deque([(x, y)])
        self._image.setPixelColor(x, y, self._active_color)
        while queue:
            cx, cy = queue.popleft()
            for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                if (
                    0 <= nx < width
                    and 0 <= ny < height
                    and self._image.pixel(nx, ny) == target_rgba
                ):
                    self._image.setPixelColor(nx, ny, self._active_color)
                    queue.append((nx, ny))

        self._invalidate_pixmap_cache()
        self.update()
        self._push_image_command(before, "Flood Fill")

    def _apply_color_replace(self, x: int, y: int) -> None:
        width = self._image.width()
        height = self._image.height()
        if x < 0 or x >= width or y < 0 or y >= height:
            return
        target_rgba = self._image.pixel(x, y)
        new_rgba = self._active_color.rgba()
        if target_rgba == new_rgba:
            return

        before = self._image.copy()
        stride_px = self._image.bytesPerLine() // 4
        if (
            sys.byteorder == "little"
            and self._image.format() == QImage.Format.Format_ARGB32
            and stride_px >= width
        ):
            buf = memoryview(self._image.bits()).cast("I")
            for py in range(height):
                row_start = py * stride_px
                for offset in range(row_start, row_start + width):
                    if buf[offset] == target_rgba:
                        buf[offset] = new_rgba
        else:
            for py in range(height):
                for px in range(width):
                    if self._image.pixel(px, py) == target_rgba:
                        self._image.setPixelColor(px, py, self._active_color)

        self._invalidate_pixmap_cache()
        self.update()
        self._push_image_command(before, "Replace Color")

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and self._space_held
        ):
            self._pan_last_pos = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        # Right click acts as quick color picker
        if event.button() == Qt.MouseButton.RightButton:
            img_pt = self.screen_to_image(event.position())
            x = math.floor(img_pt.x())
            y = math.floor(img_pt.y())
            if 0 <= x < self._image.width() and 0 <= y < self._image.height():
                color = self._image.pixelColor(x, y)
                self.color_picked.emit(color)
                event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            img_pt = self.screen_to_image(event.position())
            x = math.floor(img_pt.x())
            y = math.floor(img_pt.y())
            if self._tool == self.Tool.FLOOD_FILL:
                self._apply_flood_fill(x, y)
                return
            if self._tool == self.Tool.COLOR_REPLACE:
                self._apply_color_replace(x, y)
                return
            self._is_drawing = True
            self._image_before_stroke = self._image.copy()
            self._last_draw_pos = QPoint(x, y)
            self._apply_tool(self._last_draw_pos)

    def _handle_pan_move(self, event: QMouseEvent) -> bool:
        is_panning = (event.buttons() & Qt.MouseButton.MiddleButton) or (
            (event.buttons() & Qt.MouseButton.LeftButton) and self._space_held
        )
        if not is_panning or self._pan_last_pos is None:
            return False
        delta = event.position() - self._pan_last_pos
        self.pan_by_pixels(delta.x(), delta.y())
        self._pan_last_pos = event.position()
        event.accept()
        return True

    def _update_hover_from_screen_pos(self, pos_px: QPointF) -> tuple[int, int]:
        img_pt = self.screen_to_image(pos_px)
        x = math.floor(img_pt.x())
        y = math.floor(img_pt.y())

        if 0 <= x < self._image.width() and 0 <= y < self._image.height():
            new_hover: QPoint | None = QPoint(x, y)
        else:
            new_hover = None

        if new_hover != self._hover_pos:
            self._hover_pos = new_hover
            if new_hover is None:
                self.hover_position_changed.emit(None, None)
            else:
                self.hover_position_changed.emit(new_hover.x(), new_hover.y())
        self.update()
        return (x, y)

    def _draw_stroke_to(self, x: int, y: int) -> None:
        if self._tool in (self.Tool.PENCIL, self.Tool.ERASER) and self._last_draw_pos is not None:
            changed = False
            for px, py in _bresenham_line(self._last_draw_pos.x(), self._last_draw_pos.y(), x, y):
                if self._apply_tool_at_pixel(px, py):
                    changed = True
            self._last_draw_pos = QPoint(x, y)
            if changed:
                self.update()
            return
        self._apply_tool(QPoint(x, y))

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._handle_pan_move(event):
            return

        x, y = self._update_hover_from_screen_pos(event.position())

        if self._is_drawing and event.buttons() & Qt.MouseButton.LeftButton:
            self._draw_stroke_to(x, y)
            event.accept()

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

        if event.button() == Qt.MouseButton.LeftButton and self._is_drawing:
            self._is_drawing = False
            self._last_draw_pos = None
            if self._image_before_stroke is not None and self._image != self._image_before_stroke:
                dialog = self.window()
                if isinstance(dialog, PixelEditorDialog):
                    command = EditImageCommand(self, self._image_before_stroke, self._image)
                    dialog.undo_stack.push(command)
            self._image_before_stroke = None
            event.accept()

    @override
    def leaveEvent(self, event: QEvent) -> None:
        if self._hover_pos is not None:
            self._hover_pos = None
            self.hover_position_changed.emit(None, None)
            self.update()
        super().leaveEvent(event)

    @override
    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_in()
            event.accept()
            return
        if key == Qt.Key.Key_Minus:
            self.zoom_out()
            event.accept()
            return
        if key == Qt.Key.Key_0:
            self.zoom_reset()
            event.accept()
            return
        if key == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self._space_held = True
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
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
        self._last_draw_pos = None
        self.unsetCursor()
        super().focusOutEvent(event)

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


class PixelEditorDialog(QDialog):
    """A dialog for editing the pixel art of a layer."""

    def __init__(
        self,
        image: QImage,
        parent: QWidget | None = None,
        has_custom_routing: bool = True,
    ):
        """Initializes the instance.

        Args:
            image: Source layer image to edit.
            parent: Optional parent widget.
            has_custom_routing: Whether modifying pixels should prompt before
                regenerating custom partition routes on accept.
        """
        super().__init__(parent)
        self.setWindowTitle(self.tr("Pixel Editor"))

        self._original_image = image.convertToFormat(QImage.Format.Format_ARGB32)
        self._has_custom_routing = bool(has_custom_routing)
        self._undo_stack = QUndoStack(self)
        self._image_widget = PixelImageWidget(self._original_image, self)

        self._zoom_controller = ViewportZoomController(parent=self)
        self._zoom_controller.set_viewport(self._image_widget)
        self._zoom_controller.zoom_by.connect(self._image_widget.zoom_by)
        self._zoom_controller.pan_by.connect(self._image_widget._on_pan_by)
        self._zoom_controller.smart_zoom_requested.connect(self._image_widget.smart_zoom)
        self._zoom_controller.attach(self._image_widget)

        self._hover_coords: tuple[int | None, int | None] = (None, None)
        self._mode_actions: dict[PixelImageWidget.Tool, QAction] = {}
        self._tool_action_group = QActionGroup(self)
        self._tool_action_group.setExclusive(True)
        palette_group = self._build_palette_group()
        toolbar = self._build_toolbar()
        self._setup_layout(toolbar, palette_group)

        self._image_widget.color_picked.connect(self._on_color_picked)
        self._image_widget.hover_position_changed.connect(self._on_hover_position_changed)
        self._image_widget.zoom_changed.connect(self._on_zoom_changed)
        self._undo_stack.indexChanged.connect(self._on_undo_index_changed)
        # Populate palette after toolbar actions exist so initial selection triggers pencil.
        self._populate_palette()
        self._resize_dialog()

    def _build_palette_group(self) -> QGroupBox:
        palette_group = QGroupBox(self.tr("Color Palette"))
        palette_layout = QVBoxLayout()
        self._palette_list = QListWidget()
        self._palette_list.setIconSize(QSize(16, 16))
        self._palette_list.itemSelectionChanged.connect(self._on_palette_selection_changed)

        self._add_color_button = QPushButton(self.tr("Add Color..."))
        self._add_color_button.setIcon(
            create_icon_from_svg(":/icons/svg/actions/list-add-symbolic.svg", ICON_SIZE)
        )
        self._add_color_button.clicked.connect(self._on_add_color_clicked)

        palette_layout.addWidget(self._palette_list)
        palette_layout.addWidget(self._add_color_button)
        palette_group.setLayout(palette_layout)
        return palette_group

    def _build_toolbar(self) -> QToolBar:
        toolbar = QToolBar()
        tools = (
            (PixelImageWidget.Tool.PENCIL, self.tr("Pencil"), "draw-freehand-symbolic.svg", "P"),
            (PixelImageWidget.Tool.ERASER, self.tr("Eraser"), "draw-eraser-symbolic.svg", "E"),
            (
                PixelImageWidget.Tool.COLOR_PICKER,
                self.tr("Eyedropper"),
                "color-picker-symbolic.svg",
                "I",
            ),
        )

        for tool_type, name, icon_name, shortcut in tools:
            icon = create_icon_from_svg(f":/icons/svg/actions/{icon_name}", ICON_SIZE)
            action = QAction(icon, name, self)
            action.setShortcut(QKeySequence(shortcut))
            action.setToolTip(f"{name} ({shortcut})")
            action.setCheckable(True)
            action.setData(tool_type)
            action.triggered.connect(self._on_tool_action_triggered)
            self._tool_action_group.addAction(action)
            toolbar.addAction(action)
            self._mode_actions[tool_type] = action

        self._flood_fill_action = QAction(
            create_toolbar_glyph_icon("flood_fill", ICON_SIZE),
            self.tr("Flood Fill"),
            self,
        )
        self._flood_fill_action.setShortcut(QKeySequence("G"))
        self._flood_fill_action.setToolTip(self.tr("Flood Fill (G)"))
        self._flood_fill_action.setCheckable(True)
        self._flood_fill_action.setData(PixelImageWidget.Tool.FLOOD_FILL)
        self._flood_fill_action.triggered.connect(self._on_tool_action_triggered)
        self._tool_action_group.addAction(self._flood_fill_action)
        toolbar.addAction(self._flood_fill_action)
        self._mode_actions[PixelImageWidget.Tool.FLOOD_FILL] = self._flood_fill_action

        self._color_replace_action = QAction(
            create_toolbar_glyph_icon("color_replace", ICON_SIZE),
            self.tr("Replace Color"),
            self,
        )
        self._color_replace_action.setShortcut(QKeySequence("R"))
        self._color_replace_action.setToolTip(self.tr("Replace Color (R)"))
        self._color_replace_action.setCheckable(True)
        self._color_replace_action.setData(PixelImageWidget.Tool.COLOR_REPLACE)
        self._color_replace_action.triggered.connect(self._on_tool_action_triggered)
        self._tool_action_group.addAction(self._color_replace_action)
        toolbar.addAction(self._color_replace_action)
        self._mode_actions[PixelImageWidget.Tool.COLOR_REPLACE] = self._color_replace_action

        self._mode_actions[PixelImageWidget.Tool.PENCIL].setChecked(True)
        toolbar.addSeparator()

        zoom_in_action = QAction(
            create_icon_from_svg(":/icons/svg/actions/zoom-in-symbolic.svg", ICON_SIZE),
            self.tr("Zoom In"),
            self,
        )
        zoom_in_action.setShortcut(QKeySequence.StandardKey.ZoomIn)
        zoom_in_action.triggered.connect(self._image_widget.zoom_in)
        toolbar.addAction(zoom_in_action)

        zoom_out_action = QAction(
            create_icon_from_svg(":/icons/svg/actions/zoom-out-symbolic.svg", ICON_SIZE),
            self.tr("Zoom Out"),
            self,
        )
        zoom_out_action.setShortcut(QKeySequence.StandardKey.ZoomOut)
        zoom_out_action.triggered.connect(self._image_widget.zoom_out)
        toolbar.addAction(zoom_out_action)

        self._zoom_reset_action = QAction(
            QIcon.fromTheme("zoom-original"),
            self.tr("Reset Zoom"),
            self,
        )
        self._zoom_reset_action.setShortcut(QKeySequence("Ctrl+0"))
        self._zoom_reset_action.setToolTip(self.tr("Reset Zoom (0 / Ctrl+0)"))
        self._zoom_reset_action.triggered.connect(self._image_widget.zoom_reset)
        toolbar.addAction(self._zoom_reset_action)

        self._zoom_fit_action = QAction(
            create_toolbar_glyph_icon("zoom_fit", ICON_SIZE),
            self.tr("Zoom to Fit"),
            self,
        )
        self._zoom_fit_action.setShortcut(QKeySequence("Ctrl+9"))
        self._zoom_fit_action.setToolTip(self.tr("Zoom to Fit (Ctrl+9)"))
        self._zoom_fit_action.triggered.connect(self._on_zoom_fit)
        toolbar.addAction(self._zoom_fit_action)

        show_grid_action = QAction(
            create_icon_from_svg(":/icons/svg/actions/show-grid-symbolic.svg", ICON_SIZE),
            self.tr("Show Grid"),
            self,
        )
        show_grid_action.setCheckable(True)
        show_grid_action.setChecked(True)
        show_grid_action.toggled.connect(self._image_widget.set_show_grid)
        toolbar.addAction(show_grid_action)
        self._show_grid_action = show_grid_action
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

    def _setup_layout(self, toolbar: QToolBar, palette_group: QGroupBox) -> None:
        self._status_label = QLabel()
        self._update_status_label()

        button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)

        bottom_layout = QHBoxLayout()
        bottom_layout.setContentsMargins(10, 0, 10, 0)
        bottom_layout.addWidget(self._status_label, 1)
        bottom_layout.addWidget(button_box)

        image_palette_layout = QHBoxLayout()
        image_palette_layout.addWidget(self._image_widget, 1)
        image_palette_layout.addWidget(palette_group, 0)

        main_layout = QVBoxLayout()
        main_layout.setContentsMargins(0, 0, 0, 10)
        main_layout.addWidget(toolbar)
        main_layout.addLayout(image_palette_layout)
        main_layout.addLayout(bottom_layout)
        self.setLayout(main_layout)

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
    def _on_zoom_fit(self) -> None:
        self._image_widget.zoom_fit(self._image_widget.size())

    @Slot(int)
    def _on_undo_index_changed(self, _index: int) -> None:
        self._sync_palette_with_image()

    def _sync_palette_with_image(self) -> None:
        active_color = self._image_widget.active_color
        with QSignalBlocker(self._palette_list):
            self._palette_list.clear()
            selected_item: QListWidgetItem | None = None
            for color in _extract_unique_colors(self._image_widget.get_image()):
                item = self._add_color_to_palette_widget(color)
                if color == active_color:
                    selected_item = item
            if selected_item is not None:
                self._palette_list.setCurrentItem(selected_item)

    @property
    def undo_stack(self) -> QUndoStack:
        """The local undo stack for pixel drawing operations."""
        return self._undo_stack

    def get_image(self) -> QImage:
        """Returns the current edited QImage from the canvas widget."""
        return self._image_widget.get_image()

    def _populate_palette(self) -> None:
        self._palette_list.clear()
        for color in _extract_unique_colors(self._image_widget.get_image()):
            self._add_color_to_palette_widget(color)

        if self._palette_list.count() > 0:
            self._palette_list.setCurrentRow(0)

    def _add_color_to_palette_widget(self, color: QColor) -> QListWidgetItem:
        for i in range(self._palette_list.count()):
            item = self._palette_list.item(i)
            if item.data(Qt.UserRole) == color:
                return item

        pixmap = QPixmap(16, 16)
        pixmap.fill(color)
        icon = QIcon(pixmap)

        hex_name = color.name(QColor.NameFormat.HexRgb).upper()
        item = QListWidgetItem(icon, hex_name)
        item.setData(Qt.UserRole, color)
        self._palette_list.addItem(item)
        return item

    @Slot()
    def _on_palette_selection_changed(self) -> None:
        item = self._palette_list.currentItem()
        if item:
            color = item.data(Qt.UserRole)
            self._image_widget.set_active_color(color)
            if self._image_widget.tool not in (
                PixelImageWidget.Tool.FLOOD_FILL,
                PixelImageWidget.Tool.COLOR_REPLACE,
            ):
                self._mode_actions[PixelImageWidget.Tool.PENCIL].trigger()

    @Slot()
    def _on_add_color_clicked(self) -> None:
        color = QColorDialog.getColor(parent=self)
        if color.isValid():
            item = self._add_color_to_palette_widget(color)
            self._palette_list.setCurrentItem(item)

    @Slot(QColor)
    def _on_color_picked(self, color: QColor) -> None:
        if color.alpha() == 0:
            # Eyedropping a transparent pixel activates the eraser.
            self._mode_actions[PixelImageWidget.Tool.ERASER].trigger()
        else:
            item = self._add_color_to_palette_widget(color)
            self._palette_list.setCurrentItem(item)
            self._mode_actions[PixelImageWidget.Tool.PENCIL].trigger()

    @Slot()
    def _on_tool_action_triggered(self) -> None:
        sender = self.sender()
        if not isinstance(sender, QAction):
            return
        for action in self._mode_actions.values():
            action.setChecked(False)
        sender.setChecked(True)
        tool: PixelImageWidget.Tool = sender.data()
        self._image_widget.set_tool(tool)

    @override
    def accept(self) -> None:
        if self._has_custom_routing and self._image_widget.get_image() != self._original_image:
            ret = QMessageBox.warning(
                self,
                self.tr("Regenerate Partitions?"),
                self.tr(
                    "Modifying the image pixels will completely regenerate all partitions and "
                    "discard any custom stitch routing you have set for this layer.\n\n"
                    "Are you sure you want to proceed?"
                ),
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if ret == QMessageBox.StandardButton.Cancel:
                return

        super().accept()

    @override
    def reject(self) -> None:
        if not self._undo_stack.isClean():
            ret = QMessageBox.question(
                self,
                self.tr("Unsaved Changes"),
                self.tr("You have unsaved pixel edits. Are you sure you want to discard them?"),
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if ret == QMessageBox.StandardButton.Cancel:
                return

        super().reject()

    def _resize_dialog(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        screen_geometry = screen.availableGeometry()
        max_width = int(screen_geometry.width() * 0.9)
        max_height = int(screen_geometry.height() * 0.9)

        viewport_budget = QSize(max(1024, max_width - 180), max(1024, max_height - 120))
        img = self._image_widget.get_image()
        if (
            img.width() * DEFAULT_PIXEL_ZOOM_FACTOR > viewport_budget.width()
            or img.height() * DEFAULT_PIXEL_ZOOM_FACTOR > viewport_budget.height()
        ):
            self._image_widget.zoom_fit(viewport_budget)

        width = self._image_widget.sizeHint().width() + 180
        height = self._image_widget.sizeHint().height() + 120

        width = min(width, max_width)
        height = min(height, max_height)

        self.setMinimumSize(400, 300)
        self.resize(width, height)
