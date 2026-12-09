import gc
import os
import sys
import time
import unittest
import weakref
from unittest.mock import create_autospec

# Ensure src is in path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../src"))

import shiboken6
from PySide6.QtCore import QThreadPool
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from embroidery.planner import StitchPlanner
from image_parser import ImageParser
from layer import EmbroideryParameters, ImageLayer
from partition_dialog import PartitionDialog
from preference_dialog import PreferenceDialog
from qt_gc_guard import (
    MainThreadGcScheduler,
    acquire_main_thread_gc_guard,
    dispose_dialog,
    is_main_thread_gc_guard_active,
    release_main_thread_gc_guard,
)
from res import rc_resources  # noqa: F401
from state import State
from stitch_cache import StitchPlanCache
from tests.test_helpers import isolated_preferences


def _make_sprite_image(width: int = 81, height: int = 90) -> QImage:
    """Loads examples/mafalda_92x92.png or builds a deterministic multi-color fallback."""
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    mafalda_path = os.path.join(repo_root, "examples", "mafalda_92x92.png")
    if os.path.exists(mafalda_path):
        img = QImage(mafalda_path)
        if not img.isNull():
            return img

    img = QImage(width, height, QImage.Format.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    colors = (QColor("#112233"), QColor("#cc3311"), QColor("#eeaa22"))
    for y in range(5, height - 5):
        for x in range(5, width - 5):
            img.setPixelColor(x, y, colors[(x // 10 + y // 10) % len(colors)])
    return img


class TestQtGcGuard(unittest.TestCase):
    """Tests main-thread GC guards, worker signal lifetimes, and dialog disposal."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._prefs_cm = isolated_preferences()
        self._prefs_cm.__enter__()
        self.addCleanup(self._prefs_cm.__exit__, None, None, None)
        self._initial_gc_enabled = gc.isenabled()

    def tearDown(self) -> None:
        while is_main_thread_gc_guard_active():
            release_main_thread_gc_guard()
        if self._initial_gc_enabled and not gc.isenabled():
            gc.enable()
        elif not self._initial_gc_enabled and gc.isenabled():
            gc.disable()

    def test_partition_dialog_has_no_reference_cycle(self) -> None:
        """PartitionDialog frees immediately when deleted without cyclic GC."""
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        img.setPixelColor(1, 1, QColor("#ff0000"))
        parts = ImageParser(img).partitions
        part = next(iter(parts.values()))

        gc.collect()
        gc.disable()
        try:
            dialog = PartitionDialog(img, part)
            dialog_ref = weakref.ref(dialog)
            del dialog
            self.assertIsNone(dialog_ref())
        finally:
            if self._initial_gc_enabled:
                gc.enable()
            gc.collect()

    def test_dispose_dialog_destroys_real_dialog_and_ignores_mocks(self) -> None:
        """dispose_dialog deletes real QDialogs safely and ignores mocks/non-dialogs."""
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        img.setPixelColor(2, 2, QColor("#00ff00"))
        part = next(iter(ImageParser(img).partitions.values()))

        part_dialog = PartitionDialog(img, part)
        pref_dialog = PreferenceDialog()
        self.assertTrue(shiboken6.isValid(part_dialog))
        self.assertTrue(shiboken6.isValid(pref_dialog))

        dispose_dialog(part_dialog)
        dispose_dialog(pref_dialog)
        # Re-disposing an already deleted wrapper must not raise.
        dispose_dialog(part_dialog)

        self.assertFalse(shiboken6.isValid(part_dialog))
        self.assertFalse(shiboken6.isValid(pref_dialog))

        mock_dialog = create_autospec(PartitionDialog, instance=True)
        dispose_dialog(mock_dialog)
        dispose_dialog(object())

    def test_gc_guard_refcounting_and_restore(self) -> None:
        """Nested acquire/release restores prior gc.isenabled() on last release."""
        # Case 1: initially enabled.
        gc.enable()
        self.assertTrue(gc.isenabled())
        acquire_main_thread_gc_guard()
        self.assertTrue(is_main_thread_gc_guard_active())
        self.assertFalse(gc.isenabled())
        acquire_main_thread_gc_guard()
        release_main_thread_gc_guard()
        self.assertTrue(is_main_thread_gc_guard_active())
        self.assertFalse(gc.isenabled())
        release_main_thread_gc_guard()
        self.assertFalse(is_main_thread_gc_guard_active())
        self.assertTrue(gc.isenabled())
        # Extra release is a safe no-op.
        release_main_thread_gc_guard()
        self.assertFalse(is_main_thread_gc_guard_active())

        # Case 2: initially disabled stays disabled when last guard releases.
        gc.disable()
        acquire_main_thread_gc_guard()
        self.assertFalse(gc.isenabled())
        release_main_thread_gc_guard()
        self.assertFalse(is_main_thread_gc_guard_active())
        self.assertFalse(gc.isenabled())

    def test_main_thread_gc_scheduler_lifecycle(self) -> None:
        """MainThreadGcScheduler pauses automatic GC and restores it idempotently."""
        gc.enable()
        scheduler = MainThreadGcScheduler(interval_ms=60000)
        try:
            self.assertTrue(is_main_thread_gc_guard_active())
            self.assertFalse(gc.isenabled())
            # Double start is idempotent (only 1 guard acquired).
            scheduler.start()
            scheduler.stop()
            self.assertFalse(is_main_thread_gc_guard_active())
            self.assertTrue(gc.isenabled())
            # Double stop is idempotent.
            scheduler.stop()
            self.assertFalse(is_main_thread_gc_guard_active())
            self.assertTrue(gc.isenabled())
        finally:
            scheduler.stop()

    def test_async_cross_stitch_digitization_pauses_gc_and_keeps_worker_alive(self) -> None:
        """Async cross-stitch digitization keeps GC paused and worker signals alive."""
        img = _make_sprite_image()
        parts = ImageParser(img).partitions
        first_part = next(iter(parts.values()))

        # Exercise opening and explicitly disposing a PartitionDialog prior to async work.
        dialog = PartitionDialog(img, first_part)
        dispose_dialog(dialog)
        self.assertFalse(shiboken6.isValid(dialog))

        state = State()
        layer = ImageLayer(img)
        layer.partitions = parts
        layer.embroidery_params = EmbroideryParameters(fill_method="cross_stitch")
        state.add_layer(layer)

        observed_in_worker: list[tuple[bool, bool]] = []
        real_planner = StitchPlanner()

        class _ObservingPlanner(StitchPlanner):
            def digitize_local_layer(self, layer_obj, cancel_event=None):
                observed_in_worker.append((gc.isenabled(), is_main_thread_gc_guard_active()))
                return real_planner.digitize_local_layer(layer_obj, cancel_event=cancel_event)

        cache = StitchPlanCache(
            state=state,
            planner=_ObservingPlanner(),
            async_pixel_threshold=100,
        )
        try:
            gc.enable()
            cache.request_plan(state, allow_async=True)
            self.assertTrue(cache.is_digitizing)
            self.assertTrue(is_main_thread_gc_guard_active())
            self.assertFalse(gc.isenabled())
            self.assertEqual(len(cache._active_workers), 1)

            QThreadPool.globalInstance().waitForDone(10000)
            deadline = time.monotonic() + 5.0
            while (cache.is_digitizing or cache._active_workers) and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.app.processEvents()

            self.assertEqual(observed_in_worker, [(False, True)])
            self.assertFalse(cache.is_digitizing)
            self.assertEqual(len(cache._active_workers), 0)
            self.assertFalse(is_main_thread_gc_guard_active())
            self.assertTrue(gc.isenabled())
            self.assertIsNotNone(cache.plan)
            self.assertGreater(cache.plan.compute_stats().total_stitches, 0)
        finally:
            cache.cleanup()
