# Pixem
# Copyright 2026 - Ricardo Quesada

"""Interactive ``Export Test Area...`` dialog for clipping a ``StitchPlan``."""

from __future__ import annotations

import os
from enum import Enum, auto
from pathlib import Path
from typing import override

from PySide6.QtCore import QPointF, QRectF, Qt, Signal, Slot
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from embroidery import (
    DEFAULT_THREAD_PALETTE_ID,
    SUPPORTED_MACHINE_FORMATS,
    EmbroideryExporter,
    EmbroideryExportError,
    StitchCommand,
    StitchPlan,
    clip_stitch_plan_to_rect,
    resolve_thread_palette_id,
)
from thread_palette_ui import populate_thread_palette_combo

__all__ = ["ExportTestAreaDialog", "TestAreaPreviewWidget"]

_HANDLE_RADIUS_PX = 6.0
_MIN_CROP_SIZE_MM = 1.0


class _DragMode(Enum):
    NONE = auto()
    MOVE = auto()
    DRAW = auto()
    TOP_LEFT = auto()
    TOP_RIGHT = auto()
    BOTTOM_LEFT = auto()
    BOTTOM_RIGHT = auto()


class TestAreaPreviewWidget(QWidget):
    """Interactive stitch preview with a draggable/resizable millimeter crop box."""

    crop_rect_changed = Signal(float, float, float, float)

    def __init__(
        self,
        plan: StitchPlan,
        initial_crop_mm: tuple[float, float, float, float],
        parent: QWidget | None = None,
    ):
        """Initializes the interactive preview widget."""
        super().__init__(parent)
        self._plan = plan
        self._crop_mm = initial_crop_mm
        self._bounds_mm = self._resolve_view_bounds(plan)
        self._drag_mode = _DragMode.NONE
        self._drag_start_mm = QPointF()
        self._drag_orig_crop = initial_crop_mm
        self.setMinimumSize(420, 320)
        self.setMouseTracking(True)

    @staticmethod
    def _resolve_view_bounds(plan: StitchPlan) -> tuple[float, float, float, float]:
        bounds = plan.design_bounds_mm or plan.compute_stats().bounds_mm
        if bounds is None:
            hw, hh = plan.hoop_size_mm
            return (0.0, 0.0, max(10.0, hw), max(10.0, hh))
        pad = max(2.0, 0.08 * max(bounds[2] - bounds[0], bounds[3] - bounds[1]))
        return (bounds[0] - pad, bounds[1] - pad, bounds[2] + pad, bounds[3] + pad)

    @property
    def crop_rect_mm(self) -> tuple[float, float, float, float]:
        """Current inclusive crop rectangle ``(x0, y0, x1, y1)`` in mm."""
        return self._crop_mm

    def set_crop_rect_mm(
        self, rect_mm: tuple[float, float, float, float], *, emit: bool = False
    ) -> None:
        """Updates the crop rectangle and schedules a repaint."""
        x0, y0, x1, y1 = rect_mm
        norm = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        if norm == self._crop_mm:
            return
        self._crop_mm = norm
        self.update()
        if emit:
            self.crop_rect_changed.emit(*self._crop_mm)

    def _view_transform(self) -> tuple[float, float, float]:
        """Returns ``(scale_px_per_mm, offset_x_px, offset_y_px)``."""
        bx0, by0, bx1, by1 = self._bounds_mm
        span_w = max(1.0, bx1 - bx0)
        span_h = max(1.0, by1 - by0)
        margin = 16.0
        avail_w = max(10.0, self.width() - 2.0 * margin)
        avail_h = max(10.0, self.height() - 2.0 * margin)
        scale = min(avail_w / span_w, avail_h / span_h)
        ox = margin + (avail_w - span_w * scale) * 0.5 - bx0 * scale
        oy = margin + (avail_h - span_h * scale) * 0.5 - by0 * scale
        return scale, ox, oy

    def _mm_to_px(self, x_mm: float, y_mm: float) -> QPointF:
        scale, ox, oy = self._view_transform()
        return QPointF(ox + x_mm * scale, oy + y_mm * scale)

    def _px_to_mm(self, pt: QPointF) -> QPointF:
        scale, ox, oy = self._view_transform()
        return QPointF((pt.x() - ox) / scale, (pt.y() - oy) / scale)

    def _crop_rect_px(self) -> QRectF:
        x0, y0, x1, y1 = self._crop_mm
        p0 = self._mm_to_px(x0, y0)
        p1 = self._mm_to_px(x1, y1)
        return QRectF(p0, p1).normalized()

    def _hit_test(self, pos: QPointF) -> _DragMode:
        rect = self._crop_rect_px()
        corners = (
            (_DragMode.TOP_LEFT, rect.topLeft()),
            (_DragMode.TOP_RIGHT, rect.topRight()),
            (_DragMode.BOTTOM_LEFT, rect.bottomLeft()),
            (_DragMode.BOTTOM_RIGHT, rect.bottomRight()),
        )
        for mode, pt in corners:
            if (pos - pt).manhattanLength() <= _HANDLE_RADIUS_PX * 1.8:
                return mode
        if rect.contains(pos):
            return _DragMode.MOVE
        return _DragMode.DRAW

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position()
        self._drag_mode = self._hit_test(pos)
        self._drag_start_mm = self._px_to_mm(pos)
        self._drag_orig_crop = self._crop_mm
        event.accept()

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._drag_mode == _DragMode.NONE:
            hover = self._hit_test(pos)
            if hover in (_DragMode.TOP_LEFT, _DragMode.BOTTOM_RIGHT):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif hover in (_DragMode.TOP_RIGHT, _DragMode.BOTTOM_LEFT):
                self.setCursor(Qt.CursorShape.SizeBDiagCursor)
            elif hover == _DragMode.MOVE:
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.setCursor(Qt.CursorShape.CrossCursor)
            return

        curr = self._px_to_mm(pos)
        ox0, oy0, ox1, oy1 = self._drag_orig_crop
        if self._drag_mode == _DragMode.MOVE:
            dx = curr.x() - self._drag_start_mm.x()
            dy = curr.y() - self._drag_start_mm.y()
            self.set_crop_rect_mm((ox0 + dx, oy0 + dy, ox1 + dx, oy1 + dy), emit=True)
        elif self._drag_mode == _DragMode.DRAW:
            x0, x1 = sorted((self._drag_start_mm.x(), curr.x()))
            y0, y1 = sorted((self._drag_start_mm.y(), curr.y()))
            if x1 - x0 >= _MIN_CROP_SIZE_MM and y1 - y0 >= _MIN_CROP_SIZE_MM:
                self.set_crop_rect_mm((x0, y0, x1, y1), emit=True)
        else:
            x0, y0, x1, y1 = ox0, oy0, ox1, oy1
            if self._drag_mode in (_DragMode.TOP_LEFT, _DragMode.BOTTOM_LEFT):
                x0 = min(curr.x(), x1 - _MIN_CROP_SIZE_MM)
            if self._drag_mode in (_DragMode.TOP_RIGHT, _DragMode.BOTTOM_RIGHT):
                x1 = max(curr.x(), x0 + _MIN_CROP_SIZE_MM)
            if self._drag_mode in (_DragMode.TOP_LEFT, _DragMode.TOP_RIGHT):
                y0 = min(curr.y(), y1 - _MIN_CROP_SIZE_MM)
            if self._drag_mode in (_DragMode.BOTTOM_LEFT, _DragMode.BOTTOM_RIGHT):
                y1 = max(curr.y(), y0 + _MIN_CROP_SIZE_MM)
            self.set_crop_rect_mm((x0, y0, x1, y1), emit=True)
        event.accept()

    @override
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_mode = _DragMode.NONE
            event.accept()
            return
        super().mouseReleaseEvent(event)

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(246, 247, 250))

        # Draw hoop border if visible within preview bounds.
        hoop_w, hoop_h = self._plan.hoop_size_mm
        hoop_rect = QRectF(self._mm_to_px(0.0, 0.0), self._mm_to_px(hoop_w, hoop_h))
        painter.setPen(QPen(QColor(180, 188, 200), 1.0, Qt.PenStyle.DotLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(hoop_rect)

        # Draw non-basting stitch runs.
        for block in self._plan.coalesced_export_blocks():
            if block.is_basting:
                continue
            painter.setPen(QPen(QColor(block.color_hex), 1.3))
            for run in block.runs:
                prev: QPointF | None = None
                for st in run.stitches:
                    if st.command != StitchCommand.STITCH:
                        prev = None
                        continue
                    curr = self._mm_to_px(st.x_mm, st.y_mm)
                    if prev is not None:
                        painter.drawLine(prev, curr)
                    prev = curr

        # Draw darkened scrim outside the crop box.
        crop_px = self._crop_rect_px()
        scrim = QColor(15, 23, 42, 110)
        w, h = float(self.width()), float(self.height())
        painter.fillRect(QRectF(0.0, 0.0, w, max(0.0, crop_px.top())), scrim)
        painter.fillRect(
            QRectF(0.0, crop_px.bottom(), w, max(0.0, h - crop_px.bottom())),
            scrim,
        )
        painter.fillRect(
            QRectF(0.0, crop_px.top(), max(0.0, crop_px.left()), crop_px.height()),
            scrim,
        )
        painter.fillRect(
            QRectF(
                crop_px.right(),
                crop_px.top(),
                max(0.0, w - crop_px.right()),
                crop_px.height(),
            ),
            scrim,
        )

        # Draw high-contrast crop border and corner handles.
        painter.setPen(QPen(QColor("#2563eb"), 2.0, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(crop_px)

        painter.setPen(QPen(QColor("#1e40af"), 1.5))
        painter.setBrush(QColor("#ffffff"))
        r = _HANDLE_RADIUS_PX * 0.75
        for corner in (
            crop_px.topLeft(),
            crop_px.topRight(),
            crop_px.bottomLeft(),
            crop_px.bottomRight(),
        ):
            painter.drawRect(QRectF(corner.x() - r, corner.y() - r, 2.0 * r, 2.0 * r))

        # Dimension badge above the crop box.
        x0, y0, x1, y1 = self._crop_mm
        badge = f"{x1 - x0:.1f} × {y1 - y0:.1f} mm"
        painter.setPen(QColor("#1e3a8a"))
        painter.drawText(
            QPointF(max(6.0, crop_px.left() + 4.0), max(16.0, crop_px.top() - 6.0)),
            badge,
        )
        painter.end()


class ExportTestAreaDialog(QDialog):
    """Modal dialog for clipping a sub-region of a ``StitchPlan`` and exporting it."""

    def __init__(
        self,
        plan: StitchPlan,
        *,
        default_dir: str = "",
        default_basename: str = "design",
        default_palette_id: str | None = None,
        default_snap_to_pec: bool = False,
        parent: QWidget | None = None,
    ):
        """Initializes the Export Test Area dialog."""
        super().__init__(parent)
        self.setWindowTitle(self.tr("Export Test Area"))
        self.resize(820, 500)

        self._source_plan = plan
        self._default_dir = default_dir
        self._default_basename = default_basename
        self._design_bounds = self._compute_design_bounds(plan)
        initial_crop = self._default_crop_rect(self._design_bounds)
        self._clipped_plan = clip_stitch_plan_to_rect(plan, initial_crop)
        self._exported_path: Path | None = None

        self._preview = TestAreaPreviewWidget(plan, initial_crop)
        self._preview.crop_rect_changed.connect(self._on_preview_crop_changed)

        self._x0_spin = self._make_coord_spin(initial_crop[0])
        self._y0_spin = self._make_coord_spin(initial_crop[1])
        self._x1_spin = self._make_coord_spin(initial_crop[2])
        self._y1_spin = self._make_coord_spin(initial_crop[3])

        coords_group = QGroupBox(self.tr("Test Area Bounds (mm)"))
        coords_form = QFormLayout(coords_group)
        coords_form.addRow(self.tr("Left (X0):"), self._x0_spin)
        coords_form.addRow(self.tr("Top (Y0):"), self._y0_spin)
        coords_form.addRow(self.tr("Right (X1):"), self._x1_spin)
        coords_form.addRow(self.tr("Bottom (Y1):"), self._y1_spin)

        self._full_design_btn = QPushButton(self.tr("Select Full Design"))
        self._full_design_btn.clicked.connect(self._on_select_full_design)
        coords_form.addRow("", self._full_design_btn)

        self._stats_label = QLabel()
        self._stats_label.setWordWrap(True)
        stats_group = QGroupBox(self.tr("Sample Telemetry"))
        stats_layout = QVBoxLayout(stats_group)
        stats_layout.addWidget(self._stats_label)

        export_group = QGroupBox(self.tr("Machine Export"))
        export_form = QFormLayout(export_group)

        self._format_combo = QComboBox()
        for ext, label, pattern in SUPPORTED_MACHINE_FORMATS:
            self._format_combo.addItem(f"{label} ({pattern})", ext)
        export_form.addRow(self.tr("Format:"), self._format_combo)

        self._palette_combo = QComboBox()
        resolved_palette = resolve_thread_palette_id(
            default_palette_id or DEFAULT_THREAD_PALETTE_ID
        )
        populate_thread_palette_combo(self._palette_combo, resolved_palette)
        export_form.addRow(self.tr("Thread Palette:"), self._palette_combo)

        self._snap_checkbox = QCheckBox(self.tr("Snap colors to thread chart"))
        self._snap_checkbox.setChecked(default_snap_to_pec)
        export_form.addRow("", self._snap_checkbox)

        self._export_btn = QPushButton(self.tr("Export Test Area..."))
        self._export_btn.setDefault(True)
        self._export_btn.clicked.connect(self._on_export_clicked)
        close_btn = QPushButton(self.tr("Close"))
        close_btn.clicked.connect(self.reject)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        btn_row.addWidget(self._export_btn)

        controls_col = QVBoxLayout()
        controls_col.addWidget(coords_group)
        controls_col.addWidget(stats_group)
        controls_col.addWidget(export_group)
        controls_col.addStretch(1)
        controls_col.addLayout(btn_row)

        preview_col = QVBoxLayout()
        hint = QLabel(
            self.tr("Drag inside box to move, drag corners to resize, or drag outside to redraw.")
        )
        hint.setStyleSheet("color: palette(placeholder-text);")
        preview_col.addWidget(self._preview, 1)
        preview_col.addWidget(hint)

        root = QHBoxLayout(self)
        root.addLayout(preview_col, 3)
        root.addLayout(controls_col, 2)

        self._refresh_clipped_plan()

    @staticmethod
    def _compute_design_bounds(plan: StitchPlan) -> tuple[float, float, float, float]:
        bounds = plan.design_bounds_mm or plan.compute_stats().bounds_mm
        if bounds is None:
            hw, hh = plan.hoop_size_mm
            return (0.0, 0.0, max(10.0, hw), max(10.0, hh))
        return bounds

    @staticmethod
    def _default_crop_rect(
        bounds: tuple[float, float, float, float],
    ) -> tuple[float, float, float, float]:
        x0, y0, x1, y1 = bounds
        w = max(1.0, x1 - x0)
        h = max(1.0, y1 - y0)
        if w <= 12.0 and h <= 12.0:
            return (round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2))
        cx = 0.5 * (x0 + x1)
        cy = 0.5 * (y0 + y1)
        half_w = max(5.0, min(w * 0.5, w * 0.35))
        half_h = max(5.0, min(h * 0.5, h * 0.35))
        return (
            round(cx - half_w, 2),
            round(cy - half_h, 2),
            round(cx + half_w, 2),
            round(cy + half_h, 2),
        )

    def _make_coord_spin(self, value: float) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(-2000.0, 2000.0)
        spin.setDecimals(2)
        spin.setSingleStep(1.0)
        spin.setValue(value)
        spin.valueChanged.connect(self._on_spinboxes_changed)
        return spin

    @property
    def crop_rect_mm(self) -> tuple[float, float, float, float]:
        """Current selected millimeter crop rectangle ``(x0, y0, x1, y1)``."""
        return self._preview.crop_rect_mm

    @property
    def clipped_plan(self) -> StitchPlan:
        """Latest clipped ``StitchPlan`` corresponding to ``crop_rect_mm``."""
        return self._clipped_plan

    @property
    def exported_path(self) -> Path | None:
        """Destination path written during the dialog session, or None if not exported."""
        return self._exported_path

    def export_to_path(self, filepath: str | os.PathLike[str]) -> Path:
        """Exports the current clipped sample centered in the hoop to ``filepath``."""
        palette_id = self._palette_combo.currentData()
        exporter = EmbroideryExporter()
        written = exporter.export(
            plan=self._clipped_plan,
            filepath=filepath,
            design_name=f"{self._default_basename}_test",
            origin_mode="design_center",
            snap_to_pec=self._snap_checkbox.isChecked(),
            thread_palette=palette_id if isinstance(palette_id, str) else None,
        )
        self._exported_path = written
        return written

    def _sync_spinboxes(self, rect_mm: tuple[float, float, float, float]) -> None:
        for spin, val in zip(
            (self._x0_spin, self._y0_spin, self._x1_spin, self._y1_spin),
            rect_mm,
            strict=True,
        ):
            spin.blockSignals(True)
            spin.setValue(round(val, 2))
            spin.blockSignals(False)

    def _refresh_clipped_plan(self) -> None:
        self._clipped_plan = clip_stitch_plan_to_rect(self._source_plan, self.crop_rect_mm)
        stats = self._clipped_plan.compute_stats()
        stops = len(self._clipped_plan.blocks)
        x0, y0, x1, y1 = self.crop_rect_mm
        sec = stats.estimated_duration_sec
        dur = f"~{round(sec)}s" if sec < 60 else f"~{max(1, round(sec / 60.0))}m"
        self._stats_label.setText(
            self.tr(
                "Patch: {:.1f} × {:.1f} mm\n"
                "Stitches: {:,} · Color Stops: {} · Trims: {}\n"
                "Estimated sew time: {}"
            ).format(x1 - x0, y1 - y0, stats.total_stitches, stops, stats.total_trims, dur)
        )
        self._export_btn.setEnabled(stats.total_stitches > 0)

    @Slot(float, float, float, float)
    def _on_preview_crop_changed(self, x0: float, y0: float, x1: float, y1: float) -> None:
        self._sync_spinboxes((x0, y0, x1, y1))
        self._refresh_clipped_plan()

    @Slot()
    def _on_spinboxes_changed(self) -> None:
        rect = (
            self._x0_spin.value(),
            self._y0_spin.value(),
            self._x1_spin.value(),
            self._y1_spin.value(),
        )
        self._preview.set_crop_rect_mm(rect, emit=False)
        self._refresh_clipped_plan()

    @Slot()
    def _on_select_full_design(self) -> None:
        self._preview.set_crop_rect_mm(self._design_bounds, emit=False)
        self._sync_spinboxes(self._design_bounds)
        self._refresh_clipped_plan()

    @Slot()
    def _on_export_clicked(self) -> None:
        ext = str(self._format_combo.currentData() or "pes")
        suggested = os.path.join(self._default_dir, f"{self._default_basename}_test.{ext}")
        filters = ";;".join(f"{label} ({pat})" for _, label, pat in SUPPORTED_MACHINE_FORMATS)
        selected_filter = next(
            (f"{label} ({pat})" for code, label, pat in SUPPORTED_MACHINE_FORMATS if code == ext),
            "",
        )
        filepath, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("Export Test Area"),
            suggested,
            filters,
            selected_filter,
        )
        if not filepath:
            return
        if not os.path.splitext(filepath)[1]:
            filepath = f"{filepath}.{ext}"
        try:
            self.export_to_path(filepath)
        except EmbroideryExportError as exc:
            QMessageBox.warning(self, self.tr("Export Test Area Failed"), str(exc))
            return
        self.accept()
