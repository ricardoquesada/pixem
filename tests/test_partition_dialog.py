# Pixem
# Copyright 2026 - Ricardo Quesada

import os
import sys
import time
import unittest
from unittest.mock import create_autospec, patch

# Ensure src is in path
sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent
from PySide6.QtWidgets import QApplication, QListWidgetItem

import partition_dialog
from partition import Partition
from partition_dialog import PAINT_SCALE_FACTOR, ImageWidget, PartitionDialog
from preferences import Preferences
from res import rc_resources  # noqa: F401
from shape import Path, Point, Rect


def _make_mock_prefs(delete_point_enabled: bool = False) -> Preferences:
    """Creates a mock Preferences instance without touching user settings on disk."""
    prefs = create_autospec(Preferences, instance=True)
    prefs.get_partition_background_color_name.return_value = "#333333"
    prefs.get_partition_foreground_color_name.return_value = "#ffff00"
    prefs.get_delete_point_enabled.return_value = delete_point_enabled
    return prefs


class TestPartitionDialog(unittest.TestCase):
    """Tests PartitionDialog editing, reordering, deletion, and large-partition performance."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.image = QImage(6, 6, QImage.Format.Format_ARGB32)
        self.image.fill(QColor("red"))

        self.path_shape = Path([Point(0, 0), Point(2, 0)])
        self.initial_route = [
            Rect(0, 0),
            Rect(1, 0),
            self.path_shape,
            Rect(2, 0),
            Rect(3, 0),
        ]
        self.partition = Partition(list(self.initial_route), name="red", color="#ff0000")
        self.prefs = _make_mock_prefs(delete_point_enabled=False)
        self._prefs_patcher = patch.object(
            partition_dialog,
            "get_global_preferences",
            return_value=self.prefs,
            autospec=True,
        )
        self._prefs_patcher.start()
        self.dialog = PartitionDialog(self.image, self.partition)

    def tearDown(self) -> None:
        self.dialog.undo_stack.setClean()
        self.dialog.close()
        self._prefs_patcher.stop()

    def test_shift_selection_incremental_and_undo_redo(self) -> None:
        """Shift+Down/Right/Up/Left advance, shrink, and undo/redo ordered selection."""
        widget = self.dialog._image_widget
        list_widget = self.dialog._list_widget

        # Boundary: Shift+Up on empty selection is a no-op.
        widget.handle_shift_selection(Qt.Key.Key_Up)
        self.assertEqual(widget._selected_shapes, [])
        self.assertEqual(self.dialog.undo_stack.count(), 0)

        # Shift+Down selects index 0 (Rect(0, 0)).
        widget.handle_shift_selection(Qt.Key.Key_Down)
        self.assertEqual(widget._selected_shapes, [Rect(0, 0)])
        self.assertEqual(list_widget.currentRow(), 0)

        # Shift+Right selects index 1 (Rect(1, 0)).
        widget.handle_shift_selection(Qt.Key.Key_Right)
        self.assertEqual(widget._selected_shapes, [Rect(0, 0), Rect(1, 0)])
        self.assertEqual(list_widget.currentRow(), 1)

        # Shift+Down selects index 2 (Path).
        widget.handle_shift_selection(Qt.Key.Key_Down)
        self.assertEqual(widget._selected_shapes, [Rect(0, 0), Rect(1, 0), self.path_shape])
        self.assertEqual(list_widget.currentRow(), 2)

        # Shift+Left removes the last selected shape (Path).
        widget.handle_shift_selection(Qt.Key.Key_Left)
        self.assertEqual(widget._selected_shapes, [Rect(0, 0), Rect(1, 0)])
        self.assertEqual(list_widget.currentRow(), 1)

        # Shift+Up removes Rect(1, 0).
        widget.handle_shift_selection(Qt.Key.Key_Up)
        self.assertEqual(widget._selected_shapes, [Rect(0, 0)])
        self.assertEqual(list_widget.currentRow(), 0)

        # Undo restores [Rect(0, 0), Rect(1, 0)].
        self.dialog.undo_stack.undo()
        self.assertEqual(widget._selected_shapes, [Rect(0, 0), Rect(1, 0)])
        self.assertEqual(list_widget.currentRow(), 1)
        self.assertEqual(list_widget.item(2).text(), f"2 - Path({self.path_shape.path})")

        # Redo goes back to [Rect(0, 0)].
        self.dialog.undo_stack.redo()
        self.assertEqual(widget._selected_shapes, [Rect(0, 0)])
        self.assertEqual(list_widget.currentRow(), 0)

        # Select all via Shift+Down; pressing Shift+Down again is a no-op.
        for _ in range(len(self.initial_route) - 1):
            widget.handle_shift_selection(Qt.Key.Key_Down)
        count_at_full = self.dialog.undo_stack.count()
        widget.handle_shift_selection(Qt.Key.Key_Down)
        self.assertEqual(self.dialog.undo_stack.count(), count_at_full)

    def test_shift_selection_non_prefix_reorders_selected_first(self) -> None:
        """Selecting a non-prefix subset and pressing Shift+Down moves selected items to front."""
        widget = self.dialog._image_widget
        list_widget = self.dialog._list_widget

        list_widget.item(3).setSelected(True)  # Rect(2, 0)
        self.assertEqual(widget._selected_shapes, [Rect(2, 0)])

        widget.handle_shift_selection(Qt.Key.Key_Down)
        expected_selected = [Rect(2, 0), Rect(0, 0)]
        expected_order = [
            Rect(2, 0),
            Rect(0, 0),
            Rect(1, 0),
            self.path_shape,
            Rect(3, 0),
        ]
        self.assertEqual(widget._selected_shapes, expected_selected)
        self.assertEqual(widget._original_shapes, expected_order)
        self.assertEqual(self.dialog.get_route(), expected_order)
        self.assertEqual(list_widget.item(0).text(), "0 - Rect(2, 0)")
        self.assertEqual(list_widget.item(1).text(), "1 - Rect(0, 0)")

    def test_paint_drag_dedup_remove_and_release(self) -> None:
        """Paint drag ignores duplicates/out-of-partition points and commits on release."""
        widget = self.dialog._image_widget
        widget._undo_old_original = list(widget._original_shapes)
        widget._undo_old_selected = list(widget._selected_shapes)

        # ADD mode: out-of-partition coordinate is ignored.
        widget._coord_mode = ImageWidget.CoordMode.ADD
        widget._update_shape(Rect(5, 5))
        self.assertEqual(widget._selected_shapes, [])

        # ADD mode: repeated moves inside the same pixel do not duplicate.
        widget._update_shape(Rect(3, 0))
        widget._update_shape(Rect(3, 0))
        widget._update_shape(Rect(1, 0))
        self.assertEqual(widget._selected_shapes, [Rect(3, 0), Rect(1, 0)])
        self.assertEqual(len(widget._cached_selected_rects), 2)

        # REMOVE mode: deselects Rect(1, 0) and updates cache.
        widget._coord_mode = ImageWidget.CoordMode.REMOVE
        widget._update_shape(Rect(1, 0))
        widget._update_shape(Rect(1, 0))
        self.assertEqual(widget._selected_shapes, [Rect(3, 0)])
        self.assertEqual(len(widget._cached_selected_rects), 1)

        # Release commits painted shapes to the front of the route in one undo command.
        release_event = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(0, 0),
            QPointF(0, 0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        widget.mouseReleaseEvent(release_event)

        expected_order = [
            Rect(3, 0),
            Rect(0, 0),
            Rect(1, 0),
            self.path_shape,
            Rect(2, 0),
        ]
        self.assertEqual(widget._original_shapes, expected_order)
        self.assertEqual(widget._selected_shapes, [Rect(3, 0)])
        self.assertEqual(self.dialog.undo_stack.count(), 1)

        self.dialog.undo_stack.undo()
        self.assertEqual(widget._original_shapes, self.initial_route)
        self.assertEqual(widget._selected_shapes, [])

    def test_delete_selection_respects_preference_and_undo_restores(self) -> None:
        """Delete removes allowed shapes cleanly and undo restores without cache KeyError."""
        widget = self.dialog._image_widget
        list_widget = self.dialog._list_widget

        # Select Rect(1, 0) and Path while delete_point_enabled is False.
        list_widget.item(1).setSelected(True)
        list_widget.item(2).setSelected(True)
        widget.delete_selection()

        # Only the Path is removed; Rect(1, 0) stays.
        expected_after_path_delete = [Rect(0, 0), Rect(1, 0), Rect(2, 0), Rect(3, 0)]
        self.assertEqual(widget._original_shapes, expected_after_path_delete)
        self.assertEqual(list_widget.count(), 4)

        # Undo restores Path and selection.
        self.dialog.undo_stack.undo()
        self.assertEqual(widget._original_shapes, self.initial_route)
        self.assertEqual(widget._selected_shapes, [Rect(1, 0), self.path_shape])
        self.assertEqual(list_widget.count(), 5)

        # Enable point deletion and delete both Rect(1, 0) and Path.
        self.prefs.get_delete_point_enabled.return_value = True
        widget.delete_selection()
        self.assertEqual(widget._original_shapes, [Rect(0, 0), Rect(2, 0), Rect(3, 0)])
        self.assertEqual(widget._selected_shapes, [])
        self.assertEqual(list_widget.count(), 3)
        self.assertEqual(list_widget.item(1).text(), "1 - Rect(2, 0)")

        # Undo must rebuild _cached_rects_dict before re-selecting Rect(1, 0) (no KeyError).
        self.dialog.undo_stack.undo()
        self.assertEqual(widget._original_shapes, self.initial_route)
        self.assertEqual(widget._selected_shapes, [Rect(1, 0), self.path_shape])
        self.assertEqual(list_widget.count(), 5)

    def test_right_click_list_range_and_rows_moved(self) -> None:
        """Right-click selects rows 0..row and drag-reorder refreshes list labels."""
        list_widget = self.dialog._list_widget
        self.dialog.show()
        self.app.processEvents()

        target_rect = list_widget.visualItemRect(list_widget.item(2))
        right_click = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(target_rect.center()),
            QPointF(list_widget.viewport().mapToGlobal(target_rect.center())),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
        handled = self.dialog.eventFilter(list_widget.viewport(), right_click)
        self.assertTrue(handled)
        self.assertEqual(
            self.dialog._image_widget._selected_shapes,
            [Rect(0, 0), Rect(1, 0), self.path_shape],
        )

        # Simulate moving row 0 to the end via internal list drag-and-drop.
        list_widget.takeItem(0)
        new_last = QListWidgetItem("0 - Rect(0, 0)")
        new_last.setData(Qt.UserRole, Rect(0, 0))
        list_widget.addItem(new_last)
        self.dialog._on_rows_moved(QPoint(), 0, 0, QPoint())

        self.assertEqual(
            self.dialog.get_route(),
            [Rect(1, 0), self.path_shape, Rect(2, 0), Rect(3, 0), Rect(0, 0)],
        )
        self.assertEqual(list_widget.item(0).text(), "0 - Rect(1, 0)")
        self.assertEqual(list_widget.item(4).text(), "4 - Rect(0, 0)")

    def test_large_partition_3000_pixels_shift_and_delete_performance(self) -> None:
        """Shift+Up/Down and delete_selection remain fast on 3,000 same-color pixels."""
        width, height = 60, 50  # 3,000 pixels
        large_image = QImage(width, height, QImage.Format.Format_ARGB32)
        large_image.fill(QColor("blue"))
        large_shapes: list[Rect] = []
        for y in range(height):
            for x in range(width):
                large_shapes.append(Rect(x, y))
        large_partition = Partition(large_shapes, name="blue", color="#0000ff")

        self.prefs.get_delete_point_enabled.return_value = True
        large_dialog = PartitionDialog(large_image, large_partition)
        try:
            large_dialog.show()
            self.app.processEvents()

            widget = large_dialog._image_widget
            widget.set_selected_shapes(large_shapes[:1500])
            large_dialog.update_shapes(large_shapes[:1500], large_shapes)
            self.app.processEvents()

            t0 = time.perf_counter()
            widget.handle_shift_selection(Qt.Key.Key_Down)
            self.app.processEvents()
            shift_down_elapsed = time.perf_counter() - t0
            self.assertEqual(len(widget._selected_shapes), 1501)
            self.assertEqual(widget._selected_shapes[-1], large_shapes[1500])
            self.assertLess(shift_down_elapsed, 0.25)

            t0 = time.perf_counter()
            widget.handle_shift_selection(Qt.Key.Key_Up)
            self.app.processEvents()
            shift_up_elapsed = time.perf_counter() - t0
            self.assertEqual(len(widget._selected_shapes), 1500)
            self.assertLess(shift_up_elapsed, 0.25)

            t0 = time.perf_counter()
            widget.delete_selection()
            self.app.processEvents()
            delete_elapsed = time.perf_counter() - t0
            self.assertEqual(len(widget._original_shapes), 1500)
            self.assertEqual(large_dialog._list_widget.count(), 1500)
            self.assertLess(delete_elapsed, 0.25)

            t0 = time.perf_counter()
            large_dialog.undo_stack.undo()
            self.app.processEvents()
            undo_elapsed = time.perf_counter() - t0
            self.assertEqual(len(widget._original_shapes), 3000)
            self.assertEqual(len(widget._selected_shapes), 1500)
            self.assertLess(undo_elapsed, 0.25)
        finally:
            large_dialog.undo_stack.setClean()
            large_dialog.close()

    def test_paint_scale_factor_constant_accessible(self) -> None:
        """Sanity check that zoom factor starts at PAINT_SCALE_FACTOR."""
        self.assertEqual(self.dialog._image_widget._zoom_factor, PAINT_SCALE_FACTOR)


if __name__ == "__main__":
    unittest.main()
