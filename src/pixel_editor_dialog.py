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
    QPalette,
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
    QScrollArea,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from image_utils import create_icon_from_svg, create_toolbar_glyph_icon
from viewport_zoom import ViewportZoomController, apply_anchored_scroll_zoom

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
        self._zoom_factor = 16.0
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
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._update_widget_size()

    @property
    def zoom_factor(self) -> float:
        """Current magnification factor of the pixel editor canvas."""
        return self._zoom_factor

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

    def _find_parent_scroll_area(self) -> QScrollArea | None:
        widget: object = self
        while widget is not None and not isinstance(widget, QScrollArea):
            widget = widget.parent() if isinstance(widget, QWidget) else None
        return widget

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom_factor = zoom
        self._update_widget_size()
        self.zoom_changed.emit(zoom)

    def set_zoom_factor(
        self,
        target_zoom: float,
        anchor_viewport_pos: QPointF | None = None,
    ) -> None:
        """Sets the pixel editor zoom factor, anchored at ``anchor_viewport_pos``."""
        if not math.isfinite(target_zoom):
            return
        new_zoom = max(MIN_PIXEL_ZOOM_FACTOR, min(MAX_PIXEL_ZOOM_FACTOR, float(target_zoom)))
        old_zoom = float(self._zoom_factor)
        if abs(new_zoom - old_zoom) < 1e-6:
            return
        apply_anchored_scroll_zoom(
            self._find_parent_scroll_area(),
            self,
            old_zoom,
            new_zoom,
            self._apply_zoom,
            anchor_viewport_pos,
        )

    def zoom_in(self) -> None:
        """Increases zoom factor by 25%, clamped at 64x."""
        self.set_zoom_factor(self._zoom_factor * ZOOM_STEP_FACTOR)

    def zoom_out(self) -> None:
        """Decreases zoom factor by 20%, clamped at 1x."""
        self.set_zoom_factor(self._zoom_factor / ZOOM_STEP_FACTOR)

    def zoom_reset(self) -> None:
        """Resets the zoom factor back to the default 16x magnification."""
        self.set_zoom_factor(DEFAULT_PIXEL_ZOOM_FACTOR)

    def zoom_fit(self, viewport_size: QSize) -> None:
        """Adjusts zoom factor so the full image fits inside ``viewport_size``."""
        img_w = self._image.width()
        img_h = self._image.height()
        if img_w <= 0 or img_h <= 0 or viewport_size.width() <= 0 or viewport_size.height() <= 0:
            return
        fit_zoom = min(viewport_size.width() / img_w, viewport_size.height() / img_h)
        self.set_zoom_factor(fit_zoom)

    @Slot(float, object, bool)
    def zoom_by(
        self,
        multiplier: float,
        anchor_viewport_pos: QPointF | None = None,
        _interactive: bool = False,
    ) -> None:
        """Scales the pixel editor zoom factor multiplicatively around an anchor."""
        self.set_zoom_factor(self._zoom_factor * multiplier, anchor_viewport_pos)

    @Slot(object)
    def smart_zoom(self, anchor_viewport_pos: QPointF | None = None) -> None:
        """Toggles between 16x and 32x pixel magnification around the cursor."""
        if abs(self._zoom_factor - DEFAULT_PIXEL_ZOOM_FACTOR) <= 0.5:
            self.set_zoom_factor(DEFAULT_PIXEL_ZOOM_FACTOR * 2.0, anchor_viewport_pos)
        else:
            self.set_zoom_factor(DEFAULT_PIXEL_ZOOM_FACTOR, anchor_viewport_pos)

    def _update_widget_size(self) -> None:
        self.resize(self.sizeHint())
        self.updateGeometry()
        self.update()

    @override
    def sizeHint(self) -> QSize:
        return QSize(
            int(self._image.width() * self._zoom_factor),
            int(self._image.height() * self._zoom_factor),
        )

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)

        # 1. Draw Checkerboard Background
        self._draw_checkerboard(painter, self.rect())

        # 2. Draw Image
        painter.save()
        painter.scale(self._zoom_factor, self._zoom_factor)
        if self._cached_pixmap is None:
            self._cached_pixmap = QPixmap.fromImage(self._image)
        painter.drawPixmap(0, 0, self._cached_pixmap)
        painter.restore()

        # 3. Draw Grid
        if self._show_grid:
            self._draw_grid(painter, event.rect())

        # 4. Draw Hover Cursor
        if self._hover_pos is not None:
            self._draw_hover_cursor(painter)

        painter.end()

    def _draw_checkerboard(self, painter: QPainter, rect: QRect) -> None:
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._checkerboard_brush)
        painter.drawRect(rect)
        painter.restore()

    def _draw_grid(self, painter: QPainter, clip_rect: QRect) -> None:
        painter.save()
        pen = QPen(QColor(100, 100, 100, 80), 1)
        pen.setCosmetic(True)
        painter.setPen(pen)
        w = self._image.width()
        h = self._image.height()
        zoom = self._zoom_factor
        max_x_px = w * zoom
        max_y_px = h * zoom
        x0 = max(0, math.floor(clip_rect.left() / zoom))
        x1 = min(w, math.ceil((clip_rect.right() + 1) / zoom))
        y0 = max(0, math.floor(clip_rect.top() / zoom))
        y1 = min(h, math.ceil((clip_rect.bottom() + 1) / zoom))

        lines = [QLineF(x * zoom, 0.0, x * zoom, max_y_px) for x in range(x0, x1 + 1)]
        lines.extend(QLineF(0.0, y * zoom, max_x_px, y * zoom) for y in range(y0, y1 + 1))
        if lines:
            painter.drawLines(lines)
        painter.restore()

    def _draw_hover_cursor(self, painter: QPainter) -> None:
        if self._hover_pos is None:
            return
        painter.save()
        x = self._hover_pos.x() * self._zoom_factor
        y = self._hover_pos.y() * self._zoom_factor
        rect = QRectF(x, y, self._zoom_factor, self._zoom_factor)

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
            pos = event.position()
            x = int(pos.x() / self._zoom_factor)
            y = int(pos.y() / self._zoom_factor)
            if 0 <= x < self._image.width() and 0 <= y < self._image.height():
                color = self._image.pixelColor(x, y)
                self.color_picked.emit(color)
                event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            pos = event.position()
            x = int(pos.x() / self._zoom_factor)
            y = int(pos.y() / self._zoom_factor)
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
        scroll_area = self._find_parent_scroll_area()
        if not isinstance(scroll_area, QScrollArea):
            return False
        delta = event.position() - self._pan_last_pos
        h_bar = scroll_area.horizontalScrollBar()
        v_bar = scroll_area.verticalScrollBar()
        h_bar.setValue(h_bar.value() - delta.x())
        v_bar.setValue(v_bar.value() - delta.y())
        self._pan_last_pos = event.position()
        event.accept()
        return True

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

        pos = event.position()
        x = int(pos.x() / self._zoom_factor)
        y = int(pos.y() / self._zoom_factor)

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

        self._scroll_area = QScrollArea()
        self._scroll_area.setWidget(self._image_widget)
        self._scroll_area.setWidgetResizable(False)
        self._scroll_area.setBackgroundRole(QPalette.ColorRole.Dark)

        self._zoom_controller = ViewportZoomController(parent=self)
        self._zoom_controller.set_viewport(self._scroll_area.viewport())
        self._zoom_controller.zoom_by.connect(self._image_widget.zoom_by)
        self._zoom_controller.smart_zoom_requested.connect(self._image_widget.smart_zoom)
        self._zoom_controller.attach(self._image_widget)
        self._zoom_controller.attach(self._scroll_area.viewport())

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
        image_palette_layout.addWidget(self._scroll_area, 1)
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
        self._image_widget.zoom_fit(self._scroll_area.viewport().size())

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
