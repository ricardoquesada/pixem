# Pixem
# Copyright 2025 - Ricardo Quesada

"""Document tab widget owning project state, canvas, stitch cache, and player."""

import logging

from PySide6.QtCore import Signal
from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import QScrollArea, QVBoxLayout, QWidget

from canvas import Canvas, ViewMode
from embroidery.model import StitchPlan
from state import State
from stitch_cache import StitchPlanCache
from stitch_player_widget import StitchPlayerWidget

logger = logging.getLogger(__name__)


class Document(QWidget):
    """Single open document tab in the application.

    Owns the document's ``State``, per-tab ``StitchPlanCache``, ``Canvas`` view,
    ``QScrollArea`` wrapper, and ``StitchPlayerWidget`` simulation controls.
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
    def filename(self) -> str | None:
        """Backing project file path, or None if the document is untitled."""
        return self._filename

    @filename.setter
    def filename(self, value: str | None) -> None:
        self._filename = value

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._scroll_area = QScrollArea()
        self._scroll_area.setWidgetResizable(True)

        self._canvas = Canvas(self._state, stitch_cache=self._stitch_cache)
        self._scroll_area.setWidget(self._canvas)
        self._canvas.bind_scroll_area(self._scroll_area)
        layout.addWidget(self._scroll_area, stretch=1)

        self._stitch_player = StitchPlayerWidget(self)
        self._stitch_player.setVisible(False)
        layout.addWidget(self._stitch_player)

    def _connect_signals(self) -> None:
        self._stitch_cache.plan_updated.connect(self._on_stitch_plan_updated)
        self._stitch_player.stitch_limit_changed.connect(self._on_player_stitch_limit_changed)
        self._canvas.view_mode_changed.connect(self._on_canvas_view_mode_changed)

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
            if self._stitch_player._plan is not plan:
                self._stitch_player.set_plan(plan)
            self._canvas.stitch_limit = self._stitch_player.current_stitch
        else:
            self._stitch_player.pause()
            self._canvas.stitch_limit = None

        self.stitch_player_visibility_changed.emit(target)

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
        self._stitch_player.cleanup()
        self._stitch_cache.cleanup()
