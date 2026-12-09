import os
import sys
import unittest
from unittest.mock import patch

# Ensure src is in path
sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QDialog, QLabel

from partition import Partition
from partition_dialog import ImageWidget, OptimizeRouteDialog, PartitionDialog

# Import resources to register :/ prefix
from res import rc_resources  # noqa: F401
from shape import Path, Point, Rect
from tests.test_helpers import isolated_preferences


class TestPartitionDialogOptimize(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._prefs_cm = isolated_preferences()
        self._prefs_cm.__enter__()
        self.addCleanup(self._prefs_cm.__exit__, None, None, None)
        # Create a simple 8x8 image
        self.image = QImage(8, 8, QImage.Format_ARGB32)
        self.image.fill(QColor("transparent"))

        # We will draw pixels of partition color (red) in two separate blocks:
        # Block 1: (1, 1) and (1, 2)
        # Block 2: (4, 4) and (4, 5)
        self.color = QColor("red")
        self.color_str = "#ff0000"
        self.color_int = self.color.rgba() & 0xFFFFFF

        self.image.setPixelColor(1, 1, self.color)
        self.image.setPixelColor(1, 2, self.color)
        self.image.setPixelColor(4, 4, self.color)
        self.image.setPixelColor(4, 5, self.color)

        # Draw a solid bridge of another color (blue) between the two blocks
        # so the pathfinder can find a route (hugging the blue color)
        self.bridge_color = QColor("blue")
        self.bridge_color_int = self.bridge_color.rgba() & 0xFFFFFF
        self.image.setPixelColor(2, 2, self.bridge_color)
        self.image.setPixelColor(3, 2, self.bridge_color)
        self.image.setPixelColor(3, 3, self.bridge_color)
        self.image.setPixelColor(3, 4, self.bridge_color)

        # Create route with unoptimized order:
        # Let's say: [Rect(1,2), Rect(4,5), Rect(1,1), Rect(4,4)]
        self.initial_route = [
            Rect(1, 2),
            Rect(4, 5),
            Rect(1, 1),
            Rect(4, 4),
        ]
        self.partition = Partition(list(self.initial_route), name="test_part", color=self.color_str)
        self.dialog = PartitionDialog(self.image, self.partition)

    def tearDown(self):
        self.dialog.close()

    def test_full_optimization(self):
        widget = self.dialog._image_widget
        # Verify initial state
        self.assertEqual(len(widget._original_shapes), 4)
        self.assertEqual(widget._original_shapes, self.initial_route)

        # Default final-partition optimization without covered_colors or foreign bridges
        self.dialog.optimize_route(use_covered_colors=False, allow_foreign_bridges=False)

        # Should NOT bridge over already-stitched Blue: 4 Rects, 0 Paths.
        opt_shapes = widget._original_shapes
        self.assertEqual(len(opt_shapes), 4)
        self.assertTrue(all(isinstance(shape, Rect) for shape in opt_shapes))
        self.assertEqual(widget._selected_shapes, opt_shapes)
        self.assertTrue(self.dialog._is_dirty)

        # Verify Undo
        self.assertTrue(self.dialog.undo_stack.canUndo())
        self.dialog.undo_stack.undo()
        self.assertEqual(widget._original_shapes, self.initial_route)
        self.assertEqual(widget._selected_shapes, [])

        # Verify Redo
        self.assertTrue(self.dialog.undo_stack.canRedo())
        self.dialog.undo_stack.redo()
        self.assertEqual(widget._original_shapes, opt_shapes)
        self.assertEqual(widget._selected_shapes, opt_shapes)

    def test_full_optimization_under_covered_colors(self):
        part = Partition(list(self.initial_route), name="test_covered", color=self.color_str)
        dialog = PartitionDialog(self.image, part, covered_colors={self.bridge_color_int})
        self.addCleanup(dialog.close)
        widget = dialog._image_widget

        dialog.optimize_route(use_covered_colors=True, allow_foreign_bridges=False)

        # Block 1 -> Path along later-stitched Blue -> Block 2
        opt_shapes = widget._original_shapes
        self.assertEqual(len(opt_shapes), 5)
        self.assertIsInstance(opt_shapes[0], Rect)
        self.assertIsInstance(opt_shapes[1], Rect)
        self.assertIsInstance(opt_shapes[2], Path)
        self.assertIsInstance(opt_shapes[3], Rect)
        self.assertIsInstance(opt_shapes[4], Rect)
        self.assertEqual(widget._selected_shapes, opt_shapes)
        self.assertTrue(dialog._is_dirty)

        dialog.undo_stack.undo()
        self.assertEqual(widget._original_shapes, self.initial_route)
        self.assertEqual(widget._selected_shapes, [])

        dialog.undo_stack.redo()
        self.assertEqual(widget._original_shapes, opt_shapes)
        self.assertEqual(widget._selected_shapes, opt_shapes)

    def test_full_optimization_opt_in_foreign_bridges(self):
        widget = self.dialog._image_widget

        self.dialog.optimize_route(use_covered_colors=False, allow_foreign_bridges=True)

        opt_shapes = widget._original_shapes
        self.assertEqual(len(opt_shapes), 5)
        self.assertIsInstance(opt_shapes[2], Path)
        self.assertTrue(self.dialog._is_dirty)

        self.dialog.undo_stack.undo()
        self.assertEqual(widget._original_shapes, self.initial_route)
        self.dialog.undo_stack.redo()
        self.assertEqual(widget._original_shapes, opt_shapes)

    def test_subset_optimization(self):
        widget = self.dialog._image_widget
        list_widget = self.dialog._list_widget

        # Select only shapes at index 1 and 3: Rect(4, 5) and Rect(4, 4)
        # These are both in Block 2.
        list_widget.item(1).setSelected(True)
        list_widget.item(3).setSelected(True)

        # Verify they are selected
        selected_shapes = [item.data(Qt.UserRole) for item in list_widget.selectedItems()]
        self.assertEqual(len(selected_shapes), 2)
        self.assertEqual(widget._selected_shapes, selected_shapes)

        # Optimize only the selected subset: contiguous (4,4) -> (4,5).
        self.dialog.optimize_route()

        expected_route = [
            Rect(1, 2),
            Rect(4, 4),
            Rect(4, 5),
            Rect(1, 1),
        ]
        self.assertEqual(widget._original_shapes, expected_route)
        self.assertEqual(widget._selected_shapes, [Rect(4, 4), Rect(4, 5)])
        self.assertTrue(self.dialog._is_dirty)

        # Undo should restore original route and selection
        self.dialog.undo_stack.undo()
        self.assertEqual(widget._original_shapes, self.initial_route)
        self.assertEqual(widget._selected_shapes, selected_shapes)

    def test_optimize_route_dialog_checkbox_states_and_labels(self):
        dlg_covered = OptimizeRouteDialog(
            self.dialog, pixel_count=4, is_subset=False, has_covered_colors=True
        )
        self.addCleanup(dlg_covered.close)
        self.assertTrue(dlg_covered.use_covered_checkbox.isEnabled())
        self.assertTrue(dlg_covered.use_covered_checkbox.isChecked())
        self.assertTrue(dlg_covered.allow_foreign_checkbox.isEnabled())
        self.assertFalse(dlg_covered.allow_foreign_checkbox.isChecked())
        labels_covered = [lbl.text() for lbl in dlg_covered.findChildren(QLabel)]
        self.assertTrue(any("4" in text and "pixels" in text for text in labels_covered))

        dlg_single_subset = OptimizeRouteDialog(
            self.dialog, pixel_count=1, is_subset=True, has_covered_colors=False
        )
        self.addCleanup(dlg_single_subset.close)
        self.assertFalse(dlg_single_subset.use_covered_checkbox.isEnabled())
        self.assertFalse(dlg_single_subset.use_covered_checkbox.isChecked())
        self.assertTrue(bool(dlg_single_subset.use_covered_checkbox.toolTip()))
        self.assertTrue(dlg_single_subset.allow_foreign_checkbox.isEnabled())
        self.assertFalse(dlg_single_subset.allow_foreign_checkbox.isChecked())
        self.assertTrue(bool(dlg_single_subset.allow_foreign_checkbox.toolTip()))
        labels_single = [lbl.text() for lbl in dlg_single_subset.findChildren(QLabel)]
        self.assertTrue(
            any(
                "1" in text and "selected pixel" in text and "pixels" not in text
                for text in labels_single
            )
        )

    def test_on_action_optimize_dialog_wiring_and_early_returns(self):
        # 1. Accepted: opt into foreign bridges via dialog checkbox
        created_dialogs: list[OptimizeRouteDialog] = []
        orig_init = OptimizeRouteDialog.__init__

        def _capture_init(dlg: OptimizeRouteDialog, *args, **kwargs) -> None:
            orig_init(dlg, *args, **kwargs)
            created_dialogs.append(dlg)

        def _accept_foreign() -> int:
            created_dialogs[-1].allow_foreign_checkbox.setChecked(True)
            return QDialog.DialogCode.Accepted

        with (
            patch.object(OptimizeRouteDialog, "__init__", autospec=True, side_effect=_capture_init),
            patch.object(
                OptimizeRouteDialog, "exec", autospec=True, side_effect=_accept_foreign
            ) as mock_exec,
        ):
            self.dialog._action_optimize.trigger()

        self.assertEqual(mock_exec.call_count, 1)
        self.assertEqual(len(self.dialog._image_widget._original_shapes), 5)

        # 2. Rejected: leaves route untouched and undo stack empty
        fresh_part = Partition(list(self.initial_route), name="reject_part", color=self.color_str)
        fresh_dialog = PartitionDialog(self.image, fresh_part)
        self.addCleanup(fresh_dialog.close)
        with patch.object(
            OptimizeRouteDialog,
            "exec",
            autospec=True,
            return_value=QDialog.DialogCode.Rejected,
        ) as mock_exec_reject:
            fresh_dialog._action_optimize.trigger()

        self.assertEqual(mock_exec_reject.call_count, 1)
        self.assertEqual(fresh_dialog._image_widget._original_shapes, self.initial_route)
        self.assertEqual(fresh_dialog.undo_stack.count(), 0)

        # 3. Path-only selection skips OptimizeRouteDialog entirely
        path_part = Partition(
            [Rect(1, 1), Path([Point(1, 1), Point(4, 4)]), Rect(4, 4)],
            name="path_only",
            color=self.color_str,
        )
        path_dialog = PartitionDialog(self.image, path_part)
        self.addCleanup(path_dialog.close)
        path_dialog._list_widget.item(1).setSelected(True)
        with patch.object(OptimizeRouteDialog, "exec", autospec=True) as mock_exec_path:
            path_dialog._action_optimize.trigger()
        mock_exec_path.assert_not_called()

        # 4. Empty partition skips OptimizeRouteDialog entirely
        empty_dialog = PartitionDialog(
            self.image, Partition([], name="empty", color=self.color_str)
        )
        self.addCleanup(empty_dialog.close)
        with patch.object(OptimizeRouteDialog, "exec", autospec=True) as mock_exec_empty:
            empty_dialog._action_optimize.trigger()
        mock_exec_empty.assert_not_called()

        # 5. No-op route on a fresh PartitionDialog does not push undo or mark dirty
        optimal_part = Partition(
            [Rect(1, 1), Rect(1, 2)], name="already_optimal", color=self.color_str
        )
        optimal_dialog = PartitionDialog(self.image, optimal_part)
        self.addCleanup(optimal_dialog.close)
        optimal_dialog.optimize_route()
        self.assertEqual(optimal_dialog.undo_stack.count(), 0)
        self.assertFalse(optimal_dialog._is_dirty)

    def test_legacy_fill_mode_removed_from_partition_dialog(self):
        self.assertNotIn("FILL", ImageWidget.EditMode.__members__)
        self.assertFalse(hasattr(self.dialog, "_fill_mode_actions"))
        self.assertFalse(hasattr(self.dialog._image_widget, "set_walk_mode"))


if __name__ == "__main__":
    unittest.main()
