# Pixem
# Copyright 2025 - Ricardo Quesada

"""Document tab widget owning project state, canvas, stitch cache, and player."""

import contextlib
import logging
import weakref

from PySide6.QtCore import QEvent, QObject, Qt, Signal, Slot
from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import QGridLayout, QVBoxLayout, QWidget

from canvas import Canvas, ViewMode
from canvas_stitch_renderer import needle_position_at_limit
from contextual_taskbar import ContextualTaskBar
from embroidery.model import StitchPlan
from preferences import get_global_preferences
from rulers import VALID_RULER_UNITS, CanvasRuler, RulerCornerButton
from state import State
from stitch_cache import StitchPlanCache
from stitch_player_widget import StitchPlayerWidget

logger = logging.getLogger(__name__)


class Document(QWidget):
    """Single open document tab in the application.

    Owns the document's ``State``, per-tab ``StitchPlanCache``, ``Canvas`` view,
    rulers, and ``StitchPlayerWidget`` simulation controls.
    """

    stitch_player_visibility_changed = Signal(bool)

    def __init__(self, state: State | None = None, filename: str | None = None):
        """Initializes the instance.

        Args:
            state: Optional existing ``State`` to display, or None to create a
                blank document state.
            filename: Optional backing project file path, or None if untitled.
        """
        super().__init__()

        self._state = state if state else State()
        self._filename = filename
        self._stitch_player_visible = False
        self._cleaned_up = False
        self._prefs_ref: weakref.ref[object] | None = None

        self._stitch_cache = StitchPlanCache(self._state, parent=self)
        self._setup_ui()
        self._connect_signals()

    @property
    def state(self) -> State:
        """Project ``State`` owned by this document."""
        return self._state

    @property
    def canvas(self) -> Canvas:
        """Workspace ``Canvas`` widget rendering this document."""
        return self._canvas

    @property
    def stitch_cache(self) -> StitchPlanCache:
        """Two-tier stitch plan and tile cache for this document."""
        return self._stitch_cache

    @property
    def stitch_player(self) -> StitchPlayerWidget:
        """Embedded ``StitchPlayerWidget`` playback controller."""
        return self._stitch_player

    @property
    def contextual_taskbar(self) -> ContextualTaskBar:
        """Floating ``ContextualTaskBar`` overlay anchored inside the canvas viewport."""
        return self._contextual_taskbar

    @property
    def stitch_player_visible(self) -> bool:
        """Whether the stitch playback bar is currently visible."""
        return self._stitch_player_visible

    @property
    def view_mode(self) -> ViewMode:
        """Active canvas visualization mode."""
        return self._canvas.view_mode

    @view_mode.setter
    def view_mode(self, mode: ViewMode) -> None:
        self._canvas.view_mode = mode

    @property
    def show_jump_stitches(self) -> bool:
        """Whether jump stitches are shown in stitch view."""
        return self._canvas.show_jump_stitches

    @show_jump_stitches.setter
    def show_jump_stitches(self, value: bool) -> None:
        self._canvas.show_jump_stitches = bool(value)

    @property
    def show_pixel_underlay_in_stitch_view(self) -> bool:
        """Whether the translucent pixel underlay is drawn in stitch view."""
        return self._canvas.show_pixel_underlay_in_stitch_view

    @show_pixel_underlay_in_stitch_view.setter
    def show_pixel_underlay_in_stitch_view(self, value: bool) -> None:
        self._canvas.show_pixel_underlay_in_stitch_view = bool(value)

    @property
    def show_density_map(self) -> bool:
        """Whether the thread density heatmap overlay is active."""
        return self._canvas.show_density_map

    @show_density_map.setter
    def show_density_map(self, value: bool) -> None:
        self._canvas.show_density_map = bool(value)

    @property
    def filename(self) -> str | None:
        """Backing project file path, or None if the document is untitled."""
        return self._filename

    @filename.setter
    def filename(self, value: str | None) -> None:
        self._filename = value

    @property
    def rulers_visible(self) -> bool:
        """Whether the physical canvas rulers are currently visible."""
        return self._rulers_visible

    @property
    def ruler_unit(self) -> str:
        """Active ruler unit (``"mm"`` or ``"in"``)."""
        return self._ruler_unit

    @Slot(bool)
    def set_rulers_visible(self, visible: bool) -> None:
        """Shows or hides the horizontal, vertical, and corner ruler widgets."""
        flag = bool(visible)
        self._rulers_visible = flag
        self._ruler_corner.setVisible(flag)
        self._h_ruler.setVisible(flag)
        self._v_ruler.setVisible(flag)

    @Slot(str)
    def set_ruler_unit(self, unit: str) -> None:
        """Updates the active ruler unit (``"mm"`` or ``"in"``) on all ruler widgets."""
        normalized = unit if unit in VALID_RULER_UNITS else "mm"
        self._ruler_unit = normalized
        self._ruler_corner.set_unit(normalized)
        self._h_ruler.set_unit(normalized)
        self._v_ruler.set_unit(normalized)

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        prefs = get_global_preferences()
        initial_unit = getattr(prefs, "get_ruler_unit", lambda: "mm")()
        initial_visible = bool(getattr(prefs, "get_rulers_visible", lambda: True)())
        self._ruler_unit = initial_unit if initial_unit in VALID_RULER_UNITS else "mm"
        self._rulers_visible = initial_visible

        viewport_container = QWidget(self)
        grid = QGridLayout(viewport_container)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(0)

        self._ruler_corner = RulerCornerButton(self._ruler_unit, viewport_container)
        self._h_ruler = CanvasRuler(Qt.Orientation.Horizontal, viewport_container)
        self._v_ruler = CanvasRuler(Qt.Orientation.Vertical, viewport_container)

        self._canvas = Canvas(self._state, stitch_cache=self._stitch_cache)
        self._contextual_taskbar = ContextualTaskBar(self._canvas)
        self._canvas.installEventFilter(self)

        grid.addWidget(self._ruler_corner, 0, 0)
        grid.addWidget(self._h_ruler, 0, 1)
        grid.addWidget(self._v_ruler, 1, 0)
        grid.addWidget(self._canvas, 1, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch(1, 1)
        layout.addWidget(viewport_container, stretch=1)

        self._on_canvas_viewport_changed(*self._canvas.viewport_offsets_px())
        self.set_ruler_unit(self._ruler_unit)
        self.set_rulers_visible(self._rulers_visible)

        self._stitch_player = StitchPlayerWidget(self)
        self._stitch_player.setVisible(False)
        layout.addWidget(self._stitch_player)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Keeps the floating contextual task bar anchored cleanly when the canvas resizes."""
        if watched is self._canvas and event.type() == QEvent.Type.Resize:
            self._contextual_taskbar.reposition_in_parent()
        return super().eventFilter(watched, event)

    def _connect_signals(self) -> None:
        self._stitch_cache.plan_updated.connect(self._on_stitch_plan_updated)
        self._stitch_player.stitch_limit_changed.connect(self._on_player_stitch_limit_changed)
        self._stitch_player.follow_needle_changed.connect(self._on_follow_needle_changed)
        self._canvas.view_mode_changed.connect(self._on_canvas_view_mode_changed)
        self._canvas.cursor_position_changed.connect(self._on_canvas_cursor_position_changed)
        self._canvas.viewport_changed.connect(self._on_canvas_viewport_changed)
        self._ruler_corner.clicked.connect(self._on_ruler_corner_clicked)

        prefs = get_global_preferences()
        self._prefs_ref = weakref.ref(prefs)
        if hasattr(prefs, "rulers_visible_changed"):
            prefs.rulers_visible_changed.connect(self.set_rulers_visible)
        if hasattr(prefs, "ruler_unit_changed"):
            prefs.ruler_unit_changed.connect(self.set_ruler_unit)

    @Slot(float, float, float)
    def _on_canvas_viewport_changed(
        self, offset_x: float, offset_y: float, scale_px_per_mm: float
    ) -> None:
        self._h_ruler.set_scale(scale_px_per_mm)
        self._v_ruler.set_scale(scale_px_per_mm)
        self._h_ruler.set_scroll_offset(offset_x)
        self._v_ruler.set_scroll_offset(offset_y)

    @Slot(object, object, object, object)
    def _on_canvas_cursor_position_changed(
        self,
        x_mm: float | None,
        y_mm: float | None,
        _col: int | None,
        _row: int | None,
    ) -> None:
        self._h_ruler.set_cursor_mm(x_mm)
        self._v_ruler.set_cursor_mm(y_mm)

    @Slot()
    def _on_ruler_corner_clicked(self) -> None:
        next_unit = "in" if self._ruler_unit == "mm" else "mm"
        self.set_ruler_unit(next_unit)
        prefs = get_global_preferences()
        if hasattr(prefs, "set_ruler_unit"):
            prefs.set_ruler_unit(next_unit)

    def _on_stitch_plan_updated(self, plan: StitchPlan | None) -> None:
        """Pushes updated stitch plan to the player and keeps ``stitch_limit`` synced."""
        self._stitch_player.set_plan(plan)
        if self._stitch_player_visible:
            self._canvas.stitch_limit = self._stitch_player.current_stitch

    def _on_player_stitch_limit_changed(self, limit: object) -> None:
        """Forwards playback cursor limits to ``Canvas`` only while player is visible."""
        if not self._stitch_player_visible:
            self._canvas.stitch_limit = None
            return
        self._canvas.stitch_limit = None if limit is None else int(limit)

    @Slot(bool)
    def _on_follow_needle_changed(self, enabled: bool) -> None:
        self._canvas.follow_needle = bool(enabled)

    def _on_canvas_view_mode_changed(self, view_mode: object) -> None:
        """Pauses stitch playback automatically when returning to Pixel View."""
        if view_mode == ViewMode.PIXEL:
            self._stitch_player.pause()

    def set_stitch_player_visible(self, visible: bool) -> None:
        """Shows or hides the ``StitchPlayerWidget`` and syncs ``stitch_limit``.

        Flushes any dirty stitch layers before showing the player so controls
        display accurate stitch totals immediately.

        Args:
            visible: True to show the playback bar, False to hide it and show
                all stitches.
        """
        target = bool(visible)
        if target == self._stitch_player_visible:
            return
        self._stitch_player_visible = target
        self._stitch_player.setVisible(target)

        if target:
            plan = self._stitch_cache.ensure_up_to_date(self._state)
            if self._stitch_player.plan is not plan:
                self._stitch_player.set_plan(plan)
            self._canvas.stitch_limit = self._stitch_player.current_stitch
        else:
            self._stitch_player.pause()
            self._canvas.stitch_limit = None

        self.stitch_player_visibility_changed.emit(target)

    def jump_to_stitch(self, stitch_number: int) -> bool:
        """Seeks the Stitch Simulator to 1-indexed ``stitch_number`` and centers the needle.

        Switches from Pixel View to Realistic Stitch View, opens and pauses the
        ``StitchPlayerWidget``, seeks to ``stitch_number``, and focuses the canvas
        viewport on the needle position.

        Args:
            stitch_number: 1-indexed target stitch number.

        Returns:
            True if the stitch plan contained at least one stitch and navigation
            succeeded, False otherwise.
        """
        plan = self._stitch_cache.ensure_up_to_date(self._state)
        total = plan.compute_stats().total_stitches
        if total <= 0:
            return False

        clamped = max(1, min(total, int(stitch_number)))
        if self._canvas.view_mode == ViewMode.PIXEL:
            self._canvas.view_mode = ViewMode.REALISTIC_STITCH

        self.set_stitch_player_visible(True)
        self._stitch_player.pause()
        self._stitch_player.seek(clamped)
        self._canvas.stitch_limit = clamped

        needle_pos = needle_position_at_limit(plan, self._state, clamped)
        if needle_pos is not None:
            self._canvas.focus_world_point(needle_pos[0], needle_pos[1], min_zoom=2.0)
        return True

    def undo_stack(self) -> QUndoStack:
        """Returns the ``QUndoStack`` associated with this document's state."""
        return self._state.undo_stack

    def set_active(self, active: bool) -> None:
        """Handles tab activation and deactivation.

        Args:
            active: True when the tab becomes active, False when deactivated.
        """
        if not active:
            self._stitch_player.pause()
            return
        if self._stitch_cache.plan is None:
            self._stitch_cache.request_plan(self._state)

    def cleanup(self) -> None:
        """Pauses playback and cancels background digitization on document close."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        prefs = self._prefs_ref() if self._prefs_ref is not None else None
        self._prefs_ref = None
        if prefs is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                if hasattr(prefs, "rulers_visible_changed"):
                    prefs.rulers_visible_changed.disconnect(self.set_rulers_visible)
                if hasattr(prefs, "ruler_unit_changed"):
                    prefs.ruler_unit_changed.disconnect(self.set_ruler_unit)
        self._stitch_player.cleanup()
        self._canvas.cleanup()
        self._stitch_cache.cleanup()
