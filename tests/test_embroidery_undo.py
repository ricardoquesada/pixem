# Pixem
# Copyright 2025 - Ricardo Quesada

"""Unit tests EU-01..EU-06 for State, Layer, TOML compatibility, Undo commands, and UI sync."""

from __future__ import annotations

import copy
import dataclasses
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

import toml
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

import canvas as canvas_mod
import main_window as main_window_mod
import state as state_mod
from embroidery import DEFAULT_FILL_PARAMS, FillParams, StitchPlanner
from layer import EmbroideryParameters, Layer, LayerProperties, TextLayer
from main_window import MainWindow
from res import rc_resources  # noqa: F401
from state import State

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = PROJECT_ROOT / "examples"


class _FakePreferences(QObject):
    """Hermetic preferences stub so tests never read or mutate host QSettings."""

    STATE_VERSION = 1

    partition_background_color_changed = Signal(str)
    canvas_background_color_changed = Signal(str)
    canvas_hoop_color_changed = Signal(str)
    canvas_handle_color_changed = Signal(str)
    hoop_visible_changed = Signal(bool)
    hoop_size_changed = Signal(tuple)
    grid_visible_changed = Signal(bool)
    grid_size_changed = Signal(float)
    snap_to_grid_changed = Signal(bool)
    snap_to_hoop_changed = Signal(bool)
    snap_to_layers_changed = Signal(bool)

    def get_hoop_size(self) -> tuple[float, float]:
        return (4.0, 4.0)

    def get_hoop_color_name(self) -> str:
        return "#ff0000"

    def get_hoop_visible(self) -> bool:
        return True

    def get_canvas_background_color_name(self) -> str:
        return "#000000"

    def get_partition_foreground_color_name(self) -> str:
        return "#ffffff"

    def get_partition_background_color_name(self) -> str:
        return "#00ff00"

    def get_canvas_handle_color_name(self) -> str:
        return "#ffaa00"

    def get_grid_visible(self) -> bool:
        return False

    def get_grid_size_mm(self) -> float:
        return 10.0

    def get_snap_to_grid(self) -> bool:
        return False

    def get_snap_to_hoop(self) -> bool:
        return False

    def get_snap_to_layers(self) -> bool:
        return False

    def get_open_file_on_startup(self) -> bool:
        return False

    def get_recent_files(self) -> list[str]:
        return []

    def add_recent_file(self, filename: str) -> None:
        pass

    def save_recent_files(self) -> None:
        pass

    def get_window_geometry(self):
        return None

    def get_window_state(self):
        return None

    def set_window_geometry(self, geometry) -> None:
        pass

    def set_window_state(self, state) -> None:
        pass

    def get_default_window_geometry(self):
        return None

    def get_default_window_state(self):
        return None

    def set_default_window_geometry(self, geometry) -> None:
        pass

    def set_default_window_state(self, state) -> None:
        pass

    def set_open_files(self, files: list[str]) -> None:
        pass

    def set_active_file(self, filename: str | None) -> None:
        pass

    def get_last_project_dir(self) -> str:
        return ""

    def set_last_project_dir(self, directory: str) -> None:
        pass

    def get_last_image_dir(self) -> str:
        return ""

    def set_last_image_dir(self, directory: str) -> None:
        pass


def _make_solid_layer(color: str = "#ff0000", w: int = 4, h: int = 4) -> Layer:
    image = QImage(w, h, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    layer = Layer(image)
    layer.name = "Solid"
    layer.create_partitions(QColor("#000000"))
    return layer


class TestEmbroideryUndo(unittest.TestCase):
    """Tests EU-01 through EU-05 covering serialization, undo commands, and export state."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._fake_prefs = _FakePreferences()
        self._pref_patch = patch.object(
            state_mod, "get_global_preferences", return_value=self._fake_prefs, autospec=True
        )
        self._pref_patch.start()
        self.addCleanup(self._pref_patch.stop)

    def test_eu01_backward_and_forward_toml_compatibility(self) -> None:
        """EU-01: Legacy .pixemproj examples and forward-unknown dicts load cleanly."""
        example_names = [
            "pacman.pixemproj",
            "bcquest.pixemproj",
            "outrun.pixemproj",
            "outrun_bis.pixemproj",
        ]
        for filename in example_names:
            with self.subTest(filename=filename):
                filepath = str(EXAMPLES_DIR / filename)
                with open(filepath, encoding="utf-8") as f:
                    raw_toml = toml.load(f)
                state = State.load_from_filename(filepath)
                self.assertIsNotNone(state)
                self.assertIsInstance(state.properties.hoop_size, tuple)
                self.assertIsNone(state.properties.embroidery_export_filename)
                self.assertGreater(len(state.layers), 0)
                for layer in state.layers:
                    self.assertIsInstance(layer.properties.position, tuple)
                    self.assertIsInstance(layer.properties.pixel_size, tuple)
                    params = layer.embroidery_params
                    raw_ep = raw_toml["layers"][layer.uuid].get("embroidery_params", {})
                    self.assertEqual(
                        params.odd_pixel_angle_degrees,
                        raw_ep.get("odd_pixel_angle_degrees", 0),
                    )
                    self.assertEqual(
                        params.even_pixel_angle_degrees,
                        raw_ep.get("even_pixel_angle_degrees", 90),
                    )
                    self.assertEqual(
                        params.fill_underlay,
                        raw_ep.get("fill_underlay", True),
                    )
                    self.assertAlmostEqual(
                        params.row_spacing_mm,
                        raw_ep.get("row_spacing_mm", 0.35),
                    )
                    self.assertEqual(
                        params.cross_stitch_passes,
                        raw_ep.get("cross_stitch_passes", 1),
                    )

        # Forward-compatibility: unknown keys in StateProperties, LayerProperties,
        # and EmbroideryParameters.
        base_state = State()
        base_layer = _make_solid_layer()
        base_state.add_layer(base_layer)
        raw_dict = base_state.to_dict()
        raw_dict["properties"]["hoop_size"] = [5.0, 7.0]
        raw_dict["properties"]["future_state_flag"] = "ignored"
        layer_dict = next(iter(raw_dict["layers"].values()))
        layer_dict["properties"]["position"] = [12.5, 8.0]
        layer_dict["properties"]["pixel_size"] = [3.0, 3.0]
        layer_dict["properties"]["future_layer_key"] = True
        layer_dict["embroidery_params"] = {
            "fill_method": "cross_stitch",
            "fill_angle_deg": [0, 90],
            "future_param": 999,
        }

        reloaded = State.from_dict(raw_dict)
        self.assertEqual(reloaded.properties.hoop_size, (5.0, 7.0))
        self.assertIsInstance(reloaded.properties.hoop_size, tuple)
        self.assertIsNone(reloaded.properties.embroidery_export_filename)
        reloaded_layer = reloaded.layers[0]
        self.assertEqual(reloaded_layer.properties.position, (12.5, 8.0))
        self.assertIsInstance(reloaded_layer.properties.position, tuple)
        self.assertEqual(reloaded_layer.properties.pixel_size, (3.0, 3.0))
        self.assertIsInstance(reloaded_layer.properties.pixel_size, tuple)
        self.assertEqual(reloaded_layer.embroidery_params.fill_method, "cross_stitch")
        self.assertAlmostEqual(reloaded_layer.embroidery_params.row_spacing_mm, 0.35)
        self.assertEqual(reloaded_layer.embroidery_params.cross_stitch_passes, 1)

    def test_eu02_embroidery_params_undo_redo_and_signal(self) -> None:
        """EU-02: set_layer_embroidery_params emits on push/undo/redo and skips no-ops."""
        state = State()
        layer = _make_solid_layer()
        state.add_layer(layer)
        state.undo_stack.clear()

        emitted: list[Layer] = []
        state.layer_embroidery_params_changed.connect(emitted.append)

        initial_params = copy.deepcopy(layer.embroidery_params)
        new_params = copy.deepcopy(initial_params)
        new_params.fill_method = "cross_stitch"
        new_params.cross_stitch_passes = 2
        new_params.row_spacing_mm = 0.45

        state.set_layer_embroidery_params(layer, new_params)
        self.assertEqual(len(emitted), 1)
        self.assertIs(emitted[-1], layer)
        self.assertFalse(state.undo_stack.isClean())
        self.assertEqual(state.undo_stack.count(), 1)
        self.assertEqual(layer.embroidery_params, new_params)

        # Identical parameter assignment must be a no-op
        state.set_layer_embroidery_params(layer, copy.deepcopy(new_params))
        self.assertEqual(len(emitted), 1)
        self.assertEqual(state.undo_stack.count(), 1)

        # Undo restores initial params and marks clean
        state.undo_stack.undo()
        self.assertEqual(len(emitted), 2)
        self.assertEqual(layer.embroidery_params, initial_params)
        self.assertTrue(state.undo_stack.isClean())

        # Redo re-applies updated params
        state.undo_stack.redo()
        self.assertEqual(len(emitted), 3)
        self.assertEqual(layer.embroidery_params, new_params)

        # Foreign layer is safely ignored
        foreign = _make_solid_layer("#00ff00")
        state.set_layer_embroidery_params(foreign, initial_params)
        self.assertEqual(len(emitted), 3)
        self.assertEqual(state.undo_stack.count(), 1)

    def test_eu03_update_embroidery_params_merge_with(self) -> None:
        """EU-03: Strict single-field mergeWith coalesces consecutive slider drags safely."""
        state = State()
        layer1 = _make_solid_layer("#ff0000")
        layer2 = _make_solid_layer("#0000ff")
        state.add_layer(layer1)
        state.add_layer(layer2)
        state.undo_stack.clear()

        # 1. Consecutive single-field edits on layer1 merge into a single command
        for comp in (0.1, 0.2, 0.35):
            p = copy.deepcopy(layer1.embroidery_params)
            p.pull_compensation_mm = comp
            state.set_layer_embroidery_params(layer1, p)

        self.assertEqual(state.undo_stack.count(), 1)
        self.assertAlmostEqual(layer1.embroidery_params.pull_compensation_mm, 0.35)

        # 2. Switching field to fill_method does NOT merge
        p_fill = copy.deepcopy(layer1.embroidery_params)
        p_fill.fill_method = "cross_stitch"
        state.set_layer_embroidery_params(layer1, p_fill)
        self.assertEqual(state.undo_stack.count(), 2)

        # 3. Multi-field edit does NOT merge (not even with another edit)
        p_multi = copy.deepcopy(layer1.embroidery_params)
        p_multi.max_stitch_length_mm = 7.5
        p_multi.row_spacing_mm = 0.5
        state.set_layer_embroidery_params(layer1, p_multi)
        self.assertEqual(state.undo_stack.count(), 3)

        p_multi_2 = copy.deepcopy(layer1.embroidery_params)
        p_multi_2.max_stitch_length_mm = 9.0
        p_multi_2.row_spacing_mm = 0.6
        state.set_layer_embroidery_params(layer1, p_multi_2)
        self.assertEqual(state.undo_stack.count(), 4)

        # 4. Cross-layer same-field edit does NOT merge
        p_l1 = copy.deepcopy(layer1.embroidery_params)
        p_l1.odd_pixel_angle_degrees = 45
        state.set_layer_embroidery_params(layer1, p_l1)
        p_l2 = copy.deepcopy(layer2.embroidery_params)
        p_l2.odd_pixel_angle_degrees = 45
        state.set_layer_embroidery_params(layer2, p_l2)
        self.assertEqual(state.undo_stack.count(), 6)

        # Stepping undo back to bottom restores initial pull_compensation_mm=0.0 cleanly
        while state.undo_stack.canUndo():
            state.undo_stack.undo()
        self.assertAlmostEqual(layer1.embroidery_params.pull_compensation_mm, 0.0)
        self.assertEqual(layer1.embroidery_params.fill_method, "contour_fill")
        self.assertEqual(layer2.embroidery_params.odd_pixel_angle_degrees, 0)

    def test_eu04_update_text_layer_preserves_embroidery_params_and_partitions(self) -> None:
        """EU-04: Editing TextLayer preserves custom embroidery_params and generates partitions."""
        state = State()
        txt_layer = TextLayer("AB", ":/fonts/petscii-charset.bin", "#ff0000")
        txt_layer.name = "Banner"
        txt_layer.properties = LayerProperties(position=(5.0, 5.0), pixel_size=(2.0, 2.0))
        txt_layer.create_partitions(QColor("#000000"))
        self.assertGreater(len(txt_layer.partitions), 0)
        state.add_layer(txt_layer)

        custom_params = EmbroideryParameters(
            fill_method="cross_stitch",
            cross_stitch_passes=2,
            pull_compensation_mm=0.35,
            fill_underlay=False,
            row_spacing_mm=0.4,
        )
        state.set_layer_embroidery_params(txt_layer, custom_params)
        old_partitions_count = len(txt_layer.partitions)

        state.update_text_layer(txt_layer, "CD", ":/fonts/petscii-charset.bin", "#00ff00")

        updated = state.layers[0]
        self.assertIsInstance(updated, TextLayer)
        self.assertEqual(updated.text, "CD")
        self.assertEqual(updated.color_name, "#00ff00")
        self.assertEqual(updated.embroidery_params, custom_params)
        self.assertGreater(len(updated.partitions), 0)
        self.assertEqual(
            next(iter(updated.partitions.values())).color.lower(),
            "#00ff00",
        )
        # Ensure updated layer actually stitches cleanly without empty-partition regression
        plan = StitchPlanner().plan_project(state.layers, state.hoop_size)
        self.assertGreater(plan.compute_stats().total_stitches, 0)

        # Undo restores original text, color, partitions, and custom embroidery_params
        state.undo_stack.undo()
        restored = state.layers[0]
        self.assertEqual(restored.text, "AB")
        self.assertEqual(restored.color_name, "#ff0000")
        self.assertEqual(len(restored.partitions), old_partitions_count)
        self.assertEqual(restored.embroidery_params, custom_params)

        # Redo brings back updated text + partitions + custom params
        state.undo_stack.redo()
        redone = state.layers[0]
        self.assertEqual(redone.text, "CD")
        self.assertEqual(redone.color_name, "#00ff00")
        self.assertGreater(len(redone.partitions), 0)
        self.assertEqual(redone.embroidery_params, custom_params)

    def test_eu05_export_filename_non_collision(self) -> None:
        """EU-05: embroidery_export_filename stays distinct from legacy SVG export_filename."""
        state = State.load_from_filename(str(EXAMPLES_DIR / "outrun.pixemproj"))
        self.assertIsNotNone(state)
        legacy_svg_path = state.properties.export_filename
        self.assertEqual(legacy_svg_path, "/Volumes/riq_data/progs/embroidery/pixel/svg/outrun.svg")
        self.assertIsNone(state.properties.embroidery_export_filename)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_pes = os.path.join(tmpdir, "outrun.pes")
            plan = state.export_to_embroidery(tmp_pes)
            self.assertGreater(plan.compute_stats().total_stitches, 0)
            self.assertTrue(os.path.exists(tmp_pes))
            self.assertEqual(state.properties.embroidery_export_filename, tmp_pes)
            self.assertEqual(state.properties.export_filename, legacy_svg_path)

            reloaded = State.from_dict(state.to_dict())
            self.assertEqual(reloaded.properties.embroidery_export_filename, tmp_pes)
            self.assertEqual(reloaded.properties.export_filename, legacy_svg_path)

    def test_eu06_main_window_embroidery_ui_sync_and_undo(self) -> None:
        """EU-06: MainWindow dock controls push undoable updates and sync via signals cleanly."""
        with (
            patch.object(
                main_window_mod,
                "get_global_preferences",
                return_value=self._fake_prefs,
                autospec=True,
            ),
            patch.object(
                canvas_mod,
                "get_global_preferences",
                return_value=self._fake_prefs,
                autospec=True,
            ),
        ):
            window = MainWindow()
            try:
                # 1. Empty window null-state guard must never raise.
                window._on_update_embroidery_property()
                self.assertFalse(window._embroidery_params_editor.isEnabled())

                # 2. Verify dock contains new Milestone 4 controls properly.
                cross_idx = window._fill_method_combo.findData("cross_stitch")
                self.assertGreaterEqual(cross_idx, 0)
                self.assertAlmostEqual(window._row_spacing_spinbox.minimum(), 0.15)
                self.assertAlmostEqual(window._row_spacing_spinbox.maximum(), 2.0)
                self.assertEqual(window._cross_stitch_passes_spinbox.minimum(), 1)
                self.assertEqual(window._cross_stitch_passes_spinbox.maximum(), 2)
                self.assertIs(
                    window._fill_underlay_checkbox.parent(), window._embroidery_params_editor
                )

                state1 = State()
                layer1 = _make_solid_layer("#ff0000")
                state1.add_layer(layer1)
                state1.undo_stack.clear()
                window._create_document(state1)

                # 3. Switching UI fill method to cross_stitch updates state via undo stack.
                window._fill_method_combo.setCurrentIndex(cross_idx)
                self.assertEqual(layer1.embroidery_params.fill_method, "cross_stitch")
                self.assertEqual(state1.undo_stack.count(), 1)
                self.assertTrue(window._cross_stitch_passes_spinbox.isEnabled())
                self.assertFalse(window._row_spacing_spinbox.isEnabled())
                self.assertFalse(window._odd_angle_spinbox.isEnabled())
                self.assertFalse(window._fill_underlay_checkbox.isEnabled())

                window._cross_stitch_passes_spinbox.setValue(2)
                self.assertEqual(layer1.embroidery_params.cross_stitch_passes, 2)
                self.assertEqual(state1.undo_stack.count(), 2)

                # 4. Switching to auto_fill enables row spacing + angles + underlay.
                auto_idx = window._fill_method_combo.findData("auto_fill")
                self.assertGreaterEqual(auto_idx, 0)
                window._fill_method_combo.setCurrentIndex(auto_idx)
                window._row_spacing_spinbox.setValue(0.45)
                self.assertTrue(window._row_spacing_spinbox.isEnabled())
                self.assertTrue(window._odd_angle_spinbox.isEnabled())
                self.assertTrue(window._fill_underlay_checkbox.isEnabled())
                self.assertFalse(window._cross_stitch_passes_spinbox.isEnabled())
                self.assertAlmostEqual(layer1.embroidery_params.row_spacing_mm, 0.45)

                # 5. Undo updates dock widgets cleanly via
                # layer_embroidery_params_changed without re-pushing.
                count_before_undo = state1.undo_stack.count()
                state1.undo_stack.undo()
                self.assertAlmostEqual(layer1.embroidery_params.row_spacing_mm, 0.35)
                self.assertAlmostEqual(window._row_spacing_spinbox.value(), 0.35)
                self.assertEqual(state1.undo_stack.count(), count_before_undo)

                # 6. Direct State mutation & tab switching disconnect/reconnect cleanly.
                state2 = State()
                layer2 = _make_solid_layer("#00aa00")
                state2.add_layer(layer2)
                state2.undo_stack.clear()
                window._create_document(state2)

                # Mutating inactive tab1 must not hijack dock display for active tab2.
                p_inactive = copy.deepcopy(layer1.embroidery_params)
                p_inactive.pull_compensation_mm = 0.77
                state1.set_layer_embroidery_params(layer1, p_inactive)
                self.assertAlmostEqual(window._pull_compensation_spinbox.value(), 0.0)

                # Mutating active tab2 syncs dock immediately without pushing duplicate command.
                p_active = copy.deepcopy(layer2.embroidery_params)
                p_active.fill_method = "cross_stitch"
                p_active.cross_stitch_passes = 2
                state2.set_layer_embroidery_params(layer2, p_active)
                self.assertEqual(window._fill_method_combo.currentData(), "cross_stitch")
                self.assertEqual(window._cross_stitch_passes_spinbox.value(), 2)
                self.assertEqual(state2.undo_stack.count(), 1)

                state1.undo_stack.setClean()
                state2.undo_stack.setClean()
            finally:
                window.close()

    def test_eu07_corrupt_embroidery_params_and_malformed_project_sanitization(self) -> None:
        """Corrupt params sanitize on load, bad TOML returns None, export opts persist."""
        base_state = State()
        layer = _make_solid_layer()
        base_state.add_layer(layer)
        raw_dict = base_state.to_dict()
        raw_dict["properties"]["embroidery_origin_mode"] = "invalid_mode"
        raw_dict["properties"]["embroidery_snap_to_pec"] = "yes"
        layer_dict = next(iter(raw_dict["layers"].values()))
        layer_dict["embroidery_params"] = {
            "fill_method": "zigzag",
            "pull_compensation_mm": float("nan"),
            "max_stitch_length_mm": 0.01,
            "row_spacing_mm": 99.0,
            "cross_stitch_passes": True,
            "odd_pixel_angle_degrees": -45,
            "fill_underlay": "false",
        }

        reloaded = State.from_dict(raw_dict)
        self.assertEqual(reloaded.properties.embroidery_origin_mode, "design_center")
        self.assertFalse(reloaded.properties.embroidery_snap_to_pec)
        ep = reloaded.layers[0].embroidery_params
        self.assertEqual(ep.fill_method, "contour_fill")
        self.assertAlmostEqual(ep.pull_compensation_mm, 0.0)
        self.assertAlmostEqual(ep.max_stitch_length_mm, 0.2)
        self.assertAlmostEqual(ep.row_spacing_mm, 2.0)
        self.assertEqual(ep.cross_stitch_passes, 1)
        self.assertEqual(ep.odd_pixel_angle_degrees, 315)
        self.assertTrue(ep.fill_underlay)

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_toml = os.path.join(tmpdir, "corrupt.pixemproj")
            Path(bad_toml).write_text("[broken\n=invalid", encoding="utf-8")
            self.assertIsNone(State.load_from_filename(bad_toml))

            out_pes = os.path.join(tmpdir, "saved.pes")
            reloaded.export_to_embroidery(out_pes, origin_mode="hoop_center", snap_to_pec=True)
            self.assertEqual(reloaded.properties.embroidery_origin_mode, "hoop_center")
            self.assertTrue(reloaded.properties.embroidery_snap_to_pec)

            rt = State.from_dict(reloaded.to_dict())
            self.assertEqual(rt.properties.embroidery_origin_mode, "hoop_center")
            self.assertTrue(rt.properties.embroidery_snap_to_pec)

    def test_merged_spinbox_roundtrip_restores_clean_undo_stack_and_export_marks_dirty(
        self,
    ) -> None:
        """Round-tripped merged spinbox edits become obsolete; export defaults use undo stack."""
        state = State()
        layer = _make_solid_layer()
        state.add_layer(layer)
        clean_count = state.undo_stack.count()
        state.undo_stack.setClean()
        self.assertTrue(state.undo_stack.isClean())

        p_step1 = copy.deepcopy(layer.embroidery_params)
        p_step1.row_spacing_mm = 0.40
        state.set_layer_embroidery_params(layer, p_step1)
        self.assertFalse(state.undo_stack.isClean())
        self.assertEqual(state.undo_stack.count(), clean_count + 1)

        p_back = copy.deepcopy(p_step1)
        p_back.row_spacing_mm = 0.35
        state.set_layer_embroidery_params(layer, p_back)
        self.assertEqual(state.undo_stack.count(), clean_count)
        self.assertTrue(state.undo_stack.isClean())

        with tempfile.TemporaryDirectory() as tmpdir:
            ephemeral_pes = os.path.join(tmpdir, "ephemeral.pes")
            state.export_to_embroidery(
                ephemeral_pes,
                origin_mode="hoop_center",
                snap_to_pec=True,
                remember_settings=False,
            )
            self.assertTrue(state.undo_stack.isClean())
            self.assertIsNone(state.properties.embroidery_export_filename)
            self.assertEqual(state.properties.embroidery_origin_mode, "design_center")
            self.assertFalse(state.properties.embroidery_snap_to_pec)

            saved_pes = os.path.join(tmpdir, "remembered.pes")
            state.export_to_embroidery(
                saved_pes,
                origin_mode="hoop_center",
                snap_to_pec=True,
                remember_settings=True,
            )
            self.assertFalse(state.undo_stack.isClean())
            self.assertEqual(state.properties.embroidery_export_filename, saved_pes)
            self.assertEqual(state.properties.embroidery_origin_mode, "hoop_center")
            self.assertTrue(state.properties.embroidery_snap_to_pec)

            state.undo_stack.undo()
            self.assertTrue(state.undo_stack.isClean())
            self.assertIsNone(state.properties.embroidery_export_filename)
            self.assertEqual(state.properties.embroidery_origin_mode, "design_center")
            self.assertFalse(state.properties.embroidery_snap_to_pec)

            state.undo_stack.redo()
            self.assertFalse(state.undo_stack.isClean())
            self.assertEqual(state.properties.embroidery_export_filename, saved_pes)
            self.assertEqual(state.properties.embroidery_origin_mode, "hoop_center")
            self.assertTrue(state.properties.embroidery_snap_to_pec)

    def test_embroidery_defaults_match_single_source_of_truth(self) -> None:
        """All 9 default embroidery parameters stay synchronized across models and fallbacks."""
        ep_defaults = EmbroideryParameters()
        fp_defaults = FillParams()
        from_none = FillParams.from_obj(None)
        from_empty = FillParams.from_obj(object())
        for f in dataclasses.fields(EmbroideryParameters):
            with self.subTest(field=f.name):
                canonical = getattr(DEFAULT_FILL_PARAMS, f.name)
                self.assertEqual(getattr(ep_defaults, f.name), canonical)
                self.assertEqual(getattr(fp_defaults, f.name), canonical)
                self.assertEqual(getattr(from_none, f.name), canonical)
                self.assertEqual(getattr(from_empty, f.name), canonical)


if __name__ == "__main__":
    unittest.main()
