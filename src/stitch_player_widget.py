"""Stitch simulation playback bar for Pixem stitch views.

Provides ``ColorTimelineSlider``, which paints proportional color-stop bands
along its groove, and ``StitchPlayerWidget``, which drives 30 Hz needle-by-needle
playback, color-stop stepping, and speed selection.
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import override

from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QWidget,
)

from embroidery.model import StitchPlan
from embroidery.threads import format_thread_catalog


@dataclass(frozen=True, slots=True)
class _ColorBlockSegment:
    """Flattened stitch span matching one entry of StitchPlan.coalesced_export_blocks().

    Attributes:
        start_stitch: Inclusive start stitch index.
        end_stitch: Exclusive end stitch index.
        stitch_count: Number of needle penetrations in this color stop.
        color_hex: Thread hex color string.
        thread_name: Thread color display label.
        thread_catalog: Formatted manufacturer catalog label, or empty if unset.
    """

    start_stitch: int
    end_stitch: int
    stitch_count: int
    color_hex: str
    thread_name: str
    thread_catalog: str = ""


class ColorTimelineSlider(QSlider):
    """Horizontal slider whose groove is painted with proportional color-block bands."""

    def __init__(self, parent: QWidget | None = None):
        """Initializes the instance.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._segments: list[tuple[int, int, QColor]] = []
        self._total_stitches: int = 0
        self.setMinimum(0)
        self.setMaximum(0)
        self.setSingleStep(1)
        self.setPageStep(10)
        self.setTracking(True)
        self.setMinimumWidth(140)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_segments(
        self,
        segments: Sequence[tuple[int, int, QColor]],
        total_stitches: int,
    ) -> None:
        """Stores color spans ``[(start, count, QColor), ...]`` and repaints groove."""
        self._segments = list(segments)
        self._total_stitches = max(0, int(total_stitches))
        self.update()

    def _paint_color_segments(self, painter: QPainter, track_rect: QRect) -> None:
        """Draws proportional color bands and stop dividers inside ``track_rect``."""
        inner_left = track_rect.left() + 1
        inner_width = max(1, track_rect.width() - 2)
        inner_top = track_rect.top() + 1
        inner_height = max(1, track_rect.height() - 2)
        track_right = inner_left + inner_width
        clamped_pos = max(0, min(self._total_stitches, self.value()))
        playhead_x = inner_left + round((clamped_pos / self._total_stitches) * inner_width)

        for start, count, base_color in self._segments:
            if count <= 0:
                continue
            end = start + count
            x0 = inner_left + round((start / self._total_stitches) * inner_width)
            x1 = inner_left + round((end / self._total_stitches) * inner_width)
            x0 = min(max(x0, inner_left), track_right - 1)
            x1 = min(max(x1, x0 + 1), track_right)

            if clamped_pos <= start:
                dim_color = QColor(base_color)
                dim_color.setAlpha(135)
                painter.fillRect(x0, inner_top, x1 - x0, inner_height, dim_color)
            elif clamped_pos >= end:
                painter.fillRect(x0, inner_top, x1 - x0, inner_height, QColor(base_color))
            else:
                # Split the active segment at the playhead between played and unplayed colors.
                split_x = min(x1, max(x0, playhead_x))
                if split_x > x0:
                    painter.fillRect(x0, inner_top, split_x - x0, inner_height, QColor(base_color))
                if split_x < x1:
                    dim_color = QColor(base_color)
                    dim_color.setAlpha(135)
                    painter.fillRect(split_x, inner_top, x1 - split_x, inner_height, dim_color)

        # Subtle divider hairlines at color stop boundaries.
        painter.setPen(QColor(25, 25, 25, 160))
        for start, _count, _color in self._segments[1:]:
            boundary_x = inner_left + round((start / self._total_stitches) * inner_width)
            boundary_x = min(max(boundary_x, inner_left), track_right - 1)
            painter.drawLine(boundary_x, inner_top, boundary_x, inner_top + inner_height - 1)

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove_rect = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            opt,
            QStyle.SubControl.SC_SliderGroove,
            self,
        )
        handle_rect = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            opt,
            QStyle.SubControl.SC_SliderHandle,
            self,
        )

        # Draw centered 8px color track inside the groove bounds.
        track_height = 8
        track_y = groove_rect.center().y() - track_height // 2
        track_rect = groove_rect.adjusted(0, track_y - groove_rect.top(), 0, 0)
        track_rect.setHeight(track_height)

        painter.setPen(QPen(QColor("#2c2c2c"), 1))
        painter.setBrush(QColor("#4a4a4a") if self.isEnabled() else QColor("#353535"))
        painter.drawRoundedRect(track_rect, 3, 3)

        if self._total_stitches > 0 and track_rect.width() > 2 and self._segments:
            self._paint_color_segments(painter, track_rect)

        # Paint thumb explicitly so visibility stays uniform across macOS, Fusion, and offscreen.
        if handle_rect.isValid():
            thumb_w = min(max(10, handle_rect.width()), 14)
            thumb_h = min(max(14, handle_rect.height()), 18)
            thumb_x = handle_rect.center().x() - thumb_w // 2
            thumb_y = track_rect.center().y() - thumb_h // 2
            thumb_color = QColor("#f2f2f2") if self.isEnabled() else QColor("#8a8a8a")
            painter.setPen(QPen(QColor("#1e1e1e"), 1))
            painter.setBrush(thumb_color)
            painter.drawRoundedRect(thumb_x, thumb_y, thumb_w, thumb_h, 4, 4)


class StitchPlayerWidget(QFrame):
    """Transport controls, speed selector, color-segmented scrubber, and stitch telemetry."""

    BASE_SPM: int = 400
    TICK_INTERVAL_MS = 33  # ~30 Hz playback updates
    SPEED_PRESETS: tuple[tuple[str, float], ...] = (
        ("0.25x", 0.25),
        ("1x", 1.0),
        ("4x", 4.0),
        ("16x", 16.0),
        ("32x", 32.0),
        ("64x", 64.0),
        ("128x", 128.0),
    )

    stitch_limit_changed = Signal(object)  # emits int stitch count
    follow_needle_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None):
        """Initializes the instance.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)

        self._plan: StitchPlan | None = None
        self._segments: list[_ColorBlockSegment] = []
        self._total_stitches: int = 0
        self._current_stitch: int = 0
        self._speed_multiplier: float = 1.0
        self._is_playing: bool = False
        self._stitch_accumulator: float = 0.0
        self._last_tick_time: float | None = None
        self._last_swatch_color: str | None = None

        self._timer = QTimer(self)
        self._timer.setInterval(self.TICK_INTERVAL_MS)
        self._timer.timeout.connect(self._on_playback_tick)

        self._setup_ui()
        self._sync_controls_enabled()
        self._update_readout()

    @property
    def plan(self) -> StitchPlan | None:
        """The currently loaded stitch plan, or None if unset."""
        return self._plan

    def _build_transport_buttons(self, layout: QHBoxLayout) -> None:
        """Creates transport buttons and connects them to playback slots."""
        self._start_btn = QPushButton("|<")
        self._start_btn.setToolTip(self.tr("Jump to Start"))
        self._start_btn.setFixedWidth(30)
        self._start_btn.clicked.connect(self.step_to_start)
        layout.addWidget(self._start_btn)

        self._prev_color_btn = QPushButton("<<")
        self._prev_color_btn.setToolTip(self.tr("Previous Color Stop ([)"))
        self._prev_color_btn.setFixedWidth(32)
        self._prev_color_btn.clicked.connect(self.prev_color)
        layout.addWidget(self._prev_color_btn)

        self._step_back_btn = QPushButton("<")
        self._step_back_btn.setToolTip(self.tr("Previous Stitch (,) / -10 (<)"))
        self._step_back_btn.setFixedWidth(28)
        self._step_back_btn.clicked.connect(lambda: self.step_backward(1))
        layout.addWidget(self._step_back_btn)

        # Play/Pause global shortcut is "K" on MainWindow so Space stays free for Canvas pan.
        self._play_pause_btn = QPushButton(self.tr("Play"))
        self._play_pause_btn.setToolTip(self.tr("Play / Pause Stitch Simulation (K)"))
        self._play_pause_btn.setMinimumWidth(64)
        self._play_pause_btn.clicked.connect(self.toggle_play_pause)
        layout.addWidget(self._play_pause_btn)

        self._step_fwd_btn = QPushButton(">")
        self._step_fwd_btn.setToolTip(self.tr("Next Stitch (.) / +10 (>)"))
        self._step_fwd_btn.setFixedWidth(28)
        self._step_fwd_btn.clicked.connect(lambda: self.step_forward(1))
        layout.addWidget(self._step_fwd_btn)

        self._next_color_btn = QPushButton(">>")
        self._next_color_btn.setToolTip(self.tr("Next Color Stop (])"))
        self._next_color_btn.setFixedWidth(32)
        self._next_color_btn.clicked.connect(self.next_color)
        layout.addWidget(self._next_color_btn)

        self._end_btn = QPushButton(">|")
        self._end_btn.setToolTip(self.tr("Jump to End"))
        self._end_btn.setFixedWidth(30)
        self._end_btn.clicked.connect(self.step_to_end)
        layout.addWidget(self._end_btn)

    def _build_telemetry_widgets(self, layout: QHBoxLayout) -> None:
        """Creates speed selector, active thread swatch, and stitch counter readout."""
        self._speed_combo = QComboBox()
        self._speed_combo.setToolTip(self.tr("Simulation Speed (J slower / L faster)"))
        for label, mult in self.SPEED_PRESETS:
            spm = round(self.BASE_SPM * mult)
            self._speed_combo.addItem(f"{label} ({spm:,} spm)", mult)
        default_idx = next(
            (idx for idx, (_lbl, mult) in enumerate(self.SPEED_PRESETS) if mult == 1.0),
            0,
        )
        self._speed_combo.setCurrentIndex(default_idx)
        self._speed_combo.currentIndexChanged.connect(self._on_speed_combo_changed)
        layout.addWidget(self._speed_combo)

        self._follow_needle_cb = QCheckBox(self.tr("Follow Needle"))
        self._follow_needle_cb.setToolTip(
            self.tr("Keep the moving needle inside the viewport while zoomed in")
        )
        self._follow_needle_cb.toggled.connect(self.follow_needle_changed)
        layout.addWidget(self._follow_needle_cb)

        self._swatch_label = QLabel()
        self._swatch_label.setFixedSize(16, 16)
        self._swatch_label.setStyleSheet("border: 1px solid #333; background-color: transparent;")
        self._last_swatch_color = "transparent"
        layout.addWidget(self._swatch_label)

        self._thread_label = QLabel(self.tr("No thread"))
        self._thread_label.setMinimumWidth(90)
        layout.addWidget(self._thread_label)

        self._readout_label = QLabel("Stitch 0 / 0 · Color 0 / 0")
        layout.addWidget(self._readout_label)

    def _setup_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)

        self._build_transport_buttons(layout)

        self._slider = ColorTimelineSlider(self)
        self._slider.valueChanged.connect(self._on_slider_value_changed)
        layout.addWidget(self._slider, stretch=1)

        self._build_telemetry_widgets(layout)

    @property
    def current_stitch(self) -> int:
        """Current needle-penetration index shown by the simulator."""
        return self._current_stitch

    @property
    def total_stitches(self) -> int:
        """Total needle penetrations across the active StitchPlan."""
        return self._total_stitches

    @property
    def is_playing(self) -> bool:
        """True while the 30 Hz playback timer is running."""
        return self._is_playing

    @property
    def speed_multiplier(self) -> float:
        """Current simulation multiplier relative to StitchPlan.default_spm."""
        return self._speed_multiplier

    @property
    def color_block_count(self) -> int:
        """Number of coalesced color stops in the current plan."""
        return len(self._segments)

    @property
    def current_color_index(self) -> int:
        """1-based active coalesced color stop index (0 when plan is empty)."""
        segment, idx = self._active_segment_and_index()
        if segment is None:
            return 0
        return idx + 1

    @property
    def follow_needle(self) -> bool:
        """Whether the viewport camera automatically tracks the active needle."""
        return self._follow_needle_cb.isChecked()

    def set_follow_needle(self, enabled: bool) -> None:
        """Enable or disable automatic needle camera tracking."""
        self._follow_needle_cb.setChecked(bool(enabled))

    def step_speed_down(self) -> None:
        """Step playback speed down to the previous preset in ``SPEED_PRESETS``."""
        idx = self._speed_combo.currentIndex()
        if idx > 0:
            self._speed_combo.setCurrentIndex(idx - 1)

    def step_speed_up(self) -> None:
        """Step playback speed up to the next preset in ``SPEED_PRESETS``."""
        idx = self._speed_combo.currentIndex()
        if 0 <= idx < self._speed_combo.count() - 1:
            self._speed_combo.setCurrentIndex(idx + 1)

    def set_speed_multiplier(self, multiplier: float) -> None:
        """Select the matching playback speed preset or apply custom positive multiplier."""
        value = float(multiplier)
        if value <= 0.0:
            raise ValueError("speed multiplier must be > 0")
        self._speed_multiplier = value
        for idx in range(self._speed_combo.count()):
            data = self._speed_combo.itemData(idx)
            if data is not None and abs(float(data) - value) < 1e-9:
                self._speed_combo.blockSignals(True)
                self._speed_combo.setCurrentIndex(idx)
                self._speed_combo.blockSignals(False)
                break

    def set_plan(self, plan: StitchPlan | None) -> None:
        """Bind a new ``StitchPlan`` and align color segments to export blocks.

        Clamps the current playback cursor into ``[0, total_stitches]``, rebuilds
        slider color bands, and blocks slider signals while updating range bounds
        so seeking does not re-enter recursively.

        Args:
            plan: Active ``StitchPlan``, or None to reset controls.
        """
        self._plan = plan
        segments: list[_ColorBlockSegment] = []
        cursor = 0

        if plan is not None:
            for block in plan.coalesced_export_blocks():
                count = block.needle_stitch_count
                if count <= 0:
                    continue
                thread_name = block.thread.name if block.thread.name else block.color_hex.upper()
                thread_catalog = format_thread_catalog(
                    block.thread,
                    require_catalog_number=True,
                )
                segments.append(
                    _ColorBlockSegment(
                        start_stitch=cursor,
                        end_stitch=cursor + count,
                        stitch_count=count,
                        color_hex=block.color_hex,
                        thread_name=thread_name,
                        thread_catalog=thread_catalog,
                    )
                )
                cursor += count

        self._segments = segments
        self._total_stitches = cursor

        if self._total_stitches == 0:
            self.pause()
            clamped = 0
        else:
            clamped = min(max(0, self._current_stitch), self._total_stitches)

        limit_changed = clamped != self._current_stitch
        self._current_stitch = clamped
        if clamped == self._total_stitches and self._is_playing:
            self.pause()

        slider_segments = [
            (seg.start_stitch, seg.stitch_count, QColor(seg.color_hex)) for seg in self._segments
        ]
        self._slider.set_segments(slider_segments, self._total_stitches)

        self._slider.blockSignals(True)
        self._slider.setMaximum(self._total_stitches)
        self._slider.setValue(self._current_stitch)
        self._slider.blockSignals(False)

        self._sync_controls_enabled()
        self._update_readout()
        if limit_changed:
            self.stitch_limit_changed.emit(self._current_stitch)

    def play(self) -> None:
        """Start 30 Hz forward stitch simulation if plan has stitches."""
        if self._total_stitches <= 0:
            self.pause()
            return
        if self._current_stitch >= self._total_stitches:
            self.seek(0)
        self._stitch_accumulator = 0.0
        self._last_tick_time = time.monotonic()
        if not self._is_playing:
            self._is_playing = True
            self._play_pause_btn.setText(self.tr("Pause"))
        if not self._timer.isActive():
            self._timer.start(self.TICK_INTERVAL_MS)

    def pause(self) -> None:
        """Pause simulation playback safely."""
        self._timer.stop()
        self._stitch_accumulator = 0.0
        self._last_tick_time = None
        self._is_playing = False
        self._play_pause_btn.setText(self.tr("Play"))

    def toggle_play_pause(self) -> None:
        """Toggle between Play and Pause states."""
        if self._is_playing:
            self.pause()
        else:
            self.play()

    def seek(self, stitch_index: int) -> None:
        """Seek directly to clamped stitch index in [0, total_stitches]."""
        clamped = min(max(0, int(stitch_index)), self._total_stitches)
        self._stitch_accumulator = 0.0
        self._last_tick_time = time.monotonic() if self._is_playing else None
        if clamped == self._current_stitch:
            self._update_readout()
            return
        self._current_stitch = clamped
        self._slider.blockSignals(True)
        self._slider.setValue(self._current_stitch)
        self._slider.blockSignals(False)
        self._update_readout()
        self.stitch_limit_changed.emit(self._current_stitch)

    def step_forward(self, count: int = 1) -> None:
        """Advance playback cursor by count stitches."""
        self.pause()
        self.seek(self._current_stitch + max(1, int(count)))

    def step_backward(self, count: int = 1) -> None:
        """Rewind playback cursor by count stitches."""
        self.pause()
        self.seek(self._current_stitch - max(1, int(count)))

    def step_to_start(self) -> None:
        """Rewind playback cursor to stitch 0."""
        self.pause()
        self.seek(0)

    def step_to_end(self) -> None:
        """Jump playback cursor to the final stitch."""
        self.pause()
        self.seek(self._total_stitches)

    def next_color(self) -> None:
        """Jump to the next coalesced color-stop boundary (or end if in last color)."""
        self.pause()
        for seg in self._segments:
            if seg.start_stitch > self._current_stitch:
                self.seek(seg.start_stitch)
                return
        self.seek(self._total_stitches)

    def prev_color(self) -> None:
        """Jump to the previous coalesced color-stop boundary (or start)."""
        self.pause()
        for seg in reversed(self._segments):
            if seg.start_stitch < self._current_stitch:
                self.seek(seg.start_stitch)
                return
        self.seek(0)

    def cleanup(self) -> None:
        """Stop timers cleanly when owning Document closes."""
        self.pause()

    def _on_speed_combo_changed(self, index: int) -> None:
        data = self._speed_combo.itemData(index)
        if data is None:
            return
        self._speed_multiplier = max(0.01, float(data))

    def _on_slider_value_changed(self, value: int) -> None:
        self.seek(value)

    def _on_playback_tick(self) -> None:
        """Advance playback cursor at 30 Hz using fractional stitch accumulation."""
        if not self._is_playing or self._total_stitches <= 0:
            self.pause()
            return

        now = time.monotonic()
        min_dt = self.TICK_INTERVAL_MS / 1000.0
        if self._last_tick_time is None:
            dt = min_dt
        else:
            dt = max(min_dt, min(0.25, now - self._last_tick_time))
        self._last_tick_time = now

        base_spm = self._plan.default_spm if self._plan is not None else self.BASE_SPM
        stitches_per_sec = (base_spm * self._speed_multiplier) / 60.0
        # Accumulate fractional stitches across wall-clock elapsed dt (clamped to 250 ms) so
        # slow frames never fall permanently behind real time.
        self._stitch_accumulator += stitches_per_sec * dt
        whole_steps = int(self._stitch_accumulator)
        if whole_steps <= 0:
            return
        self._stitch_accumulator -= whole_steps

        next_stitch = min(self._total_stitches, self._current_stitch + whole_steps)
        self._current_stitch = next_stitch
        # Block slider signals so programmatic tick updates do not trigger seek().
        self._slider.blockSignals(True)
        self._slider.setValue(self._current_stitch)
        self._slider.blockSignals(False)
        self._update_readout()
        self.stitch_limit_changed.emit(self._current_stitch)

        if self._current_stitch >= self._total_stitches:
            self.pause()

    def _sync_controls_enabled(self) -> None:
        has_stitches = self._total_stitches > 0
        for widget in (
            self._start_btn,
            self._prev_color_btn,
            self._step_back_btn,
            self._play_pause_btn,
            self._step_fwd_btn,
            self._next_color_btn,
            self._end_btn,
            self._slider,
        ):
            widget.setEnabled(has_stitches)

    def _active_segment_and_index(self) -> tuple[_ColorBlockSegment | None, int]:
        if not self._segments:
            return None, -1
        for idx, seg in enumerate(self._segments):
            if seg.start_stitch <= self._current_stitch < seg.end_stitch:
                return seg, idx
        return self._segments[-1], len(self._segments) - 1

    def _update_readout(self) -> None:
        seg, idx = self._active_segment_and_index()
        total_colors = len(self._segments)
        target_swatch = "transparent" if seg is None else seg.color_hex
        if target_swatch != self._last_swatch_color:
            self._swatch_label.setStyleSheet(
                f"border: 1px solid #333; background-color: {target_swatch};"
            )
            self._last_swatch_color = target_swatch

        if seg is None:
            self._swatch_label.setToolTip("")
            self._thread_label.setText(self.tr("No thread"))
            self._readout_label.setText(self.tr("Stitch 0 / 0 · Color 0 / 0"))
            return

        color_index = idx + 1
        tooltip = f"{seg.thread_name} ({seg.color_hex.upper()})"
        if seg.thread_catalog:
            tooltip = f"{seg.thread_name} · {seg.thread_catalog} ({seg.color_hex.upper()})"
        self._swatch_label.setToolTip(tooltip)
        self._thread_label.setText(seg.thread_name)
        self._readout_label.setText(
            f"Stitch {self._current_stitch:,} / {self._total_stitches:,} · "
            f"Color {color_index} / {total_colors}"
        )
