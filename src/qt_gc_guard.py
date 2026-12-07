# Pixem
# Copyright 2025 - Ricardo Quesada

"""Main-thread garbage-collection guard and Qt dialog disposal utilities.

CPython's cyclic garbage collector runs inside arbitrary threads when allocation
thresholds trigger. Destroying PySide6 ``QDialog`` / ``QWidget`` wrappers from a
background worker thread tears down AppKit/``QBackingStore`` surfaces off the
GUI thread and can cause ``SIGBUS`` crashes on macOS.

This module provides:
- A refcounted guard (``acquire_main_thread_gc_guard`` /
  ``release_main_thread_gc_guard``) that pauses automatic cyclic GC while
  background threads run or while a ``MainWindow`` event loop is active.
- ``MainThreadGcScheduler`` to run ``gc.collect()`` periodically on the Qt GUI
  thread and cleanly restore GC state upon shutdown.
- ``dispose_dialog`` to synchronously delete real C++ ``QDialog`` instances on
  the GUI thread when modal dialogs finish.
"""

from __future__ import annotations

import contextlib
import gc
import threading

import shiboken6
from PySide6.QtCore import QCoreApplication, QObject, QTimer, Slot
from PySide6.QtWidgets import QDialog

_gc_lock = threading.Lock()
_gc_guard_count: int = 0
_gc_was_enabled: bool = True


def acquire_main_thread_gc_guard() -> None:
    """Pause automatic cyclic GC using a thread-safe reference count.

    Records the prior ``gc.isenabled()`` state on the first active acquisition
    and disables cyclic GC until all matching ``release_main_thread_gc_guard``
    calls complete.
    """
    global _gc_guard_count, _gc_was_enabled
    with _gc_lock:
        if _gc_guard_count == 0:
            _gc_was_enabled = gc.isenabled()
            gc.disable()
        _gc_guard_count += 1


def release_main_thread_gc_guard() -> None:
    """Release one main-thread GC guard reference and restore GC if it reaches 0.

    Extra releases when the guard count is already zero are treated as no-ops.
    """
    global _gc_guard_count
    with _gc_lock:
        if _gc_guard_count <= 0:
            return
        _gc_guard_count -= 1
        if _gc_guard_count == 0 and _gc_was_enabled:
            gc.enable()


def is_main_thread_gc_guard_active() -> bool:
    """Return True while at least one main-thread GC guard is held."""
    with _gc_lock:
        return _gc_guard_count > 0


class MainThreadGcScheduler(QObject):
    """Schedules periodic cyclic garbage collection safely on the Qt GUI thread.

    Holds one reference-counted GC guard for its active lifetime so automatic
    cyclic GC cannot trigger inside pooled worker threads, while sweeping
    unreachable cycles safely on the main GUI thread every ``interval_ms``.
    """

    def __init__(self, parent: QObject | None = None, interval_ms: int = 5000) -> None:
        """Initialize the scheduler and acquire the main-thread GC guard.

        Args:
            parent: Optional Qt parent ``QObject`` (typically ``MainWindow``).
            interval_ms: Interval in milliseconds between main-thread sweeps.
        """
        super().__init__(parent)
        self._acquired = False
        self._timer = QTimer(self)
        self._timer.setInterval(max(100, int(interval_ms)))
        self._timer.timeout.connect(self._collect_on_main_thread)

        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.stop)

        self.start()

    def start(self) -> None:
        """Acquire the GC guard and start periodic main-thread collection."""
        if self._acquired:
            return
        acquire_main_thread_gc_guard()
        self._acquired = True
        if shiboken6.isValid(self._timer):
            self._timer.start()

    @Slot()
    def stop(self) -> None:
        """Stop collection, release the GC guard, and run one final main-thread sweep."""
        if not self._acquired:
            return
        self._acquired = False
        if shiboken6.isValid(self._timer):
            self._timer.stop()

        app = QCoreApplication.instance()
        if app is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                app.aboutToQuit.disconnect(self.stop)

        release_main_thread_gc_guard()
        gc.collect()

    @Slot()
    def _collect_on_main_thread(self) -> None:
        """Execute cyclic GC synchronously on the Qt GUI thread."""
        gc.collect()


def dispose_dialog(dialog: object) -> None:
    """Immediately delete a real C++ ``QDialog`` on the GUI thread.

    Safely ignores non-dialog objects and ``unittest.mock`` autospecs where
    ``isinstance(dialog, QDialog)`` is True but ``shiboken6`` rejects the mock.

    Args:
        dialog: Modal dialog instance (or test mock) to dispose after ``exec()``.
    """
    if not isinstance(dialog, QDialog):
        return
    with contextlib.suppress(RuntimeError, TypeError):
        if shiboken6.isValid(dialog):
            shiboken6.delete(dialog)
