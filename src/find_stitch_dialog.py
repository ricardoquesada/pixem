# Pixem
# Copyright 2026 - Ricardo Quesada

"""Compact Find Stitch dialog (``Ctrl+Shift+F``) for jumping to a stitch index."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from embroidery.model import StitchPlan
from embroidery.threads import format_thread_catalog

__all__ = ["FindStitchDialog"]


@dataclass(frozen=True, slots=True)
class _StopRange:
    """1-indexed inclusive stitch range for one coalesced color stop."""

    stop_number: int
    start_stitch: int
    end_stitch: int
    thread_label: str


def _build_stop_ranges(plan: StitchPlan) -> tuple[list[_StopRange], int]:
    """Builds 1-indexed inclusive color-stop spans for ``plan``."""
    ranges: list[_StopRange] = []
    cursor = 0
    for idx, block in enumerate(plan.coalesced_export_blocks(), start=1):
        count = block.needle_stitch_count
        if count <= 0:
            continue
        catalog = format_thread_catalog(block.thread, require_catalog_number=True)
        thread_label = f"{block.thread.name} ({catalog})" if catalog else block.thread.name
        ranges.append(
            _StopRange(
                stop_number=idx,
                start_stitch=cursor + 1,
                end_stitch=cursor + count,
                thread_label=thread_label,
            )
        )
        cursor += count
    return ranges, cursor


class FindStitchDialog(QDialog):
    """Modal prompt accepting a 1-indexed stitch number with live stop context."""

    def __init__(
        self,
        plan: StitchPlan,
        initial_stitch: int = 1,
        parent: QWidget | None = None,
    ):
        """Initializes the dialog for ``plan``.

        Args:
            plan: Active digitized ``StitchPlan`` with at least one stitch.
            initial_stitch: Initial 1-indexed stitch number pre-filled in the box.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self.setWindowTitle(self.tr("Find Stitch"))
        self.setMinimumWidth(340)

        self._stop_ranges, self._total_stitches = _build_stop_ranges(plan)
        upper = max(1, self._total_stitches)
        clamped_initial = max(1, min(upper, int(initial_stitch)))

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self._spinbox = QSpinBox(self)
        self._spinbox.setRange(1, upper)
        self._spinbox.setValue(clamped_initial)
        self._spinbox.setSuffix(f" / {upper:,}")
        self._spinbox.valueChanged.connect(self._update_context_label)
        form.addRow(self.tr("Stitch Number:"), self._spinbox)
        layout.addLayout(form)

        self._context_label = QLabel("", self)
        self._context_label.setWordWrap(True)
        self._context_label.setStyleSheet("color: palette(placeholder-text); font-size: 11px;")
        layout.addWidget(self._context_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._update_context_label(clamped_initial)
        self._spinbox.selectAll()
        self._spinbox.setFocus()

    @property
    def stitch_number(self) -> int:
        """Selected 1-indexed stitch number."""
        return int(self._spinbox.value())

    def _update_context_label(self, stitch_num: int) -> None:
        total_stops = len(self._stop_ranges)
        for stop in self._stop_ranges:
            if stop.start_stitch <= stitch_num <= stop.end_stitch:
                local_idx = stitch_num - stop.start_stitch + 1
                local_total = stop.end_stitch - stop.start_stitch + 1
                self._context_label.setText(
                    self.tr("Color Stop {}/{} — {} (stitch {} of {})").format(
                        stop.stop_number,
                        total_stops,
                        stop.thread_label,
                        local_idx,
                        local_total,
                    )
                )
                return
        self._context_label.setText("")
