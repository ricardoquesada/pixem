# Pixem
# Copyright 2026 - Ricardo Quesada

"""Unified machine sewing-order Sequence dock widget for ``MainWindow``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, QSize, Qt
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QDockWidget,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from embroidery import ColorBlock, StitchPlan, format_thread_catalog
from image_utils import create_toolbar_glyph_icon
from layer import Layer
from partition import Partition

if TYPE_CHECKING:
    from main_window import MainWindow

__all__ = ["SequencePanel"]


@dataclass(frozen=True, slots=True)
class _SequenceEntry:
    """Metadata attached to each row of the Sequence list."""

    block_index: int
    layer_uuid: str | None
    layer_uuids: tuple[str, ...]
    partition_uuids: tuple[str, ...]
    is_basting: bool
    stop_after: bool
    is_stop_marker: bool = False


_SWATCH_ICON_CACHE: dict[tuple[str, int], QIcon] = {}
_MAX_SWATCH_ICON_CACHE = 512


def _make_swatch_icon(hex_color: str, size: int = 16) -> QIcon:
    """Renders and caches a crisp bordered square thread swatch icon."""
    key = (hex_color.lower(), size)
    cached = _SWATCH_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setPen(QColor(40, 40, 45, 200))
    painter.setBrush(QColor(hex_color))
    painter.drawRoundedRect(1, 1, size - 3, size - 3, 2, 2)
    painter.end()
    icon = QIcon(pixmap)
    if len(_SWATCH_ICON_CACHE) >= _MAX_SWATCH_ICON_CACHE:
        _SWATCH_ICON_CACHE.clear()
    _SWATCH_ICON_CACHE[key] = icon
    return icon


def _group_layer_partition_runs(
    layer: Layer,
    selected_uuids: set[str],
) -> tuple[list[list[tuple[str, Partition]]], int]:
    """Groups ``layer.partitions`` into contiguous same-color / selected runs.

    Returns:
        Tuple ``(runs, selected_run_index)`` where ``selected_run_index`` is
        ``-1`` if none of ``selected_uuids`` were found.
    """
    runs: list[list[tuple[str, Partition]]] = []
    selected_idx = -1

    for key, part in layer.partitions.items():
        in_sel = key in selected_uuids
        color_key = (part.color or "").lower()
        if runs:
            prev_run = runs[-1]
            prev_key, prev_part = prev_run[-1]
            prev_in_sel = prev_key in selected_uuids
            same_sel = in_sel and prev_in_sel
            same_other_color = (
                not in_sel
                and not prev_in_sel
                and not prev_part.stop_after
                and (prev_part.color or "").lower() == color_key
            )
            if same_sel or same_other_color:
                prev_run.append((key, part))
                continue

        if in_sel and selected_idx == -1:
            selected_idx = len(runs)
        runs.append([(key, part)])

    return runs, selected_idx


class SequencePanel:
    """Manages the unified cross-layer machine sewing Sequence dock widget."""

    def __init__(self, window: MainWindow):
        """Builds the Sequence dock, toolbar, and summary footer."""
        self._window = window
        self._entries: list[_SequenceEntry] = []
        self._selected_partition_uuid: str | None = None
        self._last_state_id: int | None = None
        self._last_populate_key: tuple | None = None

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("sequence_list")
        self.list_widget.currentRowChanged.connect(self._on_current_row_changed)
        self.list_widget.itemDoubleClicked.connect(self._on_item_double_clicked)

        self.move_earlier_action = QAction(
            create_toolbar_glyph_icon("move_up"),
            QCoreApplication.translate("MainWindow", "Earlier"),
            window,
        )
        self.move_earlier_action.setToolTip(
            QCoreApplication.translate("MainWindow", "Sew selected color block earlier")
        )
        self.move_earlier_action.triggered.connect(lambda _c=False: self._move_selected(-1))

        self.move_later_action = QAction(
            create_toolbar_glyph_icon("move_down"),
            QCoreApplication.translate("MainWindow", "Later"),
            window,
        )
        self.move_later_action.setToolTip(
            QCoreApplication.translate("MainWindow", "Sew selected color block later")
        )
        self.move_later_action.triggered.connect(lambda _c=False: self._move_selected(1))

        self.toggle_stop_action = QAction(
            create_toolbar_glyph_icon("stop"),
            QCoreApplication.translate("MainWindow", "Stop"),
            window,
        )
        self.toggle_stop_action.setCheckable(True)
        self.toggle_stop_action.setToolTip(
            QCoreApplication.translate(
                "MainWindow", "Insert or remove an explicit machine stop after this block"
            )
        )
        self.toggle_stop_action.triggered.connect(self._on_toggle_stop)

        self.group_colors_action = QAction(
            create_toolbar_glyph_icon("reorder"),
            QCoreApplication.translate("MainWindow", "Group Colors"),
            window,
        )
        self.group_colors_action.setToolTip(
            QCoreApplication.translate(
                "MainWindow",
                "Group matching colors within and across adjacent layers to cut thread changes",
            )
        )
        self.group_colors_action.triggered.connect(self._on_group_colors)

        self.toolbar = QToolBar(QCoreApplication.translate("MainWindow", "Sequence Actions"))
        self.toolbar.setObjectName("sequence_dock_toolbar")
        self.toolbar.setIconSize(QSize(16, 16))
        self.toolbar.setStyleSheet(
            "QToolButton:checked {"
            "  background-color: rgba(220, 38, 38, 0.22);"
            "  border: 1px solid #dc2626;"
            "  border-radius: 4px;"
            "}"
        )
        self.toolbar.addAction(self.move_earlier_action)
        self.toolbar.addAction(self.move_later_action)
        self.toolbar.addAction(self.toggle_stop_action)
        self.toolbar.addAction(self.group_colors_action)

        self.summary_label = QLabel(QCoreApplication.translate("MainWindow", "0 stops · 0 trims"))
        self.summary_label.setStyleSheet("color: palette(placeholder-text); padding: 2px 4px;")

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.list_widget)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.toolbar)

        self.dock = QDockWidget(QCoreApplication.translate("MainWindow", "Sequence"), window)
        self.dock.setObjectName("sequence_dock")
        self.dock.setWidget(container)
        window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        self._sync_action_states()

    def _resolve_block_layers(
        self,
        block: ColorBlock,
        part_to_layer: dict[str, Layer] | None = None,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Returns ``(layer_uuids, layer_names)`` contributing to ``block`` in sewing order."""
        state = self._window.state
        if state is None or block.is_basting:
            return (), ()

        if part_to_layer is None:
            part_to_layer = {}
            for lyr in state.layers:
                for pid in lyr.partitions:
                    part_to_layer[pid] = lyr

        uuids: list[str] = []
        names: list[str] = []
        seen: set[str] = set()
        for pid in block.partition_uuids:
            lyr = part_to_layer.get(pid)
            if lyr is not None and lyr.uuid not in seen:
                seen.add(lyr.uuid)
                uuids.append(lyr.uuid)
                names.append(lyr.name or "Layer")

        if not uuids and block.layer_uuid:
            lyr = state.get_layer_for_uuid(block.layer_uuid)
            if lyr is not None:
                uuids.append(lyr.uuid)
                names.append(lyr.name or "Layer")

        return tuple(uuids), tuple(names)

    def reset_selection(self) -> None:
        """Clears tracked partition selection (e.g. when switching documents)."""
        self._selected_partition_uuid = None
        self._last_populate_key = None

    def populate(self, plan: StitchPlan | None) -> None:
        """Rebuilds the sewing-order list from ``plan.coalesced_export_blocks()``."""
        prev_row = self.list_widget.currentRow()
        state = self._window.state
        state_id = id(state) if state is not None else None
        if state_id != self._last_state_id:
            self._selected_partition_uuid = None
            self._last_populate_key = None
            self._last_state_id = state_id

        if plan is None:
            self._last_populate_key = None
            self.list_widget.blockSignals(True)
            try:
                self.list_widget.clear()
                self._entries.clear()
                self.summary_label.setText(
                    QCoreApplication.translate("MainWindow", "0 stops · 0 trims")
                )
            finally:
                self.list_widget.blockSignals(False)
            self._sync_action_states()
            return

        layer_sig = (
            tuple((lyr.uuid, lyr.name, lyr.locked) for lyr in state.layers)
            if state is not None
            else ()
        )
        plan_sig = (
            id(plan),
            len(plan.blocks),
            tuple(
                (id(b), len(b.runs), b.color_hex, b.is_basting, b.stop_after, b.partition_uuids)
                for b in plan.blocks
            ),
        )
        populate_key = (state_id, plan_sig, layer_sig)
        if populate_key == self._last_populate_key:
            self._sync_action_states()
            return

        tracked_part = self._selected_partition_uuid
        if tracked_part is None and state is not None and state.selected_layer is not None:
            tracked_part = state.selected_layer.selected_partition_uuid
        multi_layer = state is not None and len(state.layers) > 1
        part_to_layer: dict[str, Layer] = {}
        if state is not None:
            for lyr in state.layers:
                for pid in lyr.partitions:
                    part_to_layer[pid] = lyr

        self.list_widget.blockSignals(True)
        try:
            self.list_widget.clear()
            self._entries.clear()

            entries = plan.coalesced_export_blocks_with_stats()
            total_stitches = 0
            total_trims = 0
            total_pauses = 0
            target_row = -1

            for idx, (block, stats) in enumerate(entries):
                total_stitches += stats.needle_stitches
                total_trims += stats.trims
                layer_uuids, layer_names = self._resolve_block_layers(block, part_to_layer)
                item = self._create_row_item(
                    idx,
                    block,
                    stats.needle_stitches,
                    stats.trims,
                    layer_names=layer_names,
                    show_layer_names=multi_layer,
                )
                row_idx = self.list_widget.count()
                self.list_widget.addItem(item)
                self._entries.append(
                    _SequenceEntry(
                        block_index=idx,
                        layer_uuid=block.layer_uuid,
                        layer_uuids=layer_uuids,
                        partition_uuids=block.partition_uuids,
                        is_basting=block.is_basting,
                        stop_after=block.stop_after,
                        is_stop_marker=False,
                    )
                )
                if tracked_part is not None and tracked_part in block.partition_uuids:
                    target_row = row_idx

                if block.stop_after:
                    total_pauses += 1
                    stop_item = self._create_stop_marker_item(idx)
                    self.list_widget.addItem(stop_item)
                    self._entries.append(
                        _SequenceEntry(
                            block_index=idx,
                            layer_uuid=block.layer_uuid,
                            layer_uuids=layer_uuids,
                            partition_uuids=block.partition_uuids,
                            is_basting=block.is_basting,
                            stop_after=True,
                            is_stop_marker=True,
                        )
                    )

            changes = max(0, len(entries) - 1)
            pause_part = (
                QCoreApplication.translate("MainWindow", " · {} pause(s)").format(total_pauses)
                if total_pauses > 0
                else ""
            )
            self.summary_label.setText(
                QCoreApplication.translate(
                    "MainWindow", "{} stops · {} changes{} · {} trims · {:,} st"
                ).format(len(entries), changes, pause_part, total_trims, total_stitches)
            )
            chosen_row = -1
            if 0 <= target_row < self.list_widget.count():
                chosen_row = target_row
            elif 0 <= prev_row < self.list_widget.count():
                chosen_row = prev_row

            if chosen_row >= 0:
                self.list_widget.setCurrentRow(chosen_row)
                item = self.list_widget.item(chosen_row)
                if item is not None:
                    item.setSelected(True)
                    self.list_widget.scrollToItem(item)
                chosen_entry = self._entries[chosen_row]
                if chosen_entry.partition_uuids:
                    if tracked_part not in chosen_entry.partition_uuids:
                        self._selected_partition_uuid = chosen_entry.partition_uuids[0]
                    else:
                        self._selected_partition_uuid = tracked_part
        finally:
            self.list_widget.blockSignals(False)
        self._last_populate_key = populate_key
        self._sync_action_states()

    @staticmethod
    def _create_row_item(
        idx: int,
        block: ColorBlock,
        stitch_count: int,
        trim_count: int,
        *,
        layer_names: tuple[str, ...] = (),
        show_layer_names: bool = False,
    ) -> QListWidgetItem:
        catalog = format_thread_catalog(block.thread, require_catalog_number=True)
        label_name = block.thread.name
        if catalog and not block.is_basting:
            label_name = f"{label_name} ({catalog})"

        badges: list[str] = []
        if trim_count > 0:
            badges.append(f"✂{trim_count}")
        badge_suffix = f"  {' '.join(badges)}" if badges else ""
        layer_suffix = (
            f"  [{' + '.join(layer_names)}]"
            if show_layer_names and layer_names and not block.is_basting
            else ""
        )
        stop_prefix = "⏹ STOP · " if block.stop_after else ""
        text = (
            f"#{idx + 1}  {stop_prefix}{label_name} · {stitch_count:,} st"
            f"{layer_suffix}{badge_suffix}"
        )

        item = QListWidgetItem(_make_swatch_icon(block.color_hex), text)
        if block.stop_after:
            item.setBackground(QColor(220, 38, 38, 28))
        tooltip_lines = [
            f"Stop #{idx + 1}: {label_name}",
            f"Color: {block.color_hex}",
            f"Stitches: {stitch_count:,} | Trims: {trim_count}",
        ]
        if layer_names:
            tooltip_lines.append(f"Layers: {' + '.join(layer_names)}")
        if block.is_basting:
            tooltip_lines.append("Document basting box (sewn first)")
        if block.stop_after:
            tooltip_lines.append("Machine STOP after this block (click Stop button to remove)")
        item.setToolTip("\n".join(tooltip_lines))
        return item

    @staticmethod
    def _create_stop_marker_item(block_idx: int) -> QListWidgetItem:
        """Builds a high-visibility divider row indicating an explicit machine pause."""
        item = QListWidgetItem(
            create_toolbar_glyph_icon("stop"),
            QCoreApplication.translate("MainWindow", "── MACHINE STOP (double-click to remove) ──"),
        )
        item.setForeground(QColor("#dc2626"))
        item.setBackground(QColor(220, 38, 38, 22))
        item.setToolTip(
            QCoreApplication.translate(
                "MainWindow",
                "Machine pauses after Stop #{}. Double-click this row or toggle the Stop "
                "button to remove it.",
            ).format(block_idx + 1)
        )
        return item

    def _current_entry(self) -> _SequenceEntry | None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    def _resolve_last_layer_and_partition(
        self, entry: _SequenceEntry
    ) -> tuple[Layer, Partition] | None:
        """Finds the owning ``(Layer, Partition)`` for the final partition in ``entry``."""
        state = self._window.state
        if state is None or entry.is_basting or not entry.partition_uuids:
            return None
        last_uuid = entry.partition_uuids[-1]
        for lyr in reversed(state.layers):
            part = lyr.partitions.get(last_uuid)
            if part is not None:
                return lyr, part
        return None

    def _visible_layers(self) -> list[Layer]:
        state = self._window.state
        if state is None:
            return []
        return [lyr for lyr in state.layers if lyr.visible and lyr.opacity > 0.0 and lyr.partitions]

    def _can_move(self, entry: _SequenceEntry | None, direction: int) -> bool:
        """Returns True if ``entry`` can legally move one step earlier (-1) or later (+1)."""
        state = self._window.state
        if (
            state is None
            or entry is None
            or entry.is_basting
            or entry.is_stop_marker
            or not entry.partition_uuids
            or len(entry.layer_uuids) != 1
        ):
            return False

        layer = state.get_layer_for_uuid(entry.layer_uuids[0])
        if layer is None or layer.locked:
            return False

        runs, sel_idx = _group_layer_partition_runs(layer, set(entry.partition_uuids))
        if sel_idx < 0:
            return False

        if direction < 0 and sel_idx > 0:
            return True
        if direction > 0 and sel_idx < len(runs) - 1:
            return True

        # At the start/end of its own layer: allow reordering the layer across adjacent layers.
        visible = self._visible_layers()
        if layer not in visible:
            return False
        vis_idx = visible.index(layer)
        if direction < 0:
            return vis_idx > 0
        return vis_idx < len(visible) - 1

    def _sync_action_states(self) -> None:
        state = self._window.state
        has_state = state is not None
        entry = self._current_entry()

        can_stop = False
        if has_state and entry is not None and not entry.is_basting:
            resolved = self._resolve_last_layer_and_partition(entry)
            can_stop = resolved is not None and not resolved[0].locked

        self.move_earlier_action.setEnabled(self._can_move(entry, -1))
        self.move_later_action.setEnabled(self._can_move(entry, 1))
        has_stop = bool(entry.stop_after) if entry is not None else False
        self.toggle_stop_action.setEnabled(can_stop)
        self.toggle_stop_action.blockSignals(True)
        self.toggle_stop_action.setChecked(has_stop)
        self.toggle_stop_action.blockSignals(False)
        self.toggle_stop_action.setToolTip(
            QCoreApplication.translate(
                "MainWindow", "Remove explicit machine stop after this block"
            )
            if has_stop
            else QCoreApplication.translate(
                "MainWindow", "Insert an explicit machine stop after this block"
            )
        )
        self.group_colors_action.setEnabled(has_state and len(self._entries) > 1)

    def _on_item_double_clicked(self, _item: QListWidgetItem) -> None:
        """Removes a machine stop immediately when its divider row is double-clicked."""
        entry = self._current_entry()
        if entry is not None and entry.is_stop_marker:
            self._on_toggle_stop(False)

    def _on_current_row_changed(self, _row: int) -> None:
        self._sync_action_states()
        state = self._window.state
        entry = self._current_entry()
        if entry is None:
            self._selected_partition_uuid = None
            return
        self._selected_partition_uuid = entry.partition_uuids[0] if entry.partition_uuids else None
        if state is None or entry.is_basting or not entry.layer_uuids:
            return
        layer = state.get_layer_for_uuid(entry.layer_uuids[0])
        if layer is None:
            return
        if state.selected_layer_uuid != layer.uuid:
            self._window._on_canvas_layer_selection_changed(layer.uuid)
        if entry.partition_uuids:
            first_part_uuid = entry.partition_uuids[0]
            if first_part_uuid in layer.partitions:
                layer.selected_partition_uuid = first_part_uuid
                self._window._select_partition_in_list(first_part_uuid)
                if self._window.canvas is not None:
                    self._window.canvas.update()

    def _move_selected(self, direction: int) -> None:
        """Moves the selected block one step earlier (-1) or later (+1) in sewing order."""
        state = self._window.state
        entry = self._current_entry()
        if not self._can_move(entry, direction) or state is None or entry is None:
            return

        layer = state.get_layer_for_uuid(entry.layer_uuids[0])
        if layer is None or layer.locked:
            return

        self._selected_partition_uuid = entry.partition_uuids[0]
        layer.selected_partition_uuid = entry.partition_uuids[0]
        runs, sel_idx = _group_layer_partition_runs(layer, set(entry.partition_uuids))

        # Case 1: Move within the same layer by swapping adjacent contiguous runs.
        if direction < 0 and sel_idx > 0:
            runs[sel_idx - 1], runs[sel_idx] = runs[sel_idx], runs[sel_idx - 1]
            new_order = [kv for run in runs for kv in run]
            state.update_layer_partitions(layer, dict(new_order))
            return

        if direction > 0 and sel_idx < len(runs) - 1:
            runs[sel_idx], runs[sel_idx + 1] = runs[sel_idx + 1], runs[sel_idx]
            new_order = [kv for run in runs for kv in run]
            state.update_layer_partitions(layer, dict(new_order))
            return

        # Case 2: At layer boundary -> reorder layer past the adjacent visible layer.
        visible = self._visible_layers()
        vis_idx = visible.index(layer)
        neighbor = visible[vis_idx - 1] if direction < 0 else visible[vis_idx + 1]
        all_layers = list(state.layers)
        all_layers.remove(layer)
        neighbor_idx = all_layers.index(neighbor)
        insert_idx = neighbor_idx if direction < 0 else neighbor_idx + 1
        all_layers.insert(insert_idx, layer)
        state.reorder_layers(all_layers)

    def _on_toggle_stop(self, checked: bool) -> None:
        state = self._window.state
        entry = self._current_entry()
        if state is None or entry is None or entry.is_basting:
            return
        resolved = self._resolve_last_layer_and_partition(entry)
        if resolved is None:
            return
        layer, partition = resolved
        if layer.locked:
            return
        self._selected_partition_uuid = entry.partition_uuids[0]
        state.set_partition_stop_after(layer, partition, checked)

    def _on_group_colors(self) -> None:
        state = self._window.state
        if state is None:
            return
        changed = state.group_colors_in_layers()
        if changed > 0:
            self._window.statusBar().showMessage(
                QCoreApplication.translate("MainWindow", "Grouped colors in {} layer(s).").format(
                    changed
                ),
                3000,
            )
        else:
            self._window.statusBar().showMessage(
                QCoreApplication.translate("MainWindow", "Colors are already grouped."), 3000
            )
