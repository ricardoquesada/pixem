# Pixem
# Copyright 2026 - Ricardo Quesada

"""Offscreen Qt & MainWindow tests for image import, Sequence, overlaps, recolor, and test tools."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from document import Document
from embroidery import SwatchParameter, SwatchSpec
from image_import_dialog import ImageImportOptionsDialog
from layer import ImageLayer, LayerProperties, TextLayer
from main_window import MainWindow
from partition import Partition
from preference_dialog import PreferenceDialog
from recolor_dialog import RecolorDialog
from res import rc_resources  # noqa: F401
from shape import Path, Point, Rect
from state import State
from test_area_dialog import ExportTestAreaDialog
from test_swatches_dialog import TestSwatchesDialog, build_test_swatches_state
from tests.test_helpers import FakePreferences, isolated_preferences


def _close_window_cleanly(window: MainWindow) -> None:
    """Marks all open tabs clean so ``window.close()`` never blocks on modal dialogs."""
    for idx in range(window._tab_widget.count()):
        widget = window._tab_widget.widget(idx)
        if isinstance(widget, Document):
            widget.state.undo_stack.setClean()
            widget.cleanup()
    window.close()


def _make_two_color_layer(
    name: str = "Sprite",
    position: tuple[float, float] = (15.0, 15.0),
    pixel_size: tuple[float, float] = (2.5, 2.5),
) -> ImageLayer:
    img = QImage(4, 4, QImage.Format.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    for y in range(4):
        for x in range(4):
            col = "#ff0000" if y < 2 else "#0044ff"
            img.setPixelColor(x, y, QColor(col))
    layer = ImageLayer(img)
    layer.properties = LayerProperties(name=name, position=position, pixel_size=pixel_size)
    layer.create_partitions(QColor(0, 0, 0, 0))
    return layer


class TestSequenceRecolorAndTestToolsUx(unittest.TestCase):
    """Integration tests for Upgraded Import, Sequence, Overlaps, Recolor, Test Area, Swatches."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.prefs = FakePreferences(hoop_size=(5.0, 7.0))
        self._prefs_cm = isolated_preferences(self.prefs)
        self._prefs_cm.__enter__()
        self.addCleanup(self._prefs_cm.__exit__, None, None, None)

    def test_upgraded_image_import_dialog_downscale_quantize_despeckle_and_knockout(self) -> None:
        # 8x8 image with 2x2 pixel blocks and a white border + isolated speck.
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ffffff"))
        for y in range(2, 6):
            for x in range(2, 6):
                img.setPixelColor(x, y, QColor("#e63946" if x < 4 else "#1d3557"))

        dialog = ImageImportOptionsDialog(img, filename="hero.png", default_crop_to_content=False)
        self.addCleanup(dialog.close)

        self.assertEqual(dialog._detected_scale, 2)
        dialog._downscale_spinbox.setValue(2)
        self.assertEqual((dialog.result_image().width(), dialog.result_image().height()), (4, 4))

        # Fabric color knock-out removes white border pixels.
        dialog._knockout_rgb = (255, 255, 255)
        dialog._refresh_preview()
        out = dialog.result_image()
        self.assertEqual(out.pixelColor(0, 0).alpha(), 0)
        self.assertEqual(out.pixelColor(1, 1).alpha(), 255)

        # Quantize + snap reduces colors cleanly without error.
        dialog._reduce_colors_checkbox.setChecked(True)
        dialog._max_colors_spinbox.setValue(2)
        bro_idx = dialog._snap_palette_combo.findData("brother_embroidery")
        dialog._snap_palette_combo.setCurrentIndex(bro_idx)
        self.assertLessEqual(dialog.active_image_stats.unique_color_count, 2)

    def test_sequence_panel_populate_stop_toggle_reorder_and_group_colors(self) -> None:
        win = MainWindow()
        self.addCleanup(_close_window_cleanly, win)

        # Verify every SequencePanel toolbar button has a crisp non-null icon.
        for action in win._sequence_dock_toolbar.actions():
            if not action.isSeparator():
                self.assertFalse(
                    action.icon().isNull(),
                    f"Expected non-null icon for {action.text()!r} in sequence_dock_toolbar",
                )

        # Build a layer with 3 partitions in Red, Blue, Red order so Group Colors merges them.
        state = State()
        state.hoop_size = (5.0, 7.0)
        img = QImage(6, 2, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        for x in (0, 1):
            img.setPixelColor(x, 0, QColor("#ff0000"))
        for x in (2, 3):
            img.setPixelColor(x, 0, QColor("#0044ff"))
        for x in (4, 5):
            img.setPixelColor(x, 0, QColor("#ff0000"))
        layer = ImageLayer(img)
        layer.properties = LayerProperties(name="Banner", position=(10.0, 10.0))
        # Explicitly build 3 partitions in Red, Blue, Red order so Group Colors merges them.
        p_red_1 = Partition([Rect(0, 0), Rect(1, 0)], name="Red Left", color="#ff0000")
        p_blue = Partition([Rect(2, 0), Rect(3, 0)], name="Blue Mid", color="#0044ff")
        p_red_2 = Partition([Rect(4, 0), Rect(5, 0)], name="Red Right", color="#ff0000")
        layer.partitions = {
            "p-red-1": p_red_1,
            "p-blue": p_blue,
            "p-red-2": p_red_2,
        }
        state.add_layer(layer)
        state.undo_stack.clear()

        win._create_document(state)
        win._flush_active_stitch_plan()
        QApplication.processEvents()

        self.assertEqual(win._sequence_list.count(), 3)

        # Toggle machine Stop on row 0 -> adds visible STOP prefix + dedicated divider row.
        win._sequence_list.setCurrentRow(0)
        win._sequence_panel.toggle_stop_action.trigger()
        win._flush_active_stitch_plan()
        first_part = next(iter(layer.partitions.values()))
        self.assertTrue(first_part.stop_after)
        self.assertIn("⏹ STOP", win._sequence_list.item(0).text())
        self.assertIn("MACHINE STOP", win._sequence_list.item(1).text())
        self.assertTrue(win._sequence_panel.toggle_stop_action.isChecked())

        # Double-clicking the MACHINE STOP divider row removes the stop cleanly.
        win._sequence_list.setCurrentRow(1)
        win._sequence_panel._on_item_double_clicked(win._sequence_list.item(1))
        win._flush_active_stitch_plan()
        self.assertFalse(first_part.stop_after)
        self.assertEqual(win._sequence_list.count(), 3)

        # Undo restores stop; second undo removes it again.
        state.undo_stack.undo()
        win._flush_active_stitch_plan()
        self.assertTrue(first_part.stop_after)

        state.undo_stack.undo()
        win._flush_active_stitch_plan()
        self.assertFalse(first_part.stop_after)

        # Group Colors reorders Red+Red adjacent and collapses 3 stops -> 2 stops!
        win._sequence_panel.group_colors_action.trigger()
        win._flush_active_stitch_plan()
        self.assertEqual(win._sequence_list.count(), 2)

        state.undo_stack.undo()
        win._flush_active_stitch_plan()
        self.assertEqual(win._sequence_list.count(), 3)

    def test_sequence_panel_cross_layer_group_colors_and_single_partition_layer_move(self) -> None:
        win = MainWindow()
        self.addCleanup(_close_window_cleanly, win)

        # Reproduce multi-layer sprite [Black, Red, White] + separate Black TextLayer on top.
        state = State()
        state.hoop_size = (5.0, 7.0)

        sprite_img = QImage(6, 2, QImage.Format.Format_ARGB32)
        sprite_img.fill(QColor(0, 0, 0, 0))
        for x in (0, 1):
            sprite_img.setPixelColor(x, 0, QColor("#000000"))
        for x in (2, 3):
            sprite_img.setPixelColor(x, 0, QColor("#ff0000"))
        for x in (4, 5):
            sprite_img.setPixelColor(x, 0, QColor("#ffffff"))
        sprite = ImageLayer(sprite_img)
        sprite.properties = LayerProperties(name="Mafalda", position=(10.0, 10.0))
        p_black = Partition([Rect(0, 0), Rect(1, 0)], name="Black", color="#000000")
        p_red = Partition([Rect(2, 0), Rect(3, 0)], name="Red", color="#ff0000")
        p_white = Partition([Rect(4, 0), Rect(5, 0)], name="White", color="#ffffff")
        sprite.partitions = {"p-black": p_black, "p-red": p_red, "p-white": p_white}

        text_layer = TextLayer("HI", ":/fonts/petscii-charset.bin", "#000000")
        text_layer.properties = LayerProperties(
            name="Text", position=(10.0, 25.0), pixel_size=(1.0, 1.0)
        )
        text_layer.create_partitions(QColor(0, 0, 0, 0))

        state.add_layer(sprite)
        state.add_layer(text_layer)
        state.undo_stack.clear()

        win._create_document(state)
        win._flush_active_stitch_plan()
        QApplication.processEvents()

        # Initially 4 stops: Black (Mafalda), Red (Mafalda), White (Mafalda), Black (Text).
        self.assertEqual(win._sequence_list.count(), 4)
        self.assertIn("[Mafalda]", win._sequence_list.item(0).text())
        self.assertIn("[Text]", win._sequence_list.item(3).text())

        # 1) Moving single-partition Black Text layer Earlier moves Text before Mafalda and merges!
        win._sequence_list.setCurrentRow(3)
        self.assertTrue(win._sequence_panel.move_earlier_action.isEnabled())
        win._sequence_panel.move_earlier_action.trigger()
        win._flush_active_stitch_plan()
        self.assertIs(state.layers[0], text_layer)
        self.assertEqual(win._sequence_list.count(), 3)
        self.assertEqual(win._sequence_list.currentRow(), 0)
        self.assertIn("[Text + Mafalda]", win._sequence_list.item(0).text())

        # Toggle Stop on the merged cross-layer block works cleanly.
        self.assertTrue(win._sequence_panel.toggle_stop_action.isEnabled())
        win._sequence_panel.toggle_stop_action.trigger()
        win._flush_active_stitch_plan()
        self.assertIn("⏹", win._sequence_list.item(0).text())

        # Undo Stop + Undo Layer reorder restores original 4-stop layout.
        state.undo_stack.undo()
        state.undo_stack.undo()
        win._flush_active_stitch_plan()
        self.assertEqual(win._sequence_list.count(), 4)

        # 2) Move Later inside Mafalda moves Black (row 0) by exactly 1 step to row 1 and follows
        #    even across an intermediate async populate(None) rebuild!
        win._sequence_list.setCurrentRow(0)
        win._sequence_panel.move_later_action.trigger()
        win._sequence_panel.populate(None)  # simulate async digitizing gap
        win._flush_active_stitch_plan()
        self.assertEqual(list(sprite.partitions.keys()), ["p-red", "p-black", "p-white"])
        self.assertEqual(win._sequence_list.currentRow(), 1)
        self.assertTrue(win._sequence_list.item(1).isSelected())
        self.assertEqual(sprite.selected_partition_uuid, "p-black")
        # Pressing Later a second time immediately keeps walking the same partition to row 2!
        win._sequence_panel.move_later_action.trigger()
        win._sequence_panel.populate(None)
        win._flush_active_stitch_plan()
        self.assertEqual(list(sprite.partitions.keys()), ["p-red", "p-white", "p-black"])
        self.assertEqual(win._sequence_list.currentRow(), 2)
        state.undo_stack.undo()
        state.undo_stack.undo()
        win._flush_active_stitch_plan()

        # 3) Group Colors aligns Mafalda's Black to the seam with Text's Black (4 -> 3 stops)
        # while keeping Text on top of Mafalda!
        win._sequence_panel.group_colors_action.trigger()
        win._flush_active_stitch_plan()
        self.assertEqual(win._sequence_list.count(), 3)
        self.assertIs(state.layers[1], text_layer)
        self.assertEqual(list(sprite.partitions.keys())[-1], "p-black")
        self.assertIn("[Mafalda + Text]", win._sequence_list.item(2).text())

        # Single atomic undo restores original 4-stop sequence.
        state.undo_stack.undo()
        win._flush_active_stitch_plan()
        self.assertEqual(win._sequence_list.count(), 4)

    def test_remove_hidden_overlaps_state_toml_and_document_properties(self) -> None:
        win = MainWindow()
        self.addCleanup(_close_window_cleanly, win)

        state = State()
        state.hoop_size = (5.0, 7.0)
        # Big bottom 6x6 red square, smaller top 4x4 blue square centered on top.
        bot_img = QImage(6, 6, QImage.Format.Format_ARGB32)
        bot_img.fill(QColor("#ff0000"))
        bot = ImageLayer(bot_img)
        bot.properties = LayerProperties(
            name="Bottom", position=(10.0, 10.0), pixel_size=(3.0, 3.0)
        )
        bot.create_partitions(QColor(0, 0, 0, 0))

        top_img = QImage(4, 4, QImage.Format.Format_ARGB32)
        top_img.fill(QColor("#0044ff"))
        top = ImageLayer(top_img)
        top.properties = LayerProperties(name="Top", position=(13.0, 13.0), pixel_size=(3.0, 3.0))
        top.create_partitions(QColor(0, 0, 0, 0))

        state.add_layer(bot)
        state.add_layer(top)
        state.undo_stack.clear()

        win._create_document(state)
        plan_before = win._flush_active_stitch_plan()
        assert plan_before is not None
        stitches_before = plan_before.compute_stats().total_stitches

        # Toggle via Layer menu action -> stitch count drops.
        win._toggle_remove_overlaps_action.trigger()
        self.assertTrue(state.remove_overlaps)
        plan_after = win._flush_active_stitch_plan()
        assert plan_after is not None
        self.assertLess(plan_after.compute_stats().total_stitches, stitches_before)

        # Document Properties dialog reflects and updates bleed margin.
        dlg = PreferenceDialog(state)
        self.addCleanup(dlg.close)
        self.assertTrue(dlg._remove_overlaps_checkbox.isChecked())
        dlg._overlap_bleed_spinbox.setValue(0.8)
        dlg._apply()
        self.assertAlmostEqual(state.remove_overlaps_bleed_mm, 0.8, places=2)

        # TOML round-trip preserves remove_overlaps and bleed margin.
        with tempfile.TemporaryDirectory() as tmpdir:
            proj_path = os.path.join(tmpdir, "overlaps.pixemproj")
            state.save_to_filename(proj_path)
            loaded = State.load_from_filename(proj_path)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertTrue(loaded.remove_overlaps)
            self.assertAlmostEqual(loaded.remove_overlaps_bleed_mm, 0.8, places=2)

    def test_recolor_dialog_and_atomic_undo_preserving_routes(self) -> None:
        state = State()
        state.hoop_size = (5.0, 7.0)
        layer = _make_two_color_layer("Hero")
        # Inject a custom connecting Path into the first partition to verify preservation!
        first_part = next(iter(layer.partitions.values()))
        custom_path = Path([Point(0, 0), Point(3, 0)])
        first_part.route = [Rect(0, 0), custom_path, Rect(3, 0)]
        state.add_layer(layer)
        state.selected_layer_uuid = layer.uuid
        state.undo_stack.clear()

        dlg = RecolorDialog(state.layers, layer)
        self.addCleanup(dlg.close)
        dlg._hue_slider.setValue(120)
        mapping = dlg.color_mapping()
        self.assertIn("#ff0000", mapping)
        self.assertNotEqual(mapping["#ff0000"], "#ff0000")

        changed = state.recolor_layers(mapping, dlg.target_layers())
        self.assertEqual(changed, 2)
        self.assertEqual(state.undo_stack.count(), 1)
        self.assertEqual(first_part.color.lower(), mapping["#ff0000"].lower())
        self.assertIn(custom_path, first_part.route)

        # Single atomic undo restores original color and image pixel color.
        state.undo_stack.undo()
        self.assertEqual(first_part.color.lower(), "#ff0000")
        self.assertEqual(layer.image.pixelColor(0, 0).name().lower(), "#ff0000")
        self.assertIn(custom_path, first_part.route)

    def test_export_test_area_dialog_clips_and_exports_pes(self) -> None:
        win = MainWindow()
        self.addCleanup(_close_window_cleanly, win)

        state = State()
        state.hoop_size = (5.0, 7.0)
        state.add_layer(_make_two_color_layer("Hero", position=(20.0, 20.0), pixel_size=(4.0, 4.0)))
        state.undo_stack.clear()

        win._create_document(state)
        plan = win._flush_active_stitch_plan()
        assert plan is not None
        full_stitches = plan.compute_stats().total_stitches

        with tempfile.TemporaryDirectory() as tmpdir:
            dlg = ExportTestAreaDialog(plan, default_dir=tmpdir, default_basename="hero")
            self.addCleanup(dlg.close)

            # Set a smaller sub-region in the top half of the 16x16mm design [20..36].
            dlg._x0_spin.setValue(20.0)
            dlg._y0_spin.setValue(20.0)
            dlg._x1_spin.setValue(30.0)
            dlg._y1_spin.setValue(27.0)
            self.assertGreater(dlg.clipped_plan.compute_stats().total_stitches, 0)
            self.assertLess(dlg.clipped_plan.compute_stats().total_stitches, full_stitches)

            out_pes = os.path.join(tmpdir, "hero_sample.pes")
            written = dlg.export_to_path(out_pes)
            self.assertTrue(written.exists())
            self.assertGreater(written.stat().st_size, 0)

    def test_test_swatches_dialog_and_builder_create_labeled_tab(self) -> None:
        source_layer = _make_two_color_layer("Badge", pixel_size=(2.0, 2.0))
        dlg = TestSwatchesDialog(source_layer, (5.0, 7.0))
        self.addCleanup(dlg.close)

        # Switch to Fill Method (All 5) and confirm spec.
        fill_idx = dlg._param_combo.findData(SwatchParameter.FILL_METHOD)
        dlg._param_combo.setCurrentIndex(fill_idx)
        spec = dlg.swatch_spec()
        self.assertEqual(spec.parameter, SwatchParameter.FILL_METHOD)

        swatch_state = build_test_swatches_state(
            source_layer,
            hoop_size_inches=(5.0, 7.0),
            spec=spec,
        )
        # 5 swatches + 5 PETSCII TextLayer labels = 10 layers, clean undo stack.
        self.assertEqual(len(swatch_state.layers), 10)
        self.assertTrue(swatch_state.undo_stack.isClean())
        text_layers = [lyr for lyr in swatch_state.layers if isinstance(lyr, TextLayer)]
        self.assertEqual(len(text_layers), 5)
        self.assertEqual([t.text for t in text_layers], ["CONT", "AUTO", "CIRC", "LEGC", "X-ST"])

        # Fallback without selected layer still builds clean labeled row-spacing swatches.
        fallback_state = build_test_swatches_state(
            None,
            hoop_size_inches=(5.0, 7.0),
            spec=SwatchSpec(
                parameter=SwatchParameter.ROW_SPACING,
                start_value=0.30,
                end_value=0.50,
                steps=3,
                include_labels=True,
            ),
        )
        self.assertEqual(len(fallback_state.layers), 6)

    def test_main_window_compact_minimum_size_and_stable_statusbar_resize(self) -> None:
        win = MainWindow()
        self.addCleanup(_close_window_cleanly, win)
        win.show()
        QApplication.processEvents()

        min_hint = win.minimumSizeHint()
        self.assertLessEqual(min_hint.width(), 720)
        self.assertLessEqual(min_hint.height(), 720)
        self.assertTrue(win.statusBar().isVisible())
        self.assertLessEqual(win.statusBar().geometry().bottom(), win.height())

        # Dynamic long hover & telemetry updates must never force MainWindow to resize.
        win.resize(900, 720)
        QApplication.processEvents()
        orig_size = win.size()
        win._cursor_position_label.setText(
            "X: 123.4 mm, Y: 56.7 mm (Col: 42, Row: 18)  |  "
            "Stitch #12,345/98,765 · Crimson [Brother #800] (#FF0000) · 2.4 mm · "
            "Very Long Layer Name / Partition Red [Underlay]"
        )
        win._stitch_telemetry_label.setText(
            "Stitches: 98,765 · Trims: 42 · Jumps: 18 · Colors: 16 · ~85m · "
            "140.0x180.0mm · Hoop Exceeded"
        )
        QApplication.processEvents()
        self.assertEqual(win.size(), orig_size)


if __name__ == "__main__":
    unittest.main()
