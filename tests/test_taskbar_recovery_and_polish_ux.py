# Pixem
# Copyright 2026 - Ricardo Quesada

"""Offscreen Qt tests for contextual task bar, patch border dialog, recovery, and menus."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from document import Document
from layer import ImageLayer, LayerProperties
from main_window import MainWindow
from patch_border_dialog import PatchBorderDialog
from res import rc_resources  # noqa: F401
from session_recovery import SessionRecoveryManager
from state import State
from tests.test_helpers import FakePreferences, isolated_preferences


def _close_window_cleanly(window: MainWindow) -> None:
    """Marks all open tabs clean so ``window.close()`` never blocks on modal dialogs."""
    for idx in range(window._tab_widget.count()):
        widget = window._tab_widget.widget(idx)
        if isinstance(widget, Document):
            widget.state.undo_stack.setClean()
            widget.cleanup()
    window.close()


def _make_sample_layer(name: str = "Hero") -> ImageLayer:
    img = QImage(4, 4, QImage.Format.Format_ARGB32)
    img.fill(QColor("#e63946"))
    layer = ImageLayer(img)
    layer.properties = LayerProperties(name=name, position=(15.0, 15.0), pixel_size=(3.0, 3.0))
    layer.create_partitions(QColor(0, 0, 0, 0))
    return layer


class TestTaskbarRecoveryAndPolishUx(unittest.TestCase):
    """Integration tests for contextual task bar, patch border UI, recovery, and menus."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.prefs = FakePreferences(hoop_size=(5.0, 7.0))
        self._prefs_cm = isolated_preferences(self.prefs)
        self._prefs_cm.__enter__()
        self.addCleanup(self._prefs_cm.__exit__, None, None, None)

    def test_floating_contextual_taskbar_actions_and_visibility_toggle(self) -> None:
        win = MainWindow()
        self.addCleanup(_close_window_cleanly, win)
        win.resize(1100, 780)
        win.show()

        state = State()
        state.hoop_size = (5.0, 7.0)
        layer = _make_sample_layer()
        state.add_layer(layer)
        state.undo_stack.clear()
        doc = win._create_document(state)
        QApplication.processEvents()

        bar = doc.contextual_taskbar
        self.assertTrue(bar.isVisible())

        # Change fill method straight from the floating pill -> undoable!
        cross_idx = bar.fill_combo.findData("cross_stitch")
        bar.fill_combo.setCurrentIndex(cross_idx)
        self.assertEqual(layer.embroidery_params.fill_method, "cross_stitch")
        self.assertEqual(state.undo_stack.count(), 1)

        # Lock button locks layer and disables edit buttons on the pill.
        bar.lock_btn.click()
        self.assertTrue(layer.locked)
        self.assertFalse(bar.edit_pixels_btn.isEnabled())
        self.assertFalse(bar.fill_combo.isEnabled())

        # Dismiss hides pill and unchecks View menu toggle; re-toggling brings it back.
        bar.close_btn.click()
        self.assertFalse(bar.isVisible())
        self.assertFalse(win._show_contextual_taskbar_action.isChecked())

        win._show_contextual_taskbar_action.trigger()
        self.assertTrue(bar.isVisible())

    def test_patch_border_dialog_options_and_preview(self) -> None:
        layer = _make_sample_layer("Star")
        dlg = PatchBorderDialog(layer)
        self.addCleanup(dlg.close)

        dlg._margin_spin.setValue(2)
        dlg._thickness_spin.setValue(3)
        dlg._backing_checkbox.setChecked(True)
        dlg._stop_checkbox.setChecked(True)

        opts = dlg.border_options()
        self.assertEqual(opts.margin_px, 2)
        self.assertEqual(opts.thickness_px, 3)
        self.assertIsNotNone(opts.backing_color)
        self.assertTrue(opts.add_placement_stop)
        self.assertIn("14 × 14 px", dlg._summary_label.text())

    def test_session_recovery_snapshot_restore_clean_exit_and_crash_loop_quarantine(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mgr = SessionRecoveryManager(tmpdir)
            self.assertEqual(mgr.inspect_startup().entries, ())

            state = State()
            state.hoop_size = (5.0, 7.0)
            state.add_layer(_make_sample_layer("UnsavedHero"))
            saved_count = mgr.save_snapshot([(state, None, True)], active_index=0)
            self.assertEqual(saved_count, 1)

            # Simulating crash (session.lock still present): startup detects recoverable tab.
            snap = mgr.inspect_startup()
            self.assertEqual(len(snap.entries), 1)
            self.assertEqual(snap.quarantined_count, 0)

            win = MainWindow()
            self.addCleanup(_close_window_cleanly, win)
            win._recovery_manager = mgr
            restored_count = win._restore_recovery_snapshot(snap)
            self.assertEqual(restored_count, 1)
            self.assertEqual(win._tab_widget.count(), 1)
            assert win.state is not None
            self.assertEqual(len(win.state.layers), 1)
            self.assertEqual(win.state.layers[0].name, "UnsavedHero")

            # Crash-loop guard: if restoring.lock is left behind, files move to quarantine/.
            (Path(tmpdir) / "restoring.lock").write_text("ts=1\n", encoding="utf-8")
            quarantined_snap = mgr.inspect_startup()
            self.assertEqual(quarantined_snap.entries, ())
            self.assertEqual(quarantined_snap.quarantined_count, 1)
            self.assertTrue((Path(tmpdir) / "quarantine").exists())

            # Clean exit clears recovery markers.
            mgr.mark_session_active()
            mgr.clear_session()
            self.assertFalse((Path(tmpdir) / "session.lock").exists())

    def test_recovery_snapshot_preserves_project_filename_and_dirty_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            project_path = os.path.join(tmpdir, "pokemon-shiny-kyogre.pixemproj")
            recovery_dir = os.path.join(tmpdir, "recovery")

            state = State()
            state.hoop_size = (5.0, 7.0)
            state.add_layer(_make_sample_layer("Kyogre"))
            self.assertTrue(state.save_to_filename(project_path))
            self.assertTrue(state.undo_stack.isClean())

            win = MainWindow()
            self.addCleanup(_close_window_cleanly, win)
            win._recovery_manager = SessionRecoveryManager(recovery_dir)
            win._create_document(state, project_path)
            QApplication.processEvents()

            # Mutate hoop size via undoable setter, then trigger recovery snapshot.
            state.hoop_size = (6.0, 10.0)
            self.assertFalse(state.undo_stack.isClean())
            win._save_recovery_snapshot()
            QApplication.processEvents()

            # Recovery snapshot must NOT overwrite project_filename, clean state, or titles.
            self.assertEqual(state.project_filename, project_path)
            self.assertFalse(state.undo_stack.isClean())
            self.assertEqual(win._tab_widget.tabText(0), "pokemon-shiny-kyogre.pixemproj*")
            self.assertEqual(win.windowTitle(), "pokemon-shiny-kyogre.pixemproj* - Pixem")

            # Recovery metadata still records the real original_filename and new hoop size.
            snap = win._recovery_manager.inspect_startup()
            self.assertEqual(len(snap.entries), 1)
            self.assertEqual(snap.entries[0].original_filename, project_path)
            self.assertEqual(snap.entries[0].display_name, "pokemon-shiny-kyogre.pixemproj")
            restored = win._recovery_manager.load_recovered_states(snap)
            self.assertEqual(len(restored), 1)
            restored_state, orig_name = restored[0]
            self.assertEqual(orig_name, project_path)
            self.assertEqual(restored_state.project_filename, project_path)
            self.assertEqual(restored_state.hoop_size, (6.0, 10.0))

    def test_all_menus_and_submenus_have_no_duplicates_or_redundant_separators(self) -> None:
        win = MainWindow()
        self.addCleanup(_close_window_cleanly, win)

        def _audit_menu(menu, path: str) -> None:
            seen_labels: set[str] = set()
            prev_was_sep = True
            actions = menu.actions()
            for idx, action in enumerate(actions):
                if action.isSeparator():
                    self.assertFalse(
                        prev_was_sep,
                        f"Leading or consecutive separator in menu {path!r} at index {idx}",
                    )
                    self.assertLess(
                        idx,
                        len(actions) - 1,
                        f"Trailing separator in menu {path!r}",
                    )
                    prev_was_sep = True
                    continue

                prev_was_sep = False
                label = action.text().replace("&", "").strip()
                self.assertTrue(label, f"Empty menu item label in {path!r} at index {idx}")
                self.assertNotIn(
                    label,
                    seen_labels,
                    f"Duplicate menu entry {label!r} in {path!r}",
                )
                seen_labels.add(label)

                submenu = action.menu()
                # Skip Recent Files contents since empty state only has Clear Menu.
                if submenu is not None and submenu is not win._recent_menu:
                    _audit_menu(submenu, f"{path} -> {label}")

        for top_action in win.menuBar().actions():
            top_menu = top_action.menu()
            if top_menu is not None:
                _audit_menu(top_menu, top_action.text().replace("&", "").strip())


if __name__ == "__main__":
    unittest.main()
