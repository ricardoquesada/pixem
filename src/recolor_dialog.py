# Pixem
# Copyright 2026 - Ricardo Quesada

"""Interactive OKLCH Recolor / Palette Swap dialog with live preview."""

from __future__ import annotations

from collections import Counter
from typing import override

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from embroidery import (
    RECOLOR_PRESETS,
    PreserveNeutrals,
    compute_recolor_mapping,
    format_thread_catalog,
    get_thread_matcher,
    has_thread_palette,
    list_thread_palettes,
    normalize_hex_color,
    shuffled_hue_shift_deg,
)
from image_utils import contrast_text_color
from layer import Layer
from viewport_zoom import create_checkerboard_brush

__all__ = ["RecolorDialog"]


class _RecolorPreviewWidget(QWidget):
    """Crisp pixel-art composite preview reflecting the live recolor map."""

    def __init__(self, layers: list[Layer], parent: QWidget | None = None):
        super().__init__(parent)
        self._layers = layers
        self._color_map: dict[str, str] = {}
        self._checker = create_checkerboard_brush()
        self.setMinimumSize(QSize(260, 180))

    def set_scope_and_map(self, layers: list[Layer], color_map: dict[str, str]) -> None:
        """Updates preview layers and color substitution map."""
        self._layers = layers
        self._color_map = dict(color_map)
        self.update()

    @staticmethod
    def _recolor_qimage(image: QImage, color_map: dict[str, str]) -> QImage:
        out = image.convertToFormat(QImage.Format.Format_ARGB32)
        if not color_map or out.isNull():
            return out
        rgb_map: dict[int, int] = {}
        for src_hex, dst_hex in color_map.items():
            if src_hex == dst_hex:
                continue
            sc = QColor(src_hex)
            dc = QColor(dst_hex)
            if sc.isValid() and dc.isValid():
                rgb_map[sc.rgb() & 0xFFFFFF] = dc.rgb() & 0xFFFFFF
        if not rgb_map:
            return out
        buf = memoryview(out.bits()).cast("I")
        stride = out.bytesPerLine() // 4
        for y in range(out.height()):
            row_off = y * stride
            for x in range(out.width()):
                px = int(buf[row_off + x])
                alpha = px & 0xFF000000
                if alpha == 0:
                    continue
                new_rgb = rgb_map.get(px & 0xFFFFFF)
                if new_rgb is not None:
                    buf[row_off + x] = alpha | new_rgb
        return out

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        try:
            frame = self.rect().adjusted(1, 1, -2, -2)
            painter.fillRect(frame, self._checker)

            visible = [lyr for lyr in self._layers if lyr.visible and not lyr.image.isNull()]
            if visible:
                # Draw the first (or selected) layer cleanly scaled to fit the preview box.
                target = visible[-1]
                recolored = self._recolor_qimage(target.image, self._color_map)
                avail_w = max(1, frame.width() - 16)
                avail_h = max(1, frame.height() - 16)
                scale = min(
                    avail_w / max(1, recolored.width()), avail_h / max(1, recolored.height())
                )
                dw = max(1, round(recolored.width() * scale))
                dh = max(1, round(recolored.height() * scale))
                dx = frame.x() + (frame.width() - dw) // 2
                dy = frame.y() + (frame.height() - dh) // 2
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                painter.drawImage(QRect(dx, dy, dw, dh), recolored)

            painter.setPen(QPen(QColor(140, 140, 150), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(frame)
        finally:
            painter.end()


class RecolorDialog(QDialog):
    """Modal OKLCH palette-swap dialog preserving all custom partition routes."""

    def __init__(
        self,
        all_layers: list[Layer],
        selected_layer: Layer | None,
        *,
        default_palette_id: str = "",
        parent: QWidget | None = None,
    ):
        """Initializes the recolor dialog for ``selected_layer`` or ``all_layers``."""
        super().__init__(parent)
        self.setWindowTitle(self.tr("Recolor / Palette Swap"))
        self.setMinimumWidth(560)

        self._all_unlocked = [lyr for lyr in all_layers if not lyr.locked]
        self._selected_layer = (
            selected_layer if selected_layer is not None and not selected_layer.locked else None
        )
        self._default_palette_id = default_palette_id
        self._active_preset_id: str | None = None
        self._shuffle_seed: int = 1
        self._manual_overrides: dict[str, str] = {}
        self._kept_colors: set[str] = set()
        self._color_map: dict[str, str] = {}
        self._source_colors: list[tuple[str, int]] = []

        self._setup_ui()
        self._rebuild_source_colors()
        self._recompute_mapping()

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(8)

        self._scope_combo = QComboBox(self)
        if self._selected_layer is not None:
            self._scope_combo.addItem(
                self.tr("Selected Layer ({})").format(self._selected_layer.name or "Layer"),
                "selected",
            )
        self._scope_combo.addItem(
            self.tr("All Unlocked Layers ({})").format(len(self._all_unlocked)), "all"
        )
        self._scope_combo.currentIndexChanged.connect(self._on_scope_changed)

        # Top split: live preview on left, controls on right
        top_row = QHBoxLayout()
        self._preview = _RecolorPreviewWidget(self.target_layers(), self)
        top_row.addWidget(self._preview, 1)

        controls_col = QVBoxLayout()
        scope_form = QFormLayout()
        scope_form.addRow(self.tr("Scope:"), self._scope_combo)

        self._palette_combo = QComboBox(self)
        self._palette_combo.addItem(self.tr("Free RGB (No Limit)"), "")
        for info in list_thread_palettes():
            self._palette_combo.addItem(
                f"{info.display_name} ({info.color_count})", info.palette_id
            )
        if self._default_palette_id:
            idx = self._palette_combo.findData(self._default_palette_id)
            if idx >= 0:
                self._palette_combo.setCurrentIndex(idx)
        self._palette_combo.currentIndexChanged.connect(lambda _i=0: self._recompute_mapping())
        scope_form.addRow(self.tr("Limit to Chart:"), self._palette_combo)
        controls_col.addLayout(scope_form)

        # Preserve Neutrals row
        preserve_row = QHBoxLayout()
        self._preserve_white = QCheckBox(self.tr("Preserve White"), self)
        self._preserve_white.setChecked(True)
        self._preserve_black = QCheckBox(self.tr("Preserve Black"), self)
        self._preserve_black.setChecked(True)
        self._preserve_grays = QCheckBox(self.tr("Grays"), self)
        for cb in (self._preserve_white, self._preserve_black, self._preserve_grays):
            cb.toggled.connect(lambda _c=False: self._recompute_mapping())
            preserve_row.addWidget(cb)
        controls_col.addLayout(preserve_row)

        # OKLCH Sliders
        sliders_form = QFormLayout()
        self._hue_slider = QSlider(Qt.Orientation.Horizontal, self)
        self._hue_slider.setRange(-180, 180)
        self._hue_slider.setValue(0)
        self._hue_slider.valueChanged.connect(self._on_slider_changed)
        self._hue_label = QLabel("0°", self)
        hue_box = QHBoxLayout()
        hue_box.addWidget(self._hue_slider, 1)
        hue_box.addWidget(self._hue_label)
        sliders_form.addRow(self.tr("Hue Shift:"), hue_box)

        self._chroma_slider = QSlider(Qt.Orientation.Horizontal, self)
        self._chroma_slider.setRange(0, 200)
        self._chroma_slider.setValue(100)
        self._chroma_slider.valueChanged.connect(self._on_slider_changed)
        self._chroma_label = QLabel("100%", self)
        chroma_box = QHBoxLayout()
        chroma_box.addWidget(self._chroma_slider, 1)
        chroma_box.addWidget(self._chroma_label)
        sliders_form.addRow(self.tr("Saturation:"), chroma_box)

        self._lightness_slider = QSlider(Qt.Orientation.Horizontal, self)
        self._lightness_slider.setRange(-35, 35)
        self._lightness_slider.setValue(0)
        self._lightness_slider.valueChanged.connect(self._on_slider_changed)
        self._lightness_label = QLabel("0%", self)
        light_box = QHBoxLayout()
        light_box.addWidget(self._lightness_slider, 1)
        light_box.addWidget(self._lightness_label)
        sliders_form.addRow(self.tr("Lightness:"), light_box)
        controls_col.addLayout(sliders_form)

        top_row.addLayout(controls_col, 1)
        root.addLayout(top_row)

        # Presets + Shuffle grid
        presets_group = QGroupBox(self.tr("Presets && Shuffle"))
        presets_grid = QGridLayout(presets_group)
        presets_grid.setSpacing(4)
        for idx, preset in enumerate(RECOLOR_PRESETS):
            btn = QPushButton(preset.display_name, presets_group)
            btn.setToolTip(preset.description)
            btn.clicked.connect(lambda _c=False, pid=preset.preset_id: self._apply_preset(pid))
            presets_grid.addWidget(btn, idx // 5, idx % 5)

        shuffle_btn = QPushButton(self.tr("🎲 Shuffle"), presets_group)
        shuffle_btn.setToolTip(self.tr("Deal a random perceptual hue shift"))
        shuffle_btn.clicked.connect(self._on_shuffle)
        reset_btn = QPushButton(self.tr("Reset"), presets_group)
        reset_btn.clicked.connect(self._on_reset)
        next_row = (len(RECOLOR_PRESETS) + 4) // 5
        presets_grid.addWidget(shuffle_btn, next_row, 0, 1, 2)
        presets_grid.addWidget(reset_btn, next_row, 3, 1, 2)
        root.addWidget(presets_group)

        # Per-color mapping rows
        rows_group = QGroupBox(self.tr("Thread Color Mapping"))
        rows_outer = QVBoxLayout(rows_group)
        scroll = QScrollArea(rows_group)
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(190)
        self._rows_container = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_container)
        self._rows_layout.setContentsMargins(4, 4, 4, 4)
        self._rows_layout.setSpacing(4)
        scroll.setWidget(self._rows_container)
        rows_outer.addWidget(scroll)
        root.addWidget(rows_group)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText(self.tr("Apply Recolor"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def target_layers(self) -> list[Layer]:
        """Returns the layers currently targeted by the Scope dropdown."""
        if self._scope_combo.currentData() == "selected" and self._selected_layer is not None:
            return [self._selected_layer]
        return list(self._all_unlocked)

    def color_mapping(self) -> dict[str, str]:
        """Returns the active ``source_hex -> target_hex`` dictionary."""
        return dict(self._color_map)

    def _rebuild_source_colors(self) -> None:
        counts: Counter[str] = Counter()
        for layer in self.target_layers():
            for part in layer.partitions.values():
                if not part.color:
                    continue
                try:
                    norm = normalize_hex_color(part.color)
                except ValueError:
                    continue
                counts[norm] += max(1, part.pixel_count)
        self._source_colors = sorted(counts.items(), key=lambda item: -item[1])

    def _on_scope_changed(self) -> None:
        self._manual_overrides.clear()
        self._kept_colors.clear()
        self._rebuild_source_colors()
        self._recompute_mapping()

    def _on_slider_changed(self) -> None:
        self._active_preset_id = None
        self._hue_label.setText(f"{self._hue_slider.value()}°")
        self._chroma_label.setText(f"{self._chroma_slider.value()}%")
        self._lightness_label.setText(f"{self._lightness_slider.value():+d}%")
        self._recompute_mapping()

    def _apply_preset(self, preset_id: str) -> None:
        self._active_preset_id = preset_id
        self._manual_overrides.clear()
        self._recompute_mapping()

    def _on_shuffle(self) -> None:
        self._active_preset_id = None
        self._manual_overrides.clear()
        shift = shuffled_hue_shift_deg(self._shuffle_seed)
        self._shuffle_seed += 1
        # Map 35..325 into slider -180..180
        slider_val = round(shift - 360.0 if shift > 180.0 else shift)
        self._hue_slider.setValue(slider_val)

    def _on_reset(self) -> None:
        self._active_preset_id = None
        self._manual_overrides.clear()
        self._kept_colors.clear()
        for slider, val in (
            (self._hue_slider, 0),
            (self._chroma_slider, 100),
            (self._lightness_slider, 0),
        ):
            slider.blockSignals(True)
            slider.setValue(val)
            slider.blockSignals(False)
        self._hue_label.setText("0°")
        self._chroma_label.setText("100%")
        self._lightness_label.setText("0%")
        self._recompute_mapping()

    def _recompute_mapping(self) -> None:
        preserve = PreserveNeutrals(
            white=self._preserve_white.isChecked(),
            black=self._preserve_black.isChecked(),
            grays=self._preserve_grays.isChecked(),
        )
        palette_data = self._palette_combo.currentData()
        limit_palette = palette_data if isinstance(palette_data, str) and palette_data else None
        computed = compute_recolor_mapping(
            [c for c, _cnt in self._source_colors],
            preset_id=self._active_preset_id,
            hue_shift_deg=float(self._hue_slider.value()),
            chroma_scale=self._chroma_slider.value() / 100.0,
            lightness_shift=self._lightness_slider.value() / 100.0,
            preserve=preserve,
            limit_palette_id=limit_palette,
        )
        for src in list(computed):
            if src in self._kept_colors:
                computed[src] = src
            elif src in self._manual_overrides:
                computed[src] = self._manual_overrides[src]
        self._color_map = computed
        self._preview.set_scope_and_map(self.target_layers(), self._color_map)
        self._rebuild_rows(limit_palette)

    def _rebuild_rows(self, limit_palette: str | None) -> None:
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        matcher = (
            get_thread_matcher(limit_palette)
            if limit_palette and has_thread_palette(limit_palette)
            else None
        )

        for src_hex, px_count in self._source_colors:
            dst_hex = self._color_map.get(src_hex, src_hex)
            row_w = QWidget(self._rows_container)
            row = QHBoxLayout(row_w)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)

            src_lbl = QLabel(f" {src_hex} ", row_w)
            sc = QColor(src_hex)
            src_lbl.setStyleSheet(
                f"background-color: {src_hex}; color: {contrast_text_color(sc)}; "
                "border-radius: 3px; padding: 2px 6px;"
            )
            row.addWidget(src_lbl)
            row.addWidget(QLabel("→", row_w))

            dc = QColor(dst_hex)
            dst_btn = QPushButton(dst_hex, row_w)
            dst_btn.setMinimumWidth(84)
            dst_btn.setStyleSheet(f"background-color: {dst_hex}; color: {contrast_text_color(dc)};")
            dst_btn.clicked.connect(
                lambda _c=False, s=src_hex, cur=dst_hex: self._on_pick_row_color(s, cur)
            )
            row.addWidget(dst_btn)

            info_text = f"{px_count} px"
            if matcher is not None:
                spec = matcher.match(dst_hex, preserve_color=False)
                cat = format_thread_catalog(spec, require_catalog_number=True)
                info_text = f"{spec.name} ({cat})" if cat else spec.name
            info_lbl = QLabel(info_text, row_w)
            info_lbl.setStyleSheet("color: palette(placeholder-text); font-size: 11px;")
            row.addWidget(info_lbl, 1)

            keep_cb = QCheckBox(self.tr("Keep"), row_w)
            keep_cb.setChecked(src_hex in self._kept_colors)
            keep_cb.toggled.connect(lambda checked, s=src_hex: self._on_keep_toggled(s, checked))
            row.addWidget(keep_cb)

            self._rows_layout.addWidget(row_w)
        self._rows_layout.addStretch(1)

    def _on_pick_row_color(self, src_hex: str, current_dst: str) -> None:
        chosen = QColorDialog.getColor(QColor(current_dst), self, self.tr("Pick Replacement Color"))
        if chosen.isValid():
            self._kept_colors.discard(src_hex)
            self._manual_overrides[src_hex] = normalize_hex_color(chosen.name())
            self._recompute_mapping()

    def _on_keep_toggled(self, src_hex: str, keep: bool) -> None:
        if keep:
            self._kept_colors.add(src_hex)
        else:
            self._kept_colors.discard(src_hex)
        self._recompute_mapping()
