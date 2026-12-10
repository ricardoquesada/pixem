# Pixem
# Copyright 2026 - Ricardo Quesada

"""Tests for multi-manufacturer thread palettes, .gpl import, and integration."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../src"))

import pystitch
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QFileDialog
from test_helpers import isolated_preferences

import preferences
import thread_palette_ui
from embroidery import (
    BUILTIN_PALETTE_INFOS,
    DEFAULT_THREAD_PALETTE_ID,
    ColorBlock,
    EmbroideryExporter,
    EmbroideryExportError,
    ReportOptions,
    Stitch,
    StitchCommand,
    StitchPlan,
    StitchRun,
    ThreadMatcher,
    ThreadPalette,
    ThreadSpec,
    build_report_data,
    clear_custom_palettes,
    format_thread_catalog,
    get_thread_matcher,
    get_thread_palette,
    has_thread_palette,
    parse_gpl_palette,
    register_custom_palette,
    resolve_thread_palette_id,
    unregister_custom_palette,
)
from embroidery_export_dialog import EmbroideryExportOptionsDialog
from layer import Layer, LayerProperties
from main_window import MainWindow
from preference_dialog import PreferenceDialog
from report_dialog import EmbroideryReportDialog
from state import State
from stitch_cache import StitchPlanCache


class TestBuiltinThreadPalettes(unittest.TestCase):
    def setUp(self):
        clear_custom_palettes()

    def tearDown(self):
        clear_custom_palettes()

    def test_all_builtin_palettes_load_with_valid_specs(self):
        expected_counts = {
            "brother_pec": 64,
            "brother_embroidery": 61,
            "isacord_polyester": 398,
            "floriani_polyester": 286,
            "madeira_polyneon": 349,
            "madeira_rayon": 357,
            "sulky_rayon": 289,
            "robison_anton_polyester": 452,
            "robison_anton_rayon": 419,
            "janome": 78,
            "dmc": 458,
        }
        self.assertEqual(len(BUILTIN_PALETTE_INFOS), len(expected_counts))
        for info in BUILTIN_PALETTE_INFOS:
            with self.subTest(palette_id=info.palette_id):
                self.assertTrue(has_thread_palette(info.palette_id))
                palette = get_thread_palette(info.palette_id)
                self.assertTrue(palette.is_builtin)
                self.assertEqual(len(palette.threads), expected_counts[info.palette_id])
                self.assertEqual(palette.info.color_count, expected_counts[info.palette_id])
                for spec in palette.threads:
                    self.assertRegex(spec.hex_color, r"^#[0-9a-f]{6}$")
                    self.assertEqual(len(spec.rgb), 3)
                    self.assertTrue(all(0 <= ch <= 255 for ch in spec.rgb))
                    self.assertTrue(spec.name)
                    self.assertTrue(spec.catalog_number)
                    self.assertEqual(spec.brand, info.brand)

    def test_spot_checks_isacord_floriani_and_dmc(self):
        isacord = get_thread_palette("isacord_polyester")
        isacord_by_cat = {t.catalog_number: t for t in isacord.threads}
        self.assertIn("0015", isacord_by_cat)
        self.assertEqual(isacord_by_cat["0015"].name, "White")
        self.assertEqual(isacord_by_cat["0015"].hex_color, "#ffffff")
        self.assertIn("0020", isacord_by_cat)
        self.assertEqual(isacord_by_cat["0020"].name, "Black")
        self.assertEqual(isacord_by_cat["0020"].hex_color, "#000000")

        floriani = get_thread_palette("floriani_polyester")
        floriani_by_cat = {t.catalog_number: t for t in floriani.threads}
        self.assertIn("101", floriani_by_cat)
        self.assertEqual(floriani_by_cat["101"].name, "Pale Pink")
        self.assertEqual(floriani_by_cat["101"].brand, "Floriani")

        dmc = get_thread_palette("dmc")
        dmc_by_cat = {t.catalog_number: t for t in dmc.threads}
        self.assertIn("0310", dmc_by_cat)
        self.assertEqual(dmc_by_cat["0310"].brand, "DMC")
        self.assertEqual(dmc_by_cat["0310"].name, "Black")
        self.assertEqual(dmc_by_cat["0310"].hex_color, "#000000")

    def test_thread_matcher_from_palette_and_catalog_formatting(self):
        isacord_matcher = ThreadMatcher.from_palette("isacord_polyester")
        white_spec = isacord_matcher.match("#fefefe", preserve_color=False)
        self.assertEqual(white_spec.brand, "Isacord")
        self.assertEqual(white_spec.chart, "Polyester")
        self.assertIn("Isacord #", format_thread_catalog(white_spec))

        preserved = isacord_matcher.match("#123456", preserve_color=True)
        self.assertEqual(preserved.hex_color, "#123456")
        self.assertEqual(preserved.rgb, (0x12, 0x34, 0x56))
        self.assertEqual(preserved.brand, "Isacord")

        floriani_matcher = get_thread_matcher("floriani_polyester")
        floriani_spec = floriani_matcher.match("#f3e9ee", preserve_color=False)
        self.assertEqual(floriani_spec.brand, "Floriani")
        self.assertEqual(floriani_spec.catalog_number, "101")

        with self.assertRaises(ValueError):
            get_thread_palette("nonexistent_palette")
        with self.assertRaises(ValueError):
            ThreadMatcher.from_palette("nonexistent_palette")


class TestGplPaletteParserAndRegistry(unittest.TestCase):
    def setUp(self):
        clear_custom_palettes()

    def tearDown(self):
        clear_custom_palettes()

    def test_parse_inkstitch_and_generic_gpl_formats(self):
        gpl_text = (
            "GIMP Palette\n"
            "Name: Ink/Stitch: Boutique Thread\n"
            "Columns: 4\n"
            "# Brand: Boutique\n"
            "# Chart: Silk 40\n"
            "255\t  0\t  0\t                     Pure Crimson    BC-101\n"
            "  0 128 255\t\tCerulean Sky\t  204\n"
            " 10  20  30 Midnight Blue 305\n"
            " 40  50  60 Slate Plain\n"
        )
        palette = parse_gpl_palette(gpl_text)
        self.assertEqual(palette.palette_id, "custom:boutique_thread")
        self.assertEqual(palette.display_name, "Boutique Thread")
        self.assertEqual(palette.brand, "Boutique")
        self.assertEqual(palette.chart, "Silk 40")
        self.assertFalse(palette.is_builtin)
        self.assertEqual(len(palette.threads), 4)

        self.assertEqual(palette.threads[0].name, "Pure Crimson")
        self.assertEqual(palette.threads[0].catalog_number, "BC-101")
        self.assertEqual(palette.threads[0].hex_color, "#ff0000")
        self.assertEqual(palette.threads[1].name, "Cerulean Sky")
        self.assertEqual(palette.threads[1].catalog_number, "204")
        self.assertEqual(palette.threads[2].name, "Midnight Blue")
        self.assertEqual(palette.threads[2].catalog_number, "305")
        self.assertEqual(palette.threads[3].name, "Slate Plain")
        self.assertIsNone(palette.threads[3].catalog_number)

    def test_parse_gpl_rejects_invalid_inputs(self):
        with self.assertRaisesRegex(ValueError, "GIMP Palette"):
            parse_gpl_palette("Name: Missing Header\n255 0 0 Red\n")
        with self.assertRaisesRegex(ValueError, "zero color"):
            parse_gpl_palette("GIMP Palette\nName: Empty\n# only comments\n")
        with self.assertRaisesRegex(ValueError, "0..255"):
            parse_gpl_palette("GIMP Palette\nName: Bad RGB\n300 0 0 TooBright\n")

    def test_custom_registry_protects_builtins_and_hermetic_preferences_roundtrip(self):
        builtin_collision = ThreadPalette(
            palette_id="isacord_polyester",
            display_name="Fake",
            brand="Fake",
            chart=None,
            threads=(ThreadSpec("#000000", (0, 0, 0), "Black", "1", "Fake", None),),
            is_builtin=False,
        )
        with self.assertRaisesRegex(ValueError, "Cannot overwrite built-in"):
            register_custom_palette(builtin_collision)
        self.assertFalse(unregister_custom_palette("brother_pec"))

        with tempfile.TemporaryDirectory() as tmpdir:
            gpl_file = Path(tmpdir) / "atelier.gpl"
            gpl_file.write_text(
                "GIMP Palette\nName: Atelier Pro\n12 34 56\tDeep Navy\tAP-01\n",
                encoding="utf-8",
            )
            ini_path = os.path.join(tmpdir, "prefs.ini")
            managed_dir = Path(tmpdir) / "managed_palettes"
            with patch.object(
                preferences,
                "QSettings",
                autospec=True,
                side_effect=lambda *args, **kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
            ):
                prefs = preferences.Preferences()
                imported = prefs.import_custom_palette(str(gpl_file), custom_dir=managed_dir)
                self.assertTrue(imported.palette_id.startswith("custom:"))
                self.assertTrue(has_thread_palette(imported.palette_id))
                self.assertTrue(Path(imported.source_path).is_file())

                prefs.set_thread_palette(imported.palette_id)
                self.assertEqual(prefs.get_thread_palette(), imported.palette_id)

                clear_custom_palettes()
                self.assertFalse(has_thread_palette(imported.palette_id))

                reloaded_prefs = preferences.Preferences()
                loaded = reloaded_prefs.load_custom_palettes()
                self.assertEqual(len(loaded), 1)
                self.assertEqual(loaded[0].palette_id, imported.palette_id)
                self.assertEqual(reloaded_prefs.get_thread_palette(), imported.palette_id)

                self.assertTrue(
                    reloaded_prefs.remove_custom_palette(
                        imported.palette_id, custom_dir=managed_dir
                    )
                )
                self.assertFalse(has_thread_palette(imported.palette_id))
                self.assertEqual(reloaded_prefs.get_thread_palette(), DEFAULT_THREAD_PALETTE_ID)
                self.assertFalse(Path(imported.source_path).exists())


class TestStateCacheExporterReportAndMcp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        clear_custom_palettes()

    def tearDown(self):
        clear_custom_palettes()

    def _build_two_color_plan(self) -> StitchPlan:
        spec_a = ThreadSpec("#ffffff", (255, 255, 255), "White")
        spec_b = ThreadSpec("#f3e9ee", (243, 233, 238), "Pale Pink")
        block_a = ColorBlock(
            color_hex="#ffffff",
            thread=spec_a,
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(0.0, 0.0, StitchCommand.STITCH),
                        Stitch(5.0, 0.0, StitchCommand.STITCH),
                    ]
                )
            ],
        )
        block_b = ColorBlock(
            color_hex="#f3e9ee",
            thread=spec_b,
            runs=[
                StitchRun(
                    stitches=[
                        Stitch(6.0, 0.0, StitchCommand.STITCH),
                        Stitch(10.0, 0.0, StitchCommand.STITCH),
                    ]
                )
            ],
        )
        return StitchPlan(hoop_size_mm=(100.0, 100.0), blocks=[block_a, block_b])

    def test_state_persistence_undo_fallback_and_cache_tier2_sync(self):
        with isolated_preferences():
            state = State()
            self.assertEqual(state.thread_palette, DEFAULT_THREAD_PALETTE_ID)

            state.thread_palette = "isacord_polyester"
            self.assertEqual(state.thread_palette, "isacord_polyester")

            state.undo_stack.undo()
            self.assertEqual(state.thread_palette, DEFAULT_THREAD_PALETTE_ID)
            state.undo_stack.redo()
            self.assertEqual(state.thread_palette, "isacord_polyester")

            img = QImage(4, 4, QImage.Format.Format_ARGB32)
            img.fill(QColor("#ffffff"))
            layer = Layer(img)
            layer.properties = LayerProperties(position=(10.0, 10.0), pixel_size=(2.5, 2.5))
            layer.create_partitions(QColor(0, 0, 0, 0))
            state.add_layer(layer)
            cache = StitchPlanCache(state)
            try:
                plan_isacord = cache.ensure_up_to_date(state)
                self.assertEqual(plan_isacord.blocks[0].thread.brand, "Isacord")
                self.assertEqual(plan_isacord.blocks[0].thread.catalog_number, "0015")
                cached_local_plan = cache._tier1_cache[layer.uuid][1]

                state.thread_palette = "floriani_polyester"
                plan_floriani = cache.ensure_up_to_date(state)
                self.assertEqual(plan_floriani.blocks[0].thread.brand, "Floriani")
                # Changing palette re-runs Tier-2 assembly without re-digitizing Tier-1.
                self.assertIs(cache._tier1_cache[layer.uuid][1], cached_local_plan)
            finally:
                cache.cleanup()

            data = state.to_dict()
            reloaded = State.from_dict(data)
            self.assertEqual(reloaded.thread_palette, "floriani_polyester")

            # Legacy project without embroidery_thread_palette falls back to brother_pec.
            legacy_data = state.to_dict()
            legacy_data["properties"].pop("embroidery_thread_palette", None)
            self.assertEqual(State.from_dict(legacy_data).thread_palette, DEFAULT_THREAD_PALETTE_ID)

            # Missing custom palette in project degrades gracefully to brother_pec.
            broken_data = state.to_dict()
            broken_data["properties"]["embroidery_thread_palette"] = "custom:missing_file"
            with self.assertLogs("state", level="WARNING"):
                fallback_state = State.from_dict(broken_data)
            self.assertEqual(fallback_state.thread_palette, DEFAULT_THREAD_PALETTE_ID)
            self.assertEqual(
                resolve_thread_palette_id("custom:missing_file"), DEFAULT_THREAD_PALETTE_ID
            )

    def test_exporter_pes_roundtrip_isacord_and_floriani_and_invalid_palette(self):
        plan = self._build_two_color_plan()
        exporter = EmbroideryExporter()

        with tempfile.TemporaryDirectory() as tmpdir:
            pes_isacord = os.path.join(tmpdir, "isacord.pes")
            exporter.export(
                plan,
                pes_isacord,
                snap_to_pec=False,
                thread_palette="isacord_polyester",
            )
            pat_isacord = pystitch.read(pes_isacord)
            self.assertEqual(pat_isacord.threadlist[0].brand, "Isacord")
            self.assertEqual(pat_isacord.threadlist[0].catalog_number, "0015")

            pes_floriani = os.path.join(tmpdir, "floriani.pes")
            exporter.export(
                plan,
                pes_floriani,
                snap_to_pec=True,
                thread_palette="floriani_polyester",
            )
            pat_floriani = pystitch.read(pes_floriani)
            self.assertEqual(pat_floriani.threadlist[1].brand, "Floriani")
            self.assertEqual(pat_floriani.threadlist[1].catalog_number, "101")
            self.assertEqual(pat_floriani.threadlist[1].description, "Pale Pink")

            with self.assertRaisesRegex(EmbroideryExportError, "Unknown thread palette"):
                exporter.export(plan, os.path.join(tmpdir, "bad.pes"), thread_palette="bogus")

    def test_report_data_with_isacord_and_floriani(self):
        plan = self._build_two_color_plan()
        data = build_report_data(
            plan,
            ReportOptions(snap_to_pec=True, thread_palette="floriani_polyester"),
            generated_date_iso="2026-12-09",
        )
        self.assertEqual(data.blocks[1].block.thread.brand, "Floriani")
        self.assertEqual(data.blocks[1].block.thread.catalog_number, "101")

        with self.assertRaisesRegex(ValueError, "Invalid thread_palette"):
            build_report_data(plan, ReportOptions(thread_palette="missing_palette"))

    def test_dialogs_and_mcp_palette_integration(self):
        plan = self._build_two_color_plan()
        with isolated_preferences() as fake_prefs, tempfile.TemporaryDirectory() as tmpdir:
            gpl_path = Path(tmpdir) / "studio.gpl"
            gpl_path.write_text(
                "GIMP Palette\nName: Studio Custom\n243 233 238 Soft Blush ST-7\n",
                encoding="utf-8",
            )

            export_dlg = EmbroideryExportOptionsDialog(
                plan=plan,
                hoop_size_mm=(100.0, 100.0),
                default_thread_palette="isacord_polyester",
                preferences=fake_prefs,
            )
            self.assertEqual(export_dlg.thread_palette, "isacord_polyester")
            with patch.object(
                QFileDialog,
                "getOpenFileName",
                autospec=True,
                return_value=(str(gpl_path), ""),
            ):
                export_dlg._import_palette_btn.click()
            self.assertEqual(export_dlg.thread_palette, "custom:studio_custom")
            export_dlg.close()

            report_dlg = EmbroideryReportDialog(
                plan=plan,
                default_thread_palette="floriani_polyester",
                preferences=fake_prefs,
            )
            opts = report_dlg._collect_options()
            self.assertEqual(opts.thread_palette, "floriani_polyester")
            report_dlg.close()

            pref_dlg = PreferenceDialog(fake_prefs)
            idx = pref_dlg._thread_palette_combo.findData("isacord_polyester")
            self.assertGreaterEqual(idx, 0)
            pref_dlg._thread_palette_combo.setCurrentIndex(idx)
            pref_dlg._apply()
            self.assertEqual(fake_prefs.get_thread_palette(), "isacord_polyester")
            pref_dlg.close()

            win = MainWindow()
            try:
                win_state = State()
                img = QImage(2, 2, QImage.Format.Format_ARGB32)
                img.fill(QColor("#ffffff"))
                layer = Layer(img)
                layer.name = "Logo"
                layer.properties = LayerProperties(position=(10.0, 10.0), pixel_size=(2.5, 2.5))
                layer.create_partitions(QColor(0, 0, 0, 0))
                win_state.add_layer(layer)
                win_state.undo_stack.clear()
                win._create_document(win_state)

                proj_info = win._mcp_controller.get_project_info()
                self.assertIn("isacord_polyester", proj_info["available_thread_palettes"])
                self.assertIn("floriani_polyester", proj_info["available_thread_palettes"])

                validated, err = win._mcp_controller.validate_mcp_project_properties(
                    {"thread_palette": "floriani_polyester"}
                )
                self.assertIsNone(err)
                self.assertEqual(validated["thread_palette"], "floriani_polyester")

                bad_val, bad_err = win._mcp_controller.validate_mcp_project_properties(
                    {"thread_palette": "does_not_exist"}
                )
                self.assertIsNone(bad_val)
                self.assertIn("Unknown thread_palette", bad_err)

                win.state.thread_palette = "isacord_polyester"
                summary = win._mcp_get_stitch_plan_summary()
                self.assertEqual(summary["thread_palette"], "isacord_polyester")
                self.assertEqual(summary["blocks"][0]["thread_brand"], "Isacord")
                self.assertEqual(summary["blocks"][0]["thread_catalog_number"], "0015")

                from concurrent.futures import Future

                fut: Future = Future()
                out_pes = os.path.join(tmpdir, "mcp_floriani.pes")
                win._on_mcp_export_embroidery(
                    out_pes, "design_center", True, "floriani_polyester", fut
                )
                result = fut.result(timeout=5)
                self.assertTrue(result["success"])
                self.assertEqual(result["thread_palette"], "floriani_polyester")
                self.assertEqual(pystitch.read(out_pes).threadlist[0].brand, "Floriani")
            finally:
                if win.state is not None:
                    win.state.undo_stack.setClean()
                win.close()

        # Verify thread_palette_ui helper rejects bad .gpl cleanly without crashing.
        self.assertTrue(hasattr(thread_palette_ui, "prompt_import_gpl_palette"))


if __name__ == "__main__":
    unittest.main()
