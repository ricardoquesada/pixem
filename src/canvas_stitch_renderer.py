# Pixem
# Copyright 2025 Ricardo Quesada
"""Two-tier stitch tile renderer and incremental playback buffer for ``Canvas``."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QTransform

import stitch_rendering
from canvas_transform_controller import center_rotation_transform
from embroidery import BASTING_BOX_LAYER_UUID, ColorBlock, StitchCommand, StitchPlan
from layer import Layer
from state import State
from stitch_cache import StitchPlanCache, Tier2CacheKey, Tier2Entry

DIMMED_PARTITION_OPACITY = 0.35
UNDERLAY_OPACITY = 0.15
MAX_TIER2_TILE_DIM = 8192


def _make_tile_image_and_painter(
    img_w: int,
    img_h: int,
    dpr: float,
    scale: float,
    bounds_mm: QRectF,
    max_tile_dim: int = MAX_TIER2_TILE_DIM,
) -> tuple[QImage, QPainter] | None:
    """Allocates a transparent premultiplied tile and world-mapped ``QPainter``."""
    if img_w <= 0 or img_h <= 0 or max(img_w, img_h) > max_tile_dim:
        return None
    img = QImage(img_w, img_h, QImage.Format.Format_ARGB32_Premultiplied)
    if img.isNull():
        return None
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)
    painter.translate(-bounds_mm.x(), -bounds_mm.y())
    return img, painter


def _acquire_transparent_tile_image(
    existing: QImage | None,
    img_w: int,
    img_h: int,
    dpr: float,
    max_tile_dim: int = MAX_TIER2_TILE_DIM,
) -> QImage | None:
    """Reuses ``existing`` if geometry and DPR match, or allocates a fresh tile."""
    if img_w <= 0 or img_h <= 0 or max(img_w, img_h) > max_tile_dim:
        return None
    if (
        existing is not None
        and not existing.isNull()
        and existing.width() == img_w
        and existing.height() == img_h
        and abs(float(existing.devicePixelRatioF()) - dpr) < 1e-4
    ):
        existing.fill(Qt.GlobalColor.transparent)
        return existing
    img = QImage(img_w, img_h, QImage.Format.Format_ARGB32_Premultiplied)
    if img.isNull():
        return None
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.GlobalColor.transparent)
    return img


def _open_tile_world_painter(img: QImage, scale: float, bounds_mm: QRectF) -> QPainter:
    """Opens an anti-aliased world-mm ``QPainter`` over a snapped tile image."""
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)
    painter.translate(-bounds_mm.x(), -bounds_mm.y())
    return painter


@dataclass(slots=True)
class PartialLayerPlaybackBuffer:
    """Reusable append-only raster cache for partial Stitch Simulator playback."""

    key: tuple
    img_w: int
    img_h: int
    dpr: float
    bounds_mm: QRectF
    primary_image: QImage
    dimmed_image: QImage | None = None
    primary_jump_image: QImage | None = None
    dimmed_jump_image: QImage | None = None
    composite_image: QImage | None = None
    rendered_count: int = 0
    drawn_indices: set[int] = None  # type: ignore[assignment]
    reticle_pt: tuple[float, float] | None = None
    reticle_color: QColor | None = None

    def __post_init__(self) -> None:
        if self.drawn_indices is None:
            self.drawn_indices = set()


def needle_position_at_limit(
    plan: StitchPlan,
    state: State,
    stitch_limit: int,
) -> tuple[float, float] | None:
    """Returns world ``(x_mm, y_mm)`` of the active needle at ``stitch_limit``, or None."""
    if stitch_limit <= 0:
        return None
    blocks_by_layer: dict[str | None, list[ColorBlock]] = {}
    for block in plan.blocks:
        blocks_by_layer.setdefault(block.layer_uuid, []).append(block)

    remaining = stitch_limit
    for block in blocks_by_layer.get(BASTING_BOX_LAYER_UUID, ()):
        blk_count = block.needle_stitch_count
        if blk_count <= 0:
            continue
        if remaining > blk_count:
            remaining -= blk_count
            continue
        for run in block.runs:
            for stitch in run.stitches:
                if stitch.command != StitchCommand.STITCH:
                    continue
                remaining -= 1
                if remaining == 0:
                    return (stitch.x_mm, stitch.y_mm)

    for layer in state.layers:
        if not layer.visible or layer.opacity <= 0.0:
            continue
        for block in blocks_by_layer.get(layer.uuid, ()):
            blk_count = block.needle_stitch_count
            if blk_count <= 0:
                continue
            if remaining > blk_count:
                remaining -= blk_count
                continue
            for run in block.runs:
                for stitch in run.stitches:
                    if stitch.command != StitchCommand.STITCH:
                        continue
                    remaining -= 1
                    if remaining == 0:
                        return (stitch.x_mm, stitch.y_mm)
    return None


def painter_device_pixel_ratio(painter: QPainter) -> float:
    """Returns the active finite device pixel ratio >= 1.0 for ``painter``."""
    device = painter.device()
    if device is None:
        return 1.0
    dpr = float(device.devicePixelRatioF())
    if not math.isfinite(dpr) or dpr < 1.0:
        return 1.0
    return dpr


def _layer_qtransform(
    position: QPointF,
    pixel_size: object,
    rotation: float,
    image_size_px: tuple[int, int],
) -> QTransform:
    orig_w = image_size_px[0] * pixel_size.width()
    orig_h = image_size_px[1] * pixel_size.height()
    cx = position.x() + orig_w * 0.5
    cy = position.y() + orig_h * 0.5

    transform = QTransform()
    transform.translate(cx, cy)
    transform.rotate(rotation)
    transform.translate(-cx, -cy)
    transform.translate(position.x(), position.y())
    transform.scale(pixel_size.width(), pixel_size.height())
    return transform


def compute_transform_delta(
    layer: Layer,
    new_pos: QPointF,
    new_px: object,
    new_rot: float,
) -> QTransform | None:
    """Computes the incremental preview transform between cached and live layer poses."""
    img_size = (layer.image.width(), layer.image.height())
    if img_size[0] <= 0 or img_size[1] <= 0:
        return None
    t_old = _layer_qtransform(layer.position, layer.pixel_size, layer.rotation, img_size)
    t_new = _layer_qtransform(new_pos, new_px, new_rot, img_size)
    inv_old, invertible = t_old.inverted()
    if not invertible:
        return None
    return inv_old * t_new


def snap_bounds_to_scale(
    min_x_mm: float,
    min_y_mm: float,
    max_x_mm: float,
    max_y_mm: float,
    scale: float,
    pad_mm: float,
) -> tuple[QRectF, int, int]:
    """Snaps padded world bounds onto exact integer pixels at ``scale``."""
    px_left = math.floor((min_x_mm - pad_mm) * scale)
    px_top = math.floor((min_y_mm - pad_mm) * scale)
    px_right = math.ceil((max_x_mm + pad_mm) * scale)
    px_bottom = math.ceil((max_y_mm + pad_mm) * scale)
    img_w = max(1, px_right - px_left)
    img_h = max(1, px_bottom - px_top)
    bounds_mm = QRectF(
        px_left / scale,
        px_top / scale,
        img_w / scale,
        img_h / scale,
    )
    return bounds_mm, img_w, img_h


def compute_layer_world_bounds(
    layer: Layer,
    blocks: list[ColorBlock],
    include_underlay: bool,
) -> tuple[float, float, float, float] | None:
    """Computes world-mm bounding box ``(min_x, min_y, max_x, max_y)``, or None."""
    min_x = math.inf
    min_y = math.inf
    max_x = -math.inf
    max_y = -math.inf
    has_bounds = False
    for block in blocks:
        blk_bounds = block.bounds_mm
        if blk_bounds is None:
            continue
        has_bounds = True
        bx0, by0, bx1, by1 = blk_bounds
        min_x = min(min_x, bx0)
        min_y = min(min_y, by0)
        max_x = max(max_x, bx1)
        max_y = max(max_y, by1)

    if include_underlay:
        orig_w = layer.image.width() * layer.pixel_size.width()
        orig_h = layer.image.height() * layer.pixel_size.height()
        rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)
        tr = center_rotation_transform(rect.center(), layer.rotation)
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()):
            mapped = tr.map(corner)
            has_bounds = True
            mx, my = mapped.x(), mapped.y()
            min_x = min(min_x, mx)
            min_y = min(min_y, my)
            max_x = max(max_x, mx)
            max_y = max(max_y, my)

    if not has_bounds:
        return None
    return (min_x, min_y, max_x, max_y)


def draw_needle_reticle(
    painter: QPainter,
    point_mm: tuple[float, float],
    thread_color: QColor,
    bg_color: QColor,
    scale: float,
) -> None:
    """Draws a high-contrast crosshair + ring at the simulated needle position."""
    rx, ry = point_mm
    arm_mm = 5.0 / scale
    ring_r_mm = 4.2 / scale
    reticle_color = stitch_rendering.contrasting_thread_color(thread_color, bg_color, 4.5)
    halo_color = (
        QColor(0, 0, 0, 210)
        if stitch_rendering.relative_luminance(reticle_color) > 0.35
        else QColor(255, 255, 255, 210)
    )

    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(halo_color, 3.0 / scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawEllipse(QPointF(rx, ry), ring_r_mm, ring_r_mm)
    painter.drawLine(QLineF(rx - arm_mm, ry, rx + arm_mm, ry))
    painter.drawLine(QLineF(rx, ry - arm_mm, rx, ry + arm_mm))

    painter.setPen(QPen(reticle_color, 1.5 / scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawEllipse(QPointF(rx, ry), ring_r_mm, ring_r_mm)
    painter.drawLine(QLineF(rx - arm_mm, ry, rx + arm_mm, ry))
    painter.drawLine(QLineF(rx, ry - arm_mm, rx, ry + arm_mm))
    painter.restore()


def paint_layer_pixel_underlay(painter: QPainter, layer: Layer) -> None:
    """Paints a 15% opacity pixel-art underlay using exact floating-point bounds."""
    orig_w = layer.image.width() * layer.pixel_size.width()
    orig_h = layer.image.height() * layer.pixel_size.height()
    if orig_w <= 0.0 or orig_h <= 0.0:
        return
    rect = QRectF(layer.position.x(), layer.position.y(), orig_w, orig_h)
    painter.save()
    painter.setOpacity(painter.opacity() * UNDERLAY_OPACITY)
    painter.translate(rect.center().x(), rect.center().y())
    painter.rotate(layer.rotation)
    painter.translate(-rect.center().x(), -rect.center().y())
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    painter.drawImage(rect, layer.image)
    painter.restore()


class CanvasStitchRenderer:
    """Coordinates Tier-2 stitch tile rasterization and incremental playback caching."""

    def __init__(
        self,
        stitch_cache: StitchPlanCache,
        max_tile_dim_getter: Callable[[], int] = lambda: MAX_TIER2_TILE_DIM,
    ):
        """Initializes the renderer backed by ``stitch_cache``."""
        self._stitch_cache = stitch_cache
        self._max_tile_dim_getter = max_tile_dim_getter
        self._playback_steps_plan_id: int | None = None
        self._playback_steps_cache: dict[
            tuple[int, str | None], tuple[stitch_rendering.StitchPlaybackStep, ...]
        ] = {}
        self._partial_playback_buffers: dict[str, PartialLayerPlaybackBuffer] = {}

    @property
    def partial_playback_buffers(self) -> dict[str, PartialLayerPlaybackBuffer]:
        """Incremental per-layer buffers used by Stitch Simulator playback."""
        return self._partial_playback_buffers

    def invalidate_playback_caches(self) -> None:
        """Clears cached partial playback buffers and precomputed stitch step tuples."""
        self._partial_playback_buffers.clear()
        self._playback_steps_cache.clear()
        self._playback_steps_plan_id = None

    def get_or_build_tier2_entry(
        self,
        state: State,
        layer: Layer,
        plan: StitchPlan,
        layer_blocks: list[ColorBlock],
        view_mode: stitch_rendering.ViewMode,
        bg_color: QColor,
        scale: float,
        selected_partition_uuid: str | None,
        show_pixel_underlay: bool,
        dpr: float = 1.0,
    ) -> Tier2Entry | None:
        """Fetches or rasterizes the Tier-2 cache tile for a single layer."""
        zoom = float(state.zoom_factor)
        block_hash = self._stitch_cache.get_layer_block_hash(layer, plan, show_pixel_underlay)
        cache_key = Tier2CacheKey(
            layer.uuid,
            int(view_mode),
            bg_color.name(),
            round(zoom, 6),
            round(scale, 6),
            round(dpr, 4),
            show_pixel_underlay,
            selected_partition_uuid,
            block_hash,
        )
        cached = self._stitch_cache.get_tier2(cache_key)
        if cached is not None:
            return cached

        raw_bounds = compute_layer_world_bounds(layer, layer_blocks, show_pixel_underlay)
        if raw_bounds is None:
            return None

        pad_mm = max(2.0, 6.0 / scale)
        bounds_mm, img_w, img_h = snap_bounds_to_scale(
            raw_bounds[0], raw_bounds[1], raw_bounds[2], raw_bounds[3], scale * dpr, pad_mm
        )
        if max(img_w, img_h) > self._max_tile_dim_getter():
            return None

        block_buckets = [
            (
                block,
                *stitch_rendering.extract_block_buckets(
                    block, selected_partition_uuid, max_stitches=None
                )[:2],
            )
            for block in layer_blocks
        ]
        tiles = self._render_tier2_tiles(
            layer=layer,
            block_buckets=block_buckets,
            bounds_mm=bounds_mm,
            img_w=img_w,
            img_h=img_h,
            dpr=dpr,
            scale=scale,
            view_mode=view_mode,
            bg_color=bg_color,
            show_underlay=show_pixel_underlay,
            selected_partition_uuid=selected_partition_uuid,
        )
        if tiles is None:
            return None
        stitch_image, jump_image = tiles
        entry = Tier2Entry(
            stitch_image=stitch_image,
            jump_image=jump_image,
            bounds_mm=bounds_mm,
        )
        self._stitch_cache.put_tier2(cache_key, entry)
        return entry

    def _render_tier2_tiles(
        self,
        layer: Layer,
        block_buckets: list[
            tuple[ColorBlock, stitch_rendering.PrimitiveBucket, stitch_rendering.PrimitiveBucket]
        ],
        bounds_mm: QRectF,
        img_w: int,
        img_h: int,
        dpr: float,
        scale: float,
        view_mode: stitch_rendering.ViewMode,
        bg_color: QColor,
        show_underlay: bool,
        selected_partition_uuid: str | None,
    ) -> tuple[QImage, QImage | None] | None:
        has_any_jumps = any(
            pri.intra_jumps
            or pri.intra_trim_jumps
            or (selected_partition_uuid is not None and (dim.intra_jumps or dim.intra_trim_jumps))
            for _b, pri, dim in block_buckets
        )

        max_tile_dim = self._max_tile_dim_getter()
        stitch_tile = _make_tile_image_and_painter(
            img_w, img_h, dpr, scale, bounds_mm, max_tile_dim=max_tile_dim
        )
        if stitch_tile is None:
            return None
        stitch_image, stitch_painter = stitch_tile

        jump_image: QImage | None = None
        jump_painter: QPainter | None = None
        if has_any_jumps:
            jump_tile = _make_tile_image_and_painter(
                img_w, img_h, dpr, scale, bounds_mm, max_tile_dim=max_tile_dim
            )
            if jump_tile is None:
                stitch_painter.end()
                return None
            jump_image, jump_painter = jump_tile

        if show_underlay:
            paint_layer_pixel_underlay(stitch_painter, layer)

        if selected_partition_uuid is not None:
            self._composite_dimmed_layer_buckets(
                stitch_painter=stitch_painter,
                jump_painter=jump_painter,
                block_buckets=block_buckets,
                bounds_mm=bounds_mm,
                img_w=img_w,
                img_h=img_h,
                scale=scale,
                view_mode=view_mode,
                bg_color=bg_color,
                dpr=dpr,
            )

        for block, primary, _dimmed in block_buckets:
            stitch_rendering.draw_primitive_bucket(
                stitch_painter, primary, QColor(block.color_hex), bg_color, view_mode, scale
            )
            if jump_painter is not None:
                stitch_rendering.draw_dashed_jumps(
                    jump_painter, primary.intra_trim_jumps, scale, trimless=False
                )
                stitch_rendering.draw_dashed_jumps(
                    jump_painter, primary.intra_jumps, scale, trimless=True
                )

        stitch_painter.end()
        if jump_painter is not None:
            jump_painter.end()
        return stitch_image, jump_image

    def _paint_dimmed_pass(
        self,
        target_painter: QPainter,
        opacity: float,
        img_w: int,
        img_h: int,
        dpr: float,
        scale: float,
        bounds_mm: QRectF | None,
        draw_fn: Callable[[QPainter], None],
    ) -> None:
        scratch_tile = (
            _make_tile_image_and_painter(img_w, img_h, dpr, scale, bounds_mm)
            if bounds_mm is not None and img_w > 0 and img_h > 0
            else None
        )
        if scratch_tile is not None and bounds_mm is not None:
            scratch_img, scratch_painter = scratch_tile
            draw_fn(scratch_painter)
            scratch_painter.end()
            target_painter.save()
            target_painter.setOpacity(opacity)
            target_painter.drawImage(bounds_mm, scratch_img)
            target_painter.restore()
            return

        target_painter.save()
        target_painter.setOpacity(opacity)
        draw_fn(target_painter)
        target_painter.restore()

    def _composite_dimmed_layer_buckets(
        self,
        stitch_painter: QPainter,
        jump_painter: QPainter | None,
        block_buckets: list[
            tuple[ColorBlock, stitch_rendering.PrimitiveBucket, stitch_rendering.PrimitiveBucket]
        ],
        bounds_mm: QRectF,
        img_w: int,
        img_h: int,
        scale: float,
        view_mode: stitch_rendering.ViewMode,
        bg_color: QColor,
        dpr: float = 1.0,
    ) -> None:
        has_dimmed_stitches = any(
            dimmed.segments or dimmed.dot_points or dimmed.start_points or dimmed.trim_points
            for _blk, _pri, dimmed in block_buckets
        )
        if has_dimmed_stitches:

            def draw_dimmed_stitches(p: QPainter) -> None:
                for block, _pri, dimmed in block_buckets:
                    stitch_rendering.draw_primitive_bucket(
                        p, dimmed, QColor(block.color_hex), bg_color, view_mode, scale
                    )

            self._paint_dimmed_pass(
                stitch_painter,
                DIMMED_PARTITION_OPACITY,
                img_w,
                img_h,
                dpr,
                scale,
                bounds_mm,
                draw_dimmed_stitches,
            )

        has_dimmed_jumps = any(
            dimmed.intra_jumps or dimmed.intra_trim_jumps for _blk, _pri, dimmed in block_buckets
        )
        if has_dimmed_jumps and jump_painter is not None:

            def draw_dimmed_jumps(p: QPainter) -> None:
                for _block, _pri, dimmed in block_buckets:
                    stitch_rendering.draw_dashed_jumps(
                        p, dimmed.intra_trim_jumps, scale, trimless=False
                    )
                    stitch_rendering.draw_dashed_jumps(p, dimmed.intra_jumps, scale, trimless=True)

            self._paint_dimmed_pass(
                jump_painter,
                DIMMED_PARTITION_OPACITY,
                img_w,
                img_h,
                dpr,
                scale,
                bounds_mm,
                draw_dimmed_jumps,
            )

    def _draw_partial_buckets(
        self,
        target_painter: QPainter,
        layer: Layer,
        indexed_blocks: list[tuple[int, ColorBlock]],
        sliced_buckets: list[
            tuple[ColorBlock, stitch_rendering.PrimitiveBucket, stitch_rendering.PrimitiveBucket]
        ],
        view_mode: stitch_rendering.ViewMode,
        bg_color: QColor,
        scale: float,
        dpr: float,
        selected_partition_uuid: str | None,
        show_jumps: bool,
        show_pixel_underlay: bool,
        base_opacity: float,
    ) -> None:
        if show_pixel_underlay:
            paint_layer_pixel_underlay(target_painter, layer)

        if selected_partition_uuid is not None:
            has_dimmed = any(
                d.segments
                or d.dot_points
                or d.start_points
                or d.trim_points
                or d.intra_jumps
                or d.intra_trim_jumps
                for _b, _p, d in sliced_buckets
            )
            if has_dimmed:
                raw_bounds = compute_layer_world_bounds(
                    layer, [blk for _, blk in indexed_blocks], False
                )
                bounds_mm: QRectF | None = None
                img_w = 0
                img_h = 0
                if raw_bounds is not None:
                    pad_mm = max(2.0, 6.0 / scale)
                    bounds_mm, img_w, img_h = snap_bounds_to_scale(
                        raw_bounds[0],
                        raw_bounds[1],
                        raw_bounds[2],
                        raw_bounds[3],
                        scale * dpr,
                        pad_mm,
                    )

                def draw_partial_dimmed(p: QPainter) -> None:
                    for block, _pri, dimmed in sliced_buckets:
                        stitch_rendering.draw_primitive_bucket(
                            p, dimmed, QColor(block.color_hex), bg_color, view_mode, scale
                        )
                        if show_jumps:
                            stitch_rendering.draw_dashed_jumps(
                                p, dimmed.intra_trim_jumps, scale, trimless=False
                            )
                            stitch_rendering.draw_dashed_jumps(
                                p, dimmed.intra_jumps, scale, trimless=True
                            )

                self._paint_dimmed_pass(
                    target_painter,
                    base_opacity * DIMMED_PARTITION_OPACITY,
                    img_w,
                    img_h,
                    dpr,
                    scale,
                    bounds_mm,
                    draw_partial_dimmed,
                )

        for block, primary, _dimmed in sliced_buckets:
            stitch_rendering.draw_primitive_bucket(
                target_painter, primary, QColor(block.color_hex), bg_color, view_mode, scale
            )
            if show_jumps:
                stitch_rendering.draw_dashed_jumps(
                    target_painter, primary.intra_trim_jumps, scale, trimless=False
                )
                stitch_rendering.draw_dashed_jumps(
                    target_painter, primary.intra_jumps, scale, trimless=True
                )

    def _get_block_playback_steps(
        self,
        plan: StitchPlan | None,
        block_idx: int,
        block: ColorBlock,
        selected_partition_uuid: str | None,
    ) -> tuple[stitch_rendering.StitchPlaybackStep, ...]:
        plan_id = id(plan) if plan is not None else 0
        if plan_id != self._playback_steps_plan_id:
            self._playback_steps_cache.clear()
            self._playback_steps_plan_id = plan_id
        cache_key = (block_idx, selected_partition_uuid)
        steps = self._playback_steps_cache.get(cache_key)
        if steps is None:
            steps = stitch_rendering.build_block_playback_steps(block, selected_partition_uuid)
            self._playback_steps_cache[cache_key] = steps
        return steps

    def _collect_slice_buckets(
        self,
        plan: StitchPlan | None,
        indexed_blocks: list[tuple[int, ColorBlock]],
        start_stitch: int,
        end_stitch: int,
        selected_partition_uuid: str | None,
    ) -> tuple[
        list[tuple[ColorBlock, stitch_rendering.PrimitiveBucket, stitch_rendering.PrimitiveBucket]],
        set[int],
        tuple[float, float] | None,
        QColor | None,
    ]:
        if end_stitch <= start_stitch:
            return [], set(), None, None

        cursor = 0
        drawn_indices: set[int] = set()
        reticle_pt: tuple[float, float] | None = None
        reticle_color: QColor | None = None
        sliced_buckets: list[
            tuple[ColorBlock, stitch_rendering.PrimitiveBucket, stitch_rendering.PrimitiveBucket]
        ] = []

        for block_idx, block in indexed_blocks:
            blk_count = block.needle_stitch_count
            if blk_count <= 0:
                continue
            blk_end = cursor + blk_count
            if blk_end <= start_stitch:
                cursor = blk_end
                continue
            if cursor >= end_stitch:
                break

            local_start = max(0, start_stitch - cursor)
            local_end = min(blk_count, end_stitch - cursor)
            steps = self._get_block_playback_steps(plan, block_idx, block, selected_partition_uuid)
            primary, dimmed, last_pt = stitch_rendering.extract_steps_slice_buckets(
                steps, local_start, local_end
            )
            if local_end > local_start:
                drawn_indices.add(block_idx)
                sliced_buckets.append((block, primary, dimmed))
                if last_pt is not None:
                    reticle_pt = last_pt
                    reticle_color = QColor(block.color_hex)
            cursor = blk_end

        return sliced_buckets, drawn_indices, reticle_pt, reticle_color

    def _paint_bucket_deltas_to_buffer(
        self,
        buf: PartialLayerPlaybackBuffer,
        sliced_buckets: list[
            tuple[ColorBlock, stitch_rendering.PrimitiveBucket, stitch_rendering.PrimitiveBucket]
        ],
        view_mode: stitch_rendering.ViewMode,
        bg_color: QColor,
        scale: float,
    ) -> None:
        if not sliced_buckets:
            return

        has_primary_stitches = any(
            pri.segments or pri.dot_points or pri.start_points or pri.trim_points
            for _b, pri, _d in sliced_buckets
        )
        if has_primary_stitches:
            p = _open_tile_world_painter(buf.primary_image, scale, buf.bounds_mm)
            for block, pri, _dim in sliced_buckets:
                if pri.segments or pri.dot_points or pri.start_points or pri.trim_points:
                    stitch_rendering.draw_primitive_bucket(
                        p, pri, QColor(block.color_hex), bg_color, view_mode, scale
                    )
            p.end()

        has_dimmed_stitches = any(
            dim.segments or dim.dot_points or dim.start_points or dim.trim_points
            for _b, _p, dim in sliced_buckets
        )
        if has_dimmed_stitches:
            if buf.dimmed_image is None:
                buf.dimmed_image = _acquire_transparent_tile_image(
                    None, buf.img_w, buf.img_h, buf.dpr
                )
            if buf.dimmed_image is not None:
                p = _open_tile_world_painter(buf.dimmed_image, scale, buf.bounds_mm)
                for block, _pri, dim in sliced_buckets:
                    if dim.segments or dim.dot_points or dim.start_points or dim.trim_points:
                        stitch_rendering.draw_primitive_bucket(
                            p, dim, QColor(block.color_hex), bg_color, view_mode, scale
                        )
                p.end()

        has_pri_jumps = any(
            pri.intra_jumps or pri.intra_trim_jumps for _b, pri, _d in sliced_buckets
        )
        if has_pri_jumps:
            if buf.primary_jump_image is None:
                buf.primary_jump_image = _acquire_transparent_tile_image(
                    None, buf.img_w, buf.img_h, buf.dpr
                )
            if buf.primary_jump_image is not None:
                p = _open_tile_world_painter(buf.primary_jump_image, scale, buf.bounds_mm)
                for _block, pri, _dim in sliced_buckets:
                    stitch_rendering.draw_dashed_jumps(
                        p, pri.intra_trim_jumps, scale, trimless=False
                    )
                    stitch_rendering.draw_dashed_jumps(p, pri.intra_jumps, scale, trimless=True)
                p.end()

        has_dim_jumps = any(
            dim.intra_jumps or dim.intra_trim_jumps for _b, _p, dim in sliced_buckets
        )
        if has_dim_jumps:
            if buf.dimmed_jump_image is None:
                buf.dimmed_jump_image = _acquire_transparent_tile_image(
                    None, buf.img_w, buf.img_h, buf.dpr
                )
            if buf.dimmed_jump_image is not None:
                p = _open_tile_world_painter(buf.dimmed_jump_image, scale, buf.bounds_mm)
                for _block, _pri, dim in sliced_buckets:
                    stitch_rendering.draw_dashed_jumps(
                        p, dim.intra_trim_jumps, scale, trimless=False
                    )
                    stitch_rendering.draw_dashed_jumps(p, dim.intra_jumps, scale, trimless=True)
                p.end()

    def _blit_playback_buffer(
        self,
        painter: QPainter,
        layer: Layer,
        buf: PartialLayerPlaybackBuffer,
        layer_delta: QTransform | None,
        show_jumps: bool,
        show_underlay: bool,
        scale: float,
    ) -> None:
        if layer.opacity < 1.0 - 1e-6:
            composite = _acquire_transparent_tile_image(
                buf.composite_image, buf.img_w, buf.img_h, buf.dpr
            )
            if composite is not None:
                buf.composite_image = composite
                cp = _open_tile_world_painter(composite, scale, buf.bounds_mm)
                if show_underlay:
                    paint_layer_pixel_underlay(cp, layer)
                if buf.dimmed_image is not None:
                    cp.setOpacity(DIMMED_PARTITION_OPACITY)
                    cp.drawImage(buf.bounds_mm, buf.dimmed_image)
                    cp.setOpacity(1.0)
                cp.drawImage(buf.bounds_mm, buf.primary_image)
                if show_jumps:
                    if buf.dimmed_jump_image is not None:
                        cp.setOpacity(DIMMED_PARTITION_OPACITY)
                        cp.drawImage(buf.bounds_mm, buf.dimmed_jump_image)
                        cp.setOpacity(1.0)
                    if buf.primary_jump_image is not None:
                        cp.drawImage(buf.bounds_mm, buf.primary_jump_image)
                cp.end()
                painter.save()
                painter.setOpacity(layer.opacity)
                if layer_delta is not None:
                    painter.setTransform(layer_delta, True)
                painter.drawImage(buf.bounds_mm, composite)
                painter.restore()
                return

        painter.save()
        painter.setOpacity(layer.opacity)
        if layer_delta is not None:
            painter.setTransform(layer_delta, True)
        if show_underlay:
            paint_layer_pixel_underlay(painter, layer)
        if buf.dimmed_image is not None:
            painter.save()
            painter.setOpacity(layer.opacity * DIMMED_PARTITION_OPACITY)
            painter.drawImage(buf.bounds_mm, buf.dimmed_image)
            painter.restore()
        painter.drawImage(buf.bounds_mm, buf.primary_image)
        if show_jumps:
            if buf.dimmed_jump_image is not None:
                painter.save()
                painter.setOpacity(layer.opacity * DIMMED_PARTITION_OPACITY)
                painter.drawImage(buf.bounds_mm, buf.dimmed_jump_image)
                painter.restore()
            if buf.primary_jump_image is not None:
                painter.drawImage(buf.bounds_mm, buf.primary_jump_image)
        painter.restore()

    def _paint_partial_layer_blocks(
        self,
        painter: QPainter,
        layer: Layer,
        plan: StitchPlan | None,
        indexed_blocks: list[tuple[int, ColorBlock]],
        max_stitches: int,
        view_mode: stitch_rendering.ViewMode,
        bg_color: QColor,
        scale: float,
        selected_partition_uuid: str | None,
        layer_delta: QTransform | None,
        show_jumps: bool,
        show_underlay: bool,
    ) -> tuple[tuple[float, float] | None, QColor | None, set[int]]:
        raw_bounds = compute_layer_world_bounds(
            layer, [blk for _, blk in indexed_blocks], show_underlay
        )
        dpr = painter_device_pixel_ratio(painter)

        if raw_bounds is not None:
            pad_mm = max(2.0, 6.0 / scale)
            bounds_mm, img_w, img_h = snap_bounds_to_scale(
                raw_bounds[0],
                raw_bounds[1],
                raw_bounds[2],
                raw_bounds[3],
                scale * dpr,
                pad_mm,
            )
            if max(img_w, img_h) <= self._max_tile_dim_getter():
                block_hash = self._stitch_cache.get_layer_block_hash(layer, plan, False)
                buf_key = (
                    id(plan) if plan is not None else 0,
                    layer.uuid,
                    int(view_mode),
                    bg_color.name(),
                    round(scale, 6),
                    round(dpr, 4),
                    selected_partition_uuid,
                    block_hash,
                    img_w,
                    img_h,
                    (bounds_mm.x(), bounds_mm.y(), bounds_mm.width(), bounds_mm.height()),
                )
                existing = self._partial_playback_buffers.get(layer.uuid)
                if (
                    existing is not None
                    and existing.key == buf_key
                    and max_stitches >= existing.rendered_count
                ):
                    buf = existing
                    start_stitch = existing.rendered_count
                else:
                    old_pri = existing.primary_image if existing is not None else None
                    max_tile_dim = self._max_tile_dim_getter()
                    pri_img = _acquire_transparent_tile_image(
                        old_pri, img_w, img_h, dpr, max_tile_dim=max_tile_dim
                    )
                    if pri_img is not None:
                        old_dim = existing.dimmed_image if existing is not None else None
                        old_pj = existing.primary_jump_image if existing is not None else None
                        old_dj = existing.dimmed_jump_image if existing is not None else None
                        old_comp = existing.composite_image if existing is not None else None
                        buf = PartialLayerPlaybackBuffer(
                            key=buf_key,
                            img_w=img_w,
                            img_h=img_h,
                            dpr=dpr,
                            bounds_mm=bounds_mm,
                            primary_image=pri_img,
                            dimmed_image=(
                                _acquire_transparent_tile_image(
                                    old_dim, img_w, img_h, dpr, max_tile_dim=max_tile_dim
                                )
                                if old_dim is not None
                                else None
                            ),
                            primary_jump_image=(
                                _acquire_transparent_tile_image(
                                    old_pj, img_w, img_h, dpr, max_tile_dim=max_tile_dim
                                )
                                if old_pj is not None
                                else None
                            ),
                            dimmed_jump_image=(
                                _acquire_transparent_tile_image(
                                    old_dj, img_w, img_h, dpr, max_tile_dim=max_tile_dim
                                )
                                if old_dj is not None
                                else None
                            ),
                            composite_image=old_comp,
                        )
                        self._partial_playback_buffers[layer.uuid] = buf
                        start_stitch = 0
                    else:
                        buf = None  # type: ignore[assignment]
                        start_stitch = 0

                if buf is not None:
                    if max_stitches > start_stitch:
                        delta_buckets, delta_indices, delta_pt, delta_color = (
                            self._collect_slice_buckets(
                                plan,
                                indexed_blocks,
                                start_stitch,
                                max_stitches,
                                selected_partition_uuid,
                            )
                        )
                        self._paint_bucket_deltas_to_buffer(
                            buf, delta_buckets, view_mode, bg_color, scale
                        )
                        buf.rendered_count = max_stitches
                        buf.drawn_indices.update(delta_indices)
                        if delta_pt is not None and delta_color is not None:
                            buf.reticle_pt = delta_pt
                            buf.reticle_color = delta_color

                    self._blit_playback_buffer(
                        painter,
                        layer,
                        buf,
                        layer_delta,
                        show_jumps,
                        show_underlay,
                        scale,
                    )
                    return buf.reticle_pt, buf.reticle_color, set(buf.drawn_indices)

        sliced_buckets, drawn_indices, reticle_pt, reticle_color = self._collect_slice_buckets(
            plan, indexed_blocks, 0, max_stitches, selected_partition_uuid
        )
        painter.save()
        painter.setOpacity(layer.opacity)
        if layer_delta is not None:
            painter.setTransform(layer_delta, True)
        self._draw_partial_buckets(
            target_painter=painter,
            layer=layer,
            indexed_blocks=indexed_blocks,
            sliced_buckets=sliced_buckets,
            view_mode=view_mode,
            bg_color=bg_color,
            scale=scale,
            dpr=dpr,
            selected_partition_uuid=selected_partition_uuid,
            show_jumps=show_jumps,
            show_pixel_underlay=show_underlay,
            base_opacity=layer.opacity,
        )
        painter.restore()
        return reticle_pt, reticle_color, drawn_indices

    @staticmethod
    def _paint_underlay_with_transform(
        painter: QPainter,
        layer: Layer,
        delta_for_layer: QTransform | None,
    ) -> None:
        painter.save()
        painter.setOpacity(layer.opacity)
        if delta_for_layer is not None:
            painter.setTransform(delta_for_layer, True)
        paint_layer_pixel_underlay(painter, layer)
        painter.restore()

    def _paint_full_layer_stitches(
        self,
        painter: QPainter,
        state: State,
        layer: Layer,
        plan: StitchPlan | None,
        indexed_blocks: list[tuple[int, ColorBlock]],
        layer_blocks: list[ColorBlock],
        layer_total: int,
        view_mode: stitch_rendering.ViewMode,
        bg_color: QColor,
        scale: float,
        dpr: float,
        effective_partition_uuid: str | None,
        delta_for_layer: QTransform | None,
        show_jumps: bool,
        show_pixel_underlay: bool,
        is_interactive_zooming: bool,
        remaining: int | None,
        allow_async: bool = True,
    ) -> None:
        if plan is not None:
            entry: Tier2Entry | None = None
            using_nearest_preview = False
            if allow_async and is_interactive_zooming:
                zoom = float(state.zoom_factor)
                block_hash = self._stitch_cache.get_layer_block_hash(
                    layer, plan, show_pixel_underlay
                )
                exact_key = Tier2CacheKey(
                    layer.uuid,
                    int(view_mode),
                    bg_color.name(),
                    round(zoom, 6),
                    round(scale, 6),
                    round(dpr, 4),
                    show_pixel_underlay,
                    effective_partition_uuid,
                    block_hash,
                )
                entry = self._stitch_cache.get_tier2(exact_key)
                if entry is None:
                    entry = self._stitch_cache.find_nearest_tier2(
                        layer_uuid=layer.uuid,
                        view_mode=int(view_mode),
                        bg_color=bg_color.name(),
                        dpr=dpr,
                        show_underlay=show_pixel_underlay,
                        selected_partition_uuid=effective_partition_uuid,
                        block_hash=block_hash,
                        target_zoom=zoom,
                    )
                    using_nearest_preview = entry is not None

            if entry is None:
                entry = self.get_or_build_tier2_entry(
                    state=state,
                    layer=layer,
                    plan=plan,
                    layer_blocks=layer_blocks,
                    view_mode=view_mode,
                    bg_color=bg_color,
                    scale=scale,
                    selected_partition_uuid=effective_partition_uuid,
                    show_pixel_underlay=show_pixel_underlay,
                    dpr=dpr,
                )
            if entry is not None:
                painter.save()
                painter.setOpacity(layer.opacity)
                if using_nearest_preview:
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                if delta_for_layer is not None:
                    painter.setTransform(delta_for_layer, True)
                painter.drawImage(entry.bounds_mm, entry.stitch_image)
                if (
                    show_jumps
                    and entry.jump_image is not None
                    and (remaining is None or remaining > 0)
                ):
                    painter.drawImage(entry.bounds_mm, entry.jump_image)
                painter.restore()
                return
            if layer_total > 0:
                self._paint_partial_layer_blocks(
                    painter=painter,
                    layer=layer,
                    plan=plan,
                    indexed_blocks=indexed_blocks,
                    max_stitches=layer_total,
                    view_mode=view_mode,
                    bg_color=bg_color,
                    scale=scale,
                    selected_partition_uuid=effective_partition_uuid,
                    layer_delta=delta_for_layer,
                    show_jumps=show_jumps,
                    show_underlay=show_pixel_underlay,
                )
                return
            if show_pixel_underlay:
                self._paint_underlay_with_transform(painter, layer, delta_for_layer)

    def paint_stitch_view_layers(
        self,
        painter: QPainter,
        state: State,
        view_mode: stitch_rendering.ViewMode,
        bg_color: QColor,
        scale: float,
        selected_layer: Layer | None,
        sel_offset: QPointF | None,
        sel_pixel_size: object,
        sel_rotation: float | None,
        is_transform_active: bool,
        show_selected_partition: bool,
        show_jumps: bool,
        show_pixel_underlay: bool,
        is_interactive_zooming: bool,
        stitch_limit: int | None,
        show_reticle: bool,
        allow_async: bool,
    ) -> None:
        """Paints stitch-simulation layers via the two-tier cache and delta transforms."""
        plan = self._stitch_cache.request_plan(state, allow_async=allow_async)
        layer_delta: QTransform | None = None
        moving_layer_uuid: str | None = None
        if (
            selected_layer is not None
            and is_transform_active
            and sel_offset is not None
            and sel_pixel_size is not None
            and sel_rotation is not None
        ):
            moving_layer_uuid = selected_layer.uuid
            layer_delta = compute_transform_delta(
                selected_layer, sel_offset, sel_pixel_size, sel_rotation
            )

        blocks_by_layer: dict[str | None, list[tuple[int, ColorBlock]]] = {}
        if plan is not None:
            for block_idx, block in enumerate(plan.blocks):
                blocks_by_layer.setdefault(block.layer_uuid, []).append((block_idx, block))

        remaining = stitch_limit
        drawn_block_indices: set[int] = set()
        reticle_info: tuple[tuple[float, float], QColor, str | None] | None = None
        dpr = painter_device_pixel_ratio(painter)

        basting_indexed = blocks_by_layer.get(BASTING_BOX_LAYER_UUID, [])
        if basting_indexed and (remaining is None or remaining > 0):
            remaining, basting_reticle = self._paint_basting_blocks(
                painter=painter,
                indexed_blocks=basting_indexed,
                view_mode=view_mode,
                bg_color=bg_color,
                scale=scale,
                show_jumps=show_jumps,
                remaining=remaining,
                drawn_block_indices=drawn_block_indices,
            )
            if basting_reticle is not None:
                reticle_info = basting_reticle

        for layer in state.layers:
            if not layer.visible or layer.opacity <= 0.0:
                continue

            delta_for_layer = layer_delta if layer.uuid == moving_layer_uuid else None
            if (
                show_selected_partition
                and selected_layer is not None
                and layer.uuid == selected_layer.uuid
            ):
                effective_partition_uuid = layer.selected_partition_uuid
            else:
                effective_partition_uuid = None
            indexed_blocks = blocks_by_layer.get(layer.uuid, [])
            layer_blocks = [blk for _, blk in indexed_blocks]
            layer_total = sum(blk.needle_stitch_count for blk in layer_blocks)

            if remaining is not None and remaining <= 0:
                if show_pixel_underlay:
                    self._paint_underlay_with_transform(painter, layer, delta_for_layer)
                continue

            if remaining is None or remaining >= layer_total:
                self._paint_full_layer_stitches(
                    painter=painter,
                    state=state,
                    layer=layer,
                    plan=plan,
                    indexed_blocks=indexed_blocks,
                    layer_blocks=layer_blocks,
                    layer_total=layer_total,
                    view_mode=view_mode,
                    bg_color=bg_color,
                    scale=scale,
                    dpr=dpr,
                    effective_partition_uuid=effective_partition_uuid,
                    delta_for_layer=delta_for_layer,
                    show_jumps=show_jumps,
                    show_pixel_underlay=show_pixel_underlay,
                    is_interactive_zooming=is_interactive_zooming,
                    remaining=remaining,
                    allow_async=allow_async,
                )
                for idx, blk in indexed_blocks:
                    if blk.needle_stitch_count > 0:
                        drawn_block_indices.add(idx)
                if remaining is not None:
                    remaining -= layer_total
                    if indexed_blocks:
                        last_blk = indexed_blocks[-1][1]
                        _, last_pt = stitch_rendering.block_endpoints(last_blk)
                        if last_pt is not None:
                            reticle_info = (last_pt, QColor(last_blk.color_hex), layer.uuid)
                continue

            cut_pt, cut_color, partial_indices = self._paint_partial_layer_blocks(
                painter=painter,
                layer=layer,
                plan=plan,
                indexed_blocks=indexed_blocks,
                max_stitches=remaining,
                view_mode=view_mode,
                bg_color=bg_color,
                scale=scale,
                selected_partition_uuid=effective_partition_uuid,
                layer_delta=delta_for_layer,
                show_jumps=show_jumps,
                show_underlay=show_pixel_underlay,
            )
            drawn_block_indices.update(partial_indices)
            remaining = 0
            if cut_pt is not None and cut_color is not None:
                reticle_info = (cut_pt, cut_color, layer.uuid)

        if plan is not None and show_jumps and (stitch_limit is None or stitch_limit > 0):
            self._draw_interblock_jumps(
                painter=painter,
                plan=plan,
                drawn_block_indices=drawn_block_indices,
                moving_layer_uuid=moving_layer_uuid,
                layer_delta=layer_delta,
                scale=scale,
            )

        if (
            show_reticle
            and stitch_limit is not None
            and stitch_limit > 0
            and reticle_info is not None
        ):
            pt_mm, reticle_color, reticle_layer_uuid = reticle_info
            if reticle_layer_uuid == moving_layer_uuid and layer_delta is not None:
                mapped = layer_delta.map(QPointF(pt_mm[0], pt_mm[1]))
                pt_mm = (mapped.x(), mapped.y())
            draw_needle_reticle(painter, pt_mm, reticle_color, bg_color, scale)

    def _paint_basting_blocks(
        self,
        *,
        painter: QPainter,
        indexed_blocks: list[tuple[int, ColorBlock]],
        view_mode: stitch_rendering.ViewMode,
        bg_color: QColor,
        scale: float,
        show_jumps: bool,
        remaining: int | None,
        drawn_block_indices: set[int],
    ) -> tuple[int | None, tuple[tuple[float, float], QColor, str | None] | None]:
        """Paints document-level basting box blocks directly before design layers."""
        reticle_info: tuple[tuple[float, float], QColor, str | None] | None = None
        for idx, block in indexed_blocks:
            blk_total = block.needle_stitch_count
            if blk_total <= 0:
                continue
            if remaining is not None and remaining <= 0:
                break

            color = QColor(block.color_hex)
            limit = None if (remaining is None or remaining >= blk_total) else remaining
            primary, _dimmed, emitted, last_pt = stitch_rendering.extract_block_buckets(
                block,
                None,
                max_stitches=limit,
            )
            stitch_rendering.draw_primitive_bucket(
                painter, primary, color, bg_color, view_mode, scale
            )
            if show_jumps:
                stitch_rendering.draw_dashed_jumps(
                    painter, primary.intra_trim_jumps, scale, trimless=False
                )
                stitch_rendering.draw_dashed_jumps(
                    painter, primary.intra_jumps, scale, trimless=True
                )
            if emitted > 0:
                drawn_block_indices.add(idx)
            if remaining is not None:
                remaining = max(0, remaining - emitted)
                if last_pt is not None:
                    reticle_info = (last_pt, color, BASTING_BOX_LAYER_UUID)
        return remaining, reticle_info

    @staticmethod
    def _draw_interblock_jumps(
        painter: QPainter,
        plan: StitchPlan,
        drawn_block_indices: set[int],
        moving_layer_uuid: str | None,
        layer_delta: QTransform | None,
        scale: float,
    ) -> None:
        trim_jump_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
        trimless_jump_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for idx in range(1, len(plan.blocks)):
            if (idx - 1) not in drawn_block_indices or idx not in drawn_block_indices:
                continue
            prev_blk = plan.blocks[idx - 1]
            curr_blk = plan.blocks[idx]
            _, prev_end = stitch_rendering.block_endpoints(prev_blk)
            curr_start, _ = stitch_rendering.block_endpoints(curr_blk)
            if prev_end is None or curr_start is None:
                continue

            non_empty_runs = [run for run in curr_blk.runs if run.stitches]
            if not non_empty_runs:
                continue
            first_run = non_empty_runs[0]
            raw_dist = math.hypot(curr_start[0] - prev_end[0], curr_start[1] - prev_end[1])

            p1 = QPointF(prev_end[0], prev_end[1])
            p2 = QPointF(curr_start[0], curr_start[1])
            if prev_blk.layer_uuid == moving_layer_uuid and layer_delta is not None:
                p1 = layer_delta.map(p1)
            if curr_blk.layer_uuid == moving_layer_uuid and layer_delta is not None:
                p2 = layer_delta.map(p2)

            live_dist = math.hypot(p2.x() - p1.x(), p2.y() - p1.y())
            has_jump = (
                first_run.trim_before
                or first_run.stitches[0].command == StitchCommand.JUMP
                or prev_blk.layer_uuid != curr_blk.layer_uuid
                or raw_dist > 0.35
                or live_dist > 0.35
            )
            if has_jump:
                is_trimless = (
                    prev_blk.color_hex.lower() == curr_blk.color_hex.lower()
                    and not first_run.trim_before
                    and first_run.stitches[0].command == StitchCommand.JUMP
                    and live_dist <= min(prev_blk.jump_threshold_mm, curr_blk.jump_threshold_mm)
                )
                seg = ((p1.x(), p1.y()), (p2.x(), p2.y()))
                if is_trimless:
                    trimless_jump_segments.append(seg)
                else:
                    trim_jump_segments.append(seg)

        if trim_jump_segments or trimless_jump_segments:
            painter.save()
            if trim_jump_segments:
                stitch_rendering.draw_dashed_jumps(
                    painter, trim_jump_segments, scale, trimless=False
                )
            if trimless_jump_segments:
                stitch_rendering.draw_dashed_jumps(
                    painter, trimless_jump_segments, scale, trimless=True
                )
            painter.restore()
