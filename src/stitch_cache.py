# Pixem
# Copyright 2025 - Ricardo Quesada

"""Two-tier stitch plan and raster tile cache for machine embroidery preview.

Architecture:
    - **Tier 1 (Local Geometry):** Maps ``layer.uuid`` to ``(fingerprint, LocalLayerPlan)``.
      The fingerprint ignores ``position``, ``rotation``, and selection so moving
      or rotating a layer avoids re-digitization. Large layers exceeding
      ``ASYNC_PIXEL_THRESHOLD`` run off-thread using immutable pure-Python snapshots.
    - **Tier 2 (Raster Tiles):** Bounded LRU cache mapping a ``Tier2CacheKey``
      to pre-rendered ``QImage`` stitch and optional jump overlays snapped to
      device pixels.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import logging
import math
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple, Protocol, override

import shiboken6
from PySide6.QtCore import QObject, QRectF, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QImage

from embroidery import (
    ColorBlock,
    FillParams,
    LocalLayerPlan,
    PreFlightReport,
    StitchPlan,
    StitchPlanner,
    get_thread_matcher,
    resolve_thread_palette_id,
    run_preflight_checks,
)
from layer import EmbroideryParameters, Layer
from partition import Partition
from qt_gc_guard import acquire_main_thread_gc_guard, release_main_thread_gc_guard
from state_properties import StateProperties, StatePropertyFlags

if TYPE_CHECKING:
    from state import State

ASYNC_PIXEL_THRESHOLD = 2500
PREFLIGHT_DEBOUNCE_MS = 120
MAX_TIER2_CACHE_ENTRIES = 256
MAX_TIER2_CACHE_BYTES = 256 * 1024 * 1024

logger = logging.getLogger(__name__)


class _Hasher(Protocol):
    """Minimal incremental digest interface shared by hashlib objects."""

    def update(self, data: bytes) -> None: ...

    def digest(self) -> bytes: ...


def _safe_digitize_layer(
    planner: StitchPlanner,
    layer_obj: Layer | _LayerSnapshot,
    layer_uuid: str,
    cancel_event: threading.Event | None = None,
) -> LocalLayerPlan:
    """Digitizes one layer, returning an empty plan on unexpected failure."""
    try:
        return planner.digitize_local_layer(layer_obj, cancel_event=cancel_event)
    except Exception as exc:
        # Worker boundary catch so one malformed layer degrades to a warning instead of
        # crashing the thread pool or leaving the UI cache stuck in digitizing state.
        logger.exception("Failed to digitize layer %s", layer_uuid)
        return LocalLayerPlan(
            layer_uuid=layer_uuid,
            runs=[],
            warnings=(f"Digitization failed for layer {layer_uuid}: {exc}",),
        )


class Tier2CacheKey(NamedTuple):
    """Structured Tier-2 raster cache key matching canvas viewport and block state.

    Attributes:
        layer_uuid: Owning layer UUID.
        view_mode: Active canvas ``ViewMode`` integer value.
        bg_color: Background hex color string.
        zoom: Canvas zoom factor.
        scale: Effective device-pixel scale.
        dpr: Qt device pixel ratio.
        show_underlay: Whether translucent pixel underlay is drawn.
        selected_partition_uuid: Selected partition UUID, or None if unselected.
        block_hash: 32-char hex digest of block stitches and underlay transform.
    """

    layer_uuid: str
    view_mode: int
    bg_color: str
    zoom: float
    scale: float
    dpr: float
    show_underlay: bool
    selected_partition_uuid: str | None
    block_hash: str


@dataclass(frozen=True)
class Tier2Entry:
    """Cached rasterized stitch and optional jump images aligned to world-mm bounds.

    Attributes:
        stitch_image: Pre-rendered stitch raster surface.
        jump_image: Optional jump overlay raster surface, or None when omitted.
        bounds_mm: World-millimeter bounding rectangle covered by the images.
    """

    stitch_image: QImage
    jump_image: QImage | None
    bounds_mm: QRectF

    @property
    def size_bytes(self) -> int:
        """Total pixel byte footprint held by cached ``QImage`` surfaces."""
        return int(self.stitch_image.sizeInBytes()) + (
            int(self.jump_image.sizeInBytes()) if self.jump_image is not None else 0
        )


@dataclass(frozen=True)
class _PointSnapshot:
    x: float
    y: float


@dataclass(frozen=True)
class _RectSnapshot:
    x: int
    y: int


@dataclass(frozen=True)
class _PathSnapshot:
    path: tuple[_PointSnapshot, ...]


type _ShapeSnapshot = _RectSnapshot | _PathSnapshot


@dataclass(frozen=True)
class _PartitionSnapshot:
    color: str
    route: tuple[_ShapeSnapshot, ...]
    stop_after: bool = False


@dataclass(frozen=True)
class _LayerPropsSnapshot:
    position: tuple[float, float]
    rotation: int
    pixel_size: tuple[float, float]
    visible: bool
    opacity: float


@dataclass(frozen=True)
class _LayerSnapshot:
    """Immutable pure-Python snapshot safe to digitize on a worker thread."""

    uuid: str
    image_size_px: tuple[int, int]
    properties: _LayerPropsSnapshot
    embroidery_params: EmbroideryParameters
    partitions: dict[str, _PartitionSnapshot]


class _DigitizeWorkerSignals(QObject):
    """Qt signal carrier for background layer digitization runnables."""

    finished = Signal(int, object)
    exited = Signal(object)


class _DigitizeWorker(QRunnable):
    """Background worker computing Tier-1 LocalLayerPlans from immutable snapshots."""

    def __init__(
        self,
        generation_id: int,
        jobs: list[tuple[tuple, _LayerSnapshot]],
        planner: StitchPlanner,
        cancel_event: threading.Event,
    ):
        """Initializes the instance."""
        super().__init__()
        self.setAutoDelete(True)
        self._generation_id = generation_id
        self._jobs = jobs
        self._planner = planner
        self._cancel_event = cancel_event
        self.done_event = threading.Event()
        self.signals = _DigitizeWorkerSignals()

    @override
    def run(self) -> None:
        try:
            results: dict[str, tuple[tuple, LocalLayerPlan]] = {}
            for fingerprint, layer_snap in self._jobs:
                if self._cancel_event.is_set():
                    return
                local_plan = _safe_digitize_layer(
                    self._planner,
                    layer_snap,
                    layer_snap.uuid,
                    cancel_event=self._cancel_event,
                )
                results[layer_snap.uuid] = (fingerprint, local_plan)

            if self._cancel_event.is_set():
                return

            # Qt signal carrier may already be destroyed during tab or app shutdown.
            with contextlib.suppress(RuntimeError):
                self.signals.finished.emit(self._generation_id, results)
        finally:
            self.done_event.set()
            with contextlib.suppress(RuntimeError):
                self.signals.exited.emit(self)


class _PreflightWorkerSignals(QObject):
    """Qt signal carrier for background pre-flight check runnables."""

    finished = Signal(int, object, object)
    exited = Signal(object)


class _PreflightWorker(QRunnable):
    """Background worker computing ``PreFlightReport`` for a ``StitchPlan``."""

    def __init__(
        self,
        generation_id: int,
        plan: StitchPlan,
        cancel_event: threading.Event,
    ):
        """Initializes the instance."""
        super().__init__()
        self.setAutoDelete(True)
        self._generation_id = generation_id
        self._plan = plan
        self._cancel_event = cancel_event
        self.done_event = threading.Event()
        self.signals = _PreflightWorkerSignals()

    @override
    def run(self) -> None:
        try:
            if self._cancel_event.is_set():
                return
            report = run_preflight_checks(self._plan)
            if self._cancel_event.is_set():
                return
            # Qt signal carrier may already be destroyed during tab or app shutdown.
            with contextlib.suppress(RuntimeError):
                self.signals.finished.emit(self._generation_id, self._plan, report)
        except Exception:
            logger.exception("Failed to compute async pre-flight report")
        finally:
            self.done_event.set()
            with contextlib.suppress(RuntimeError):
                self.signals.exited.emit(self)


def _is_layer_active(layer: Layer) -> bool:
    return bool(layer.properties.visible and layer.properties.opacity > 0.0)


def _count_layer_pixels(layer: Layer) -> int:
    count = 0
    for partition in layer.partitions.values():
        for shape in getattr(partition, "route", ()) or ():
            if hasattr(shape, "x") and hasattr(shape, "y") and not hasattr(shape, "path"):
                count += 1
    return count


def _hash_partitions(partitions: Mapping[str, Partition | _PartitionSnapshot]) -> bytes:
    hasher = hashlib.blake2b(digest_size=16)
    for partition_uuid, partition in partitions.items():
        hasher.update(str(partition_uuid).encode("utf-8"))
        hasher.update(b"\x00")
        raw_color = getattr(partition, "color", "") or ""
        color_str = raw_color.name() if hasattr(raw_color, "name") else str(raw_color)
        hasher.update(color_str.encode("utf-8"))
        hasher.update(b"\x01" if bool(getattr(partition, "stop_after", False)) else b"\x00")
        for shape in getattr(partition, "route", ()) or ():
            if hasattr(shape, "path"):
                hasher.update(b"P")
                for pt in shape.path:
                    hasher.update(f"{float(pt.x):.6f},{float(pt.y):.6f};".encode("ascii"))
            elif hasattr(shape, "x") and hasattr(shape, "y"):
                hasher.update(f"R{int(shape.x)},{int(shape.y)};".encode("ascii"))
            else:
                hasher.update(repr(shape).encode("utf-8"))
        hasher.update(b"\x01")
    return hasher.digest()


def _compute_tier1_fingerprint(layer: Layer) -> tuple:
    """Computes a layer-local fingerprint invariant to position and rotation.

    Captures image dimensions, physical pixel size, fill parameters, and
    partition routes so interactive drags keep Tier 1 valid.
    """
    fill_params = FillParams.from_obj(layer.embroidery_params)
    tier1_params = (
        fill_params.pull_compensation_mm,
        fill_params.max_stitch_length_mm,
        fill_params.fill_method,
        fill_params.odd_pixel_angle_degrees,
        fill_params.even_pixel_angle_degrees,
        fill_params.fill_underlay,
        fill_params.row_spacing_mm,
        fill_params.cross_stitch_passes,
    )
    return (
        int(layer.image.width()),
        int(layer.image.height()),
        round(float(layer.properties.pixel_size[0]), 6),
        round(float(layer.properties.pixel_size[1]), 6),
        tier1_params,
        _hash_partitions(layer.partitions),
    )


def _snapshot_layer(layer: Layer) -> _LayerSnapshot:
    """Copies a live ``Layer`` into a thread-safe pure-Python snapshot on the GUI thread.

    Avoids touching Qt objects (``QImage``, ``QColor``, ``Layer``) from worker threads.
    """
    partitions_snap: dict[str, _PartitionSnapshot] = {}
    for partition_uuid, partition in layer.partitions.items():
        raw_color = getattr(partition, "color", "#000000") or "#000000"
        color_str = raw_color.name() if hasattr(raw_color, "name") else str(raw_color)
        route_snaps: list[_ShapeSnapshot] = []
        for shape in getattr(partition, "route", ()) or ():
            if hasattr(shape, "path"):
                pts = tuple(_PointSnapshot(float(pt.x), float(pt.y)) for pt in shape.path)
                route_snaps.append(_PathSnapshot(pts))
            elif hasattr(shape, "x") and hasattr(shape, "y"):
                route_snaps.append(_RectSnapshot(int(shape.x), int(shape.y)))
        partitions_snap[str(partition_uuid)] = _PartitionSnapshot(
            color=color_str,
            route=tuple(route_snaps),
            stop_after=bool(getattr(partition, "stop_after", False)),
        )

    props = layer.properties
    return _LayerSnapshot(
        uuid=str(layer.uuid),
        image_size_px=(int(layer.image.width()), int(layer.image.height())),
        properties=_LayerPropsSnapshot(
            position=(float(props.position[0]), float(props.position[1])),
            rotation=int(props.rotation),
            pixel_size=(float(props.pixel_size[0]), float(props.pixel_size[1])),
            visible=bool(props.visible),
            opacity=float(props.opacity),
        ),
        embroidery_params=copy.deepcopy(layer.embroidery_params),
        partitions=partitions_snap,
    )


def _feed_block_to_hasher(
    hasher: _Hasher,
    local_block_idx: int,
    block: ColorBlock,
) -> None:
    hasher.update(f"B{local_block_idx}:{block.color_hex}:{block.thread.hex_color};".encode())
    for run in block.runs:
        hasher.update(
            f"R{int(run.trim_before)}{int(run.is_underlay)}{run.partition_uuid or ''}:".encode()
        )
        for stitch in run.stitches:
            hasher.update(
                f"{stitch.x_mm:.4f},{stitch.y_mm:.4f},{int(stitch.command)};".encode("ascii")
            )


def compute_plan_layer_stitch_digests(plan: StitchPlan | None) -> dict[str, bytes]:
    """Computes per-layer BLAKE2b stitch geometry digests in a single O(S) pass.

    Args:
        plan: Assembled ``StitchPlan``, or None.

    Returns:
        Mapping of layer UUID to 16-byte BLAKE2b stitch digest (empty if
        ``plan`` is None).
    """
    if plan is None:
        return {}
    hashers: dict[str, _Hasher] = {}
    local_counts: dict[str, int] = {}
    for block in plan.blocks:
        layer_uuid = block.layer_uuid
        if not layer_uuid:
            continue
        local_idx = local_counts.get(layer_uuid, 0)
        local_counts[layer_uuid] = local_idx + 1
        hasher = hashers.get(layer_uuid)
        if hasher is None:
            hasher = hashlib.blake2b(digest_size=16)
            hashers[layer_uuid] = hasher
        _feed_block_to_hasher(hasher, local_idx, block)
    return {uid: h.digest() for uid, h in hashers.items()}


def compute_layer_block_hash(
    layer: Layer,
    plan: StitchPlan | None,
    show_pixel_underlay: bool,
    *,
    precomputed_stitch_digest: bytes | None = None,
) -> str:
    """Hash a layer's assembled stitch blocks and optional underlay metadata.

    Used inside Tier-2 cache keys to detect stitch geometry or underlay changes
    after Tier-2 world assembly completes.

    Args:
        layer: Target layer.
        plan: Assembled project ``StitchPlan``, or None.
        show_pixel_underlay: Whether the faint pixel underlay is enabled.
        precomputed_stitch_digest: Optional cached 16-byte layer stitch digest.

    Returns:
        32-character hexadecimal BLAKE2b digest.
    """
    if precomputed_stitch_digest is None:
        stitch_hasher = hashlib.blake2b(digest_size=16)
        has_blocks = False
        if plan is not None:
            local_idx = 0
            for block in plan.blocks:
                if block.layer_uuid != layer.uuid:
                    continue
                _feed_block_to_hasher(stitch_hasher, local_idx, block)
                local_idx += 1
                has_blocks = True
        stitch_digest = stitch_hasher.digest() if has_blocks else b""
    else:
        stitch_digest = precomputed_stitch_digest

    hasher = hashlib.blake2b(digest_size=16)
    hasher.update(stitch_digest)
    if show_pixel_underlay:
        props = layer.properties
        hasher.update(
            (
                f"U{props.opacity:.4f}:{int(layer.image.cacheKey())}:"
                f"{props.position[0]:.4f},{props.position[1]:.4f},{int(props.rotation)},"
                f"{props.pixel_size[0]:.4f},{props.pixel_size[1]:.4f}"
            ).encode("ascii")
        )
    return hasher.hexdigest()


class StitchPlanCache(QObject):
    """Coordinates Tier-1 local geometry caching, async digitization, and Tier-2 rasters.

    Tier 1 maps ``layer.uuid -> (tier1_fingerprint, LocalLayerPlan)`` so changing
    layer ``position`` or ``rotation`` never re-digitizes fill geometry.
    Tier 2 maps ``Tier2CacheKey`` tuples to pre-rasterized ``Tier2Entry`` tiles.
    """

    plan_updated = Signal(object)
    preflight_updated = Signal(object)
    digitization_started = Signal()
    digitization_finished = Signal()

    def __init__(
        self,
        state: State | None = None,
        parent: QObject | None = None,
        planner: StitchPlanner | None = None,
        async_pixel_threshold: int = ASYNC_PIXEL_THRESHOLD,
        thread_pool: QThreadPool | None = None,
        max_tier2_entries: int = MAX_TIER2_CACHE_ENTRIES,
        max_tier2_bytes: int = MAX_TIER2_CACHE_BYTES,
        preflight_debounce_ms: int = PREFLIGHT_DEBOUNCE_MS,
    ):
        """Initialize the two-tier stitch cache and optionally bind a ``State``.

        Args:
            state: Optional ``State`` whose signals invalidate cached tiers.
            parent: Optional Qt parent ``QObject``.
            planner: Optional custom ``StitchPlanner``.
            async_pixel_threshold: Dirty pixel count above which digitization
                runs asynchronously on ``thread_pool``.
            thread_pool: Optional ``QThreadPool`` override for testing.
            max_tier2_entries: Maximum LRU raster tiles kept in Tier 2.
            max_tier2_bytes: Maximum pixel byte footprint kept in Tier 2.
            preflight_debounce_ms: Debounce delay in milliseconds before running
                background pre-flight checks on edits.
        """
        super().__init__(parent)
        self._state: State | None = None
        self._uses_default_planner = planner is None
        self._planner: StitchPlanner = planner if planner is not None else StitchPlanner()
        self._async_pixel_threshold = int(async_pixel_threshold)
        self._thread_pool = thread_pool if thread_pool is not None else QThreadPool.globalInstance()
        self._max_tier2_entries = max(1, int(max_tier2_entries))
        self._max_tier2_bytes = max(1, int(max_tier2_bytes))
        self._preflight_debounce_ms = max(0, int(preflight_debounce_ms))

        self._tier1_cache: dict[str, tuple[tuple, LocalLayerPlan]] = {}
        self._tier2_cache: OrderedDict[tuple, Tier2Entry] = OrderedDict()
        self._tier2_total_bytes: int = 0
        self._tier2_by_layer_mode: dict[tuple[str, int], set[tuple]] = {}
        self._current_plan: StitchPlan | None = None
        self._plan_revision: int = 0
        self._cached_preflight_plan: StitchPlan | None = None
        self._cached_preflight_report: PreFlightReport | None = None
        self._layer_stitch_digests: dict[str, bytes] = {}
        self._last_world_fingerprint: tuple | None = None
        self._last_quick_header: tuple | None = None
        self._layer_world_sigs: dict[str, tuple] = {}
        self._plan_dirty: bool = True

        self._generation_id: int = 0
        self._active_cancel_event: threading.Event | None = None
        self._in_flight_jobs: dict[str, tuple] = {}
        self._active_workers: set[_DigitizeWorker] = set()
        self._is_digitizing: bool = False

        self._preflight_generation_id: int = 0
        self._preflight_cancel_event: threading.Event | None = None
        self._preflight_in_flight_plan: StitchPlan | None = None
        self._preflight_pending_plan: StitchPlan | None = None
        self._active_preflight_workers: set[_PreflightWorker] = set()
        self._preflight_debounce_timer = QTimer(self)
        self._preflight_debounce_timer.setSingleShot(True)
        self._preflight_debounce_timer.timeout.connect(self._launch_debounced_preflight)

        self._disposed: bool = False

        if state is not None:
            self.bind_state(state)

    @property
    def plan(self) -> StitchPlan | None:
        """Latest assembled ``StitchPlan``, or None before first sync."""
        return self._current_plan

    @property
    def plan_revision(self) -> int:
        """Monotonic counter incremented each time ``plan`` is replaced."""
        return self._plan_revision

    @property
    def planner(self) -> StitchPlanner:
        """Underlying ``StitchPlanner`` instance used for digitization."""
        return self._planner

    @property
    def is_digitizing(self) -> bool:
        """Whether a background Tier-1 digitization worker is currently active."""
        return self._is_digitizing

    @property
    def is_preflight_running(self) -> bool:
        """Whether an async pre-flight check is debouncing or running off-thread."""
        return self._preflight_in_flight_plan is not None or (
            shiboken6.isValid(self._preflight_debounce_timer)
            and self._preflight_debounce_timer.isActive()
        )

    @property
    def cached_preflight_report(self) -> PreFlightReport | None:
        """Already-computed ``PreFlightReport`` for ``plan``, or None if not ready."""
        plan = self._current_plan
        if self._cached_preflight_report is not None and self._cached_preflight_plan is plan:
            return self._cached_preflight_report
        return None

    @property
    def generation_id(self) -> int:
        """Monotonic worker generation counter used to discard stale results."""
        return self._generation_id

    @property
    def tier1_count(self) -> int:
        """Number of layers currently cached in Tier 1."""
        return len(self._tier1_cache)

    @property
    def tier2_count(self) -> int:
        """Number of raster tile entries currently cached in Tier 2."""
        return len(self._tier2_cache)

    def bind_state(self, state: State | None) -> None:
        """Bind cache invalidation hooks to a State instance.

        Args:
            state: Project ``State`` to observe, or ``None`` to unbind the
                current state and clear all cached plans and tiles.
        """
        if self._disposed:
            return
        if state is not None and not shiboken6.isValid(state):
            return
        if state is self._state:
            return
        was_digitizing = self._cancel_active_worker(reset_digitizing=True, emit_signal=False)
        self._cancel_active_preflight()
        self._unbind_state_signals()
        self._generation_id += 1
        self._tier1_cache.clear()
        self._clear_tier2_storage()
        self._current_plan = None
        self._plan_revision += 1
        self._cached_preflight_plan = None
        self._cached_preflight_report = None
        self._layer_stitch_digests.clear()
        self._last_world_fingerprint = None
        self._last_quick_header = None
        self._layer_world_sigs.clear()
        self._plan_dirty = True

        self._state = state
        if state is not None:
            self._sync_planner_palette(state.properties.embroidery_thread_palette)
            self._sync_layer_world_sigs(state)
            state.layer_added.connect(self._on_layer_changed)
            state.layer_removed.connect(self._on_layer_removed)
            state.layer_property_changed.connect(self._on_layer_property_changed)
            state.layer_pixels_changed.connect(self._on_layer_changed)
            state.layer_embroidery_params_changed.connect(self._on_layer_changed)
            state.partition_route_updated.connect(self._on_partition_changed)
            state.layer_partitions_changed.connect(self._on_layer_changed)
            state.layers_reordered.connect(self._on_layers_reordered)
            state.state_property_changed.connect(self._on_state_property_changed)

        if was_digitizing and not self._disposed and shiboken6.isValid(self):
            self.digitization_finished.emit()

    def unbind_state(self) -> None:
        """Cancel any active worker and disconnect signal handlers from the bound State."""
        was_digitizing = self._cancel_active_worker(reset_digitizing=True, emit_signal=False)
        self._cancel_active_preflight()
        self._unbind_state_signals()
        if was_digitizing and not self._disposed and shiboken6.isValid(self):
            self.digitization_finished.emit()

    def _unbind_state_signals(self) -> None:
        state = self._state
        self._state = None
        if state is None or not shiboken6.isValid(self) or not shiboken6.isValid(state):
            return

        signal_slots = (
            (state.layer_added, self._on_layer_changed),
            (state.layer_removed, self._on_layer_removed),
            (state.layer_property_changed, self._on_layer_property_changed),
            (state.layer_pixels_changed, self._on_layer_changed),
            (state.layer_embroidery_params_changed, self._on_layer_changed),
            (state.partition_route_updated, self._on_partition_changed),
            (state.layer_partitions_changed, self._on_layer_changed),
            (state.layers_reordered, self._on_layers_reordered),
            (state.state_property_changed, self._on_state_property_changed),
        )
        for sig, slot in signal_slots:
            with contextlib.suppress(RuntimeError, TypeError, SystemError):
                sig.disconnect(slot)

    def cleanup(self) -> None:
        """Cancel pending workers and release cached resources safely upon close."""
        if not shiboken6.isValid(self):
            return
        self._disposed = True
        self._generation_id += 1
        self._preflight_generation_id += 1
        self._cancel_active_worker(reset_digitizing=True, emit_signal=False)
        self._cancel_active_preflight()
        pending_workers = list(self._active_workers)
        for worker in pending_workers:
            worker.done_event.wait(timeout=2.0)
        for worker in pending_workers:
            if worker in self._active_workers and worker.done_event.is_set():
                self._active_workers.discard(worker)
                release_main_thread_gc_guard()
        pending_preflight_workers = list(self._active_preflight_workers)
        for preflight_worker in pending_preflight_workers:
            preflight_worker.done_event.wait(timeout=2.0)
        for preflight_worker in pending_preflight_workers:
            if (
                preflight_worker in self._active_preflight_workers
                and preflight_worker.done_event.is_set()
            ):
                self._active_preflight_workers.discard(preflight_worker)
                release_main_thread_gc_guard()
        self.unbind_state()
        self._tier1_cache.clear()
        self._clear_tier2_storage()
        self._current_plan = None
        self._plan_revision += 1
        self._cached_preflight_plan = None
        self._cached_preflight_report = None
        self._layer_stitch_digests.clear()
        self._last_world_fingerprint = None
        self._last_quick_header = None
        self._layer_world_sigs.clear()
        self._plan_dirty = True
        self._is_digitizing = False

    @property
    def preflight_report(self) -> PreFlightReport:
        """Cached ``PreFlightReport`` for the current ``StitchPlan`` (computed lazily)."""
        plan = self._current_plan
        if self._cached_preflight_report is not None and self._cached_preflight_plan is plan:
            return self._cached_preflight_report
        self._cancel_active_preflight()
        report = run_preflight_checks(plan)
        self._cached_preflight_plan = plan
        self._cached_preflight_report = report
        if not self._disposed and shiboken6.isValid(self):
            self.preflight_updated.emit(report)
        return report

    def request_preflight_async(self, *, debounce_ms: int | None = None) -> PreFlightReport | None:
        """Returns cached pre-flight report or schedules background computation.

        Args:
            debounce_ms: Optional override for the debounce delay in milliseconds
                before dispatching to ``QThreadPool`` (defaults to the cache's
                configured ``preflight_debounce_ms``). Pass ``0`` to dispatch
                immediately without timer coalescing.

        Returns:
            Cached ``PreFlightReport`` if already computed for the current plan,
            or ``None`` while background computation is pending or no plan exists.
        """
        if self._disposed or not shiboken6.isValid(self):
            return None
        plan = self._current_plan
        if plan is None:
            self._cancel_active_preflight()
            return None
        if self._cached_preflight_report is not None and self._cached_preflight_plan is plan:
            return self._cached_preflight_report
        if self._preflight_in_flight_plan is plan:
            return None

        effective_delay = (
            self._preflight_debounce_ms if debounce_ms is None else max(0, int(debounce_ms))
        )
        if effective_delay > 0:
            if (
                self._preflight_pending_plan is plan
                and shiboken6.isValid(self._preflight_debounce_timer)
                and self._preflight_debounce_timer.isActive()
            ):
                return None
            self._cancel_active_preflight()
            self._preflight_pending_plan = plan
            self._preflight_debounce_timer.start(effective_delay)
            return None

        self._start_preflight_worker(plan)
        return None

    def _cancel_active_preflight(self) -> None:
        if shiboken6.isValid(self._preflight_debounce_timer):
            self._preflight_debounce_timer.stop()
        self._preflight_pending_plan = None
        had_active = (
            self._preflight_cancel_event is not None or self._preflight_in_flight_plan is not None
        )
        if self._preflight_cancel_event is not None:
            self._preflight_cancel_event.set()
            self._preflight_cancel_event = None
        self._preflight_in_flight_plan = None
        if had_active:
            self._preflight_generation_id += 1

    @Slot()
    def _launch_debounced_preflight(self) -> None:
        if self._disposed or not shiboken6.isValid(self):
            return
        plan = self._preflight_pending_plan
        self._preflight_pending_plan = None
        if plan is None or plan is not self._current_plan:
            return
        if self._cached_preflight_report is not None and self._cached_preflight_plan is plan:
            return
        self._start_preflight_worker(plan)

    def _start_preflight_worker(self, plan: StitchPlan) -> None:
        """Enqueues a generation-tagged background pre-flight check runnable."""
        self._cancel_active_preflight()
        self._preflight_generation_id += 1
        generation_id = self._preflight_generation_id
        cancel_event = threading.Event()
        self._preflight_cancel_event = cancel_event
        self._preflight_in_flight_plan = plan

        worker = _PreflightWorker(
            generation_id=generation_id,
            plan=plan,
            cancel_event=cancel_event,
        )
        worker.signals.finished.connect(
            self._on_preflight_worker_finished, Qt.ConnectionType.QueuedConnection
        )
        worker.signals.exited.connect(
            self._on_preflight_worker_exited, Qt.ConnectionType.QueuedConnection
        )
        self._active_preflight_workers.add(worker)
        acquire_main_thread_gc_guard()
        try:
            self._thread_pool.start(worker)
        except Exception:
            if worker in self._active_preflight_workers:
                self._active_preflight_workers.discard(worker)
                release_main_thread_gc_guard()
            self._preflight_cancel_event = None
            self._preflight_in_flight_plan = None
            raise

    @Slot(object)
    def _on_preflight_worker_exited(self, worker: object) -> None:
        """Drop pre-flight worker reference on the main thread and release GC guard."""
        if worker in self._active_preflight_workers:
            self._active_preflight_workers.discard(worker)  # type: ignore[arg-type]
            release_main_thread_gc_guard()

    @Slot(int, object, object)
    def _on_preflight_worker_finished(
        self,
        generation_id: int,
        plan: object,
        report: object,
    ) -> None:
        """Commits async pre-flight report if generation and active plan still match."""
        if (
            self._disposed
            or generation_id != self._preflight_generation_id
            or plan is not self._current_plan
            or not isinstance(report, PreFlightReport)
        ):
            return
        self._preflight_cancel_event = None
        self._preflight_in_flight_plan = None
        self._cached_preflight_plan = self._current_plan
        self._cached_preflight_report = report
        if not self._disposed and shiboken6.isValid(self):
            self.preflight_updated.emit(report)

    def get_layer_block_hash(
        self,
        layer: Layer,
        plan: StitchPlan | None,
        show_pixel_underlay: bool,
    ) -> str:
        """Return O(1) Tier-2 block hash using cached plan digests when available.

        Args:
            layer: Target layer whose cache digest is requested.
            plan: Current ``StitchPlan`` supplying cached stitch digests, or
                ``None`` to omit stitch digest contributions.
            show_pixel_underlay: Whether pixel underlay is rendered behind stitches.
        """
        precomputed = (
            self._layer_stitch_digests.get(layer.uuid, b"")
            if plan is not None and plan is self._current_plan
            else None
        )
        return compute_layer_block_hash(
            layer,
            plan,
            show_pixel_underlay,
            precomputed_stitch_digest=precomputed,
        )

    def get_tier2(self, key: tuple) -> Tier2Entry | None:
        """Return a cached Tier-2 raster entry and mark it recently used.

        Args:
            key: Tier-2 raster cache lookup key.

        Returns:
            Cached ``Tier2Entry``, or ``None`` on a cache miss or when disposed.
        """
        if self._disposed:
            return None
        entry = self._tier2_cache.get(key)
        if entry is None:
            return None
        self._tier2_cache.move_to_end(key)
        return entry

    def find_nearest_tier2(
        self,
        *,
        layer_uuid: str,
        view_mode: int,
        bg_color: str,
        dpr: float,
        show_underlay: bool,
        selected_partition_uuid: str | None,
        block_hash: str,
        target_zoom: float,
    ) -> Tier2Entry | None:
        """Return the closest cached Tier-2 raster tile for smooth interactive zooming.

        Matches layer identity, view mode, background, DPR, underlay, selection,
        and stitch digest without mutating LRU order or allocating new tiles.

        Args:
            layer_uuid: Owning layer UUID.
            view_mode: Active canvas ``ViewMode`` integer value.
            bg_color: Background hex color string.
            dpr: Qt device pixel ratio.
            show_underlay: Whether translucent pixel underlay is drawn.
            selected_partition_uuid: Selected partition UUID, or None if unselected.
            block_hash: 32-char hex digest of block stitches and underlay transform.
            target_zoom: Desired canvas zoom factor.

        Returns:
            Closest matching ``Tier2Entry``, or ``None`` if none exists or disposed.
        """
        if self._disposed or not math.isfinite(target_zoom) or target_zoom <= 0.0:
            return None

        target_dpr = round(dpr, 4)
        best_score: tuple[float, int] | None = None
        best_entry: Tier2Entry | None = None
        bucket_keys = self._tier2_by_layer_mode.get((layer_uuid, int(view_mode)))
        if not bucket_keys:
            return None

        for key in bucket_keys:
            if not isinstance(key, Tier2CacheKey):
                continue
            entry = self._tier2_cache.get(key)
            if entry is None:
                continue
            if (
                key.bg_color != bg_color
                or key.dpr != target_dpr
                or key.show_underlay != show_underlay
                or key.selected_partition_uuid != selected_partition_uuid
                or key.block_hash != block_hash
            ):
                continue
            if not math.isfinite(key.zoom) or key.zoom <= 0.0:
                continue

            # Prefer minimal log-scale distance; break ties in favor of
            # downscaling (>= target_zoom).
            log_dist = abs(math.log(key.zoom / target_zoom))
            upscale_penalty = 0 if key.zoom >= target_zoom else 1
            score = (log_dist, upscale_penalty)
            if best_score is None or score < best_score:
                best_score = score
                best_entry = entry

        return best_entry

    @staticmethod
    def _tier2_bucket_key(key: tuple) -> tuple[str, int]:
        if isinstance(key, Tier2CacheKey):
            return (key.layer_uuid, int(key.view_mode))
        return (str(key[0]), int(key[1]))

    def _clear_tier2_storage(self) -> None:
        self._tier2_cache.clear()
        self._tier2_total_bytes = 0
        self._tier2_by_layer_mode.clear()

    def _remove_tier2_key(self, key: tuple) -> None:
        removed = self._tier2_cache.pop(key, None)
        if removed is None:
            return
        self._tier2_total_bytes = max(0, self._tier2_total_bytes - removed.size_bytes)
        bucket_id = self._tier2_bucket_key(key)
        bucket = self._tier2_by_layer_mode.get(bucket_id)
        if bucket is not None:
            bucket.discard(key)
            if not bucket:
                self._tier2_by_layer_mode.pop(bucket_id, None)

    def put_tier2(self, key: tuple, entry: Tier2Entry) -> None:
        """Insert a Tier-2 raster entry with count- and byte-bounded LRU eviction."""
        if self._disposed:
            return
        existing = self._tier2_cache.get(key)
        if existing is not None:
            self._tier2_total_bytes = max(0, self._tier2_total_bytes - existing.size_bytes)
        self._tier2_cache[key] = entry
        self._tier2_total_bytes += entry.size_bytes
        self._tier2_cache.move_to_end(key)
        bucket_id = self._tier2_bucket_key(key)
        self._tier2_by_layer_mode.setdefault(bucket_id, set()).add(key)

        while self._tier2_cache and (
            len(self._tier2_cache) > self._max_tier2_entries
            or (len(self._tier2_cache) > 1 and self._tier2_total_bytes > self._max_tier2_bytes)
        ):
            evicted_key, evicted_entry = self._tier2_cache.popitem(last=False)
            self._tier2_total_bytes = max(0, self._tier2_total_bytes - evicted_entry.size_bytes)
            evicted_bucket_id = self._tier2_bucket_key(evicted_key)
            evicted_bucket = self._tier2_by_layer_mode.get(evicted_bucket_id)
            if evicted_bucket is not None:
                evicted_bucket.discard(evicted_key)
                if not evicted_bucket:
                    self._tier2_by_layer_mode.pop(evicted_bucket_id, None)

    def invalidate_tier2(self, layer_uuid: str | None = None) -> None:
        """Invalidate either a specific layer's Tier-2 entries or all Tier-2 entries.

        Args:
            layer_uuid: Layer UUID whose entries should be evicted, or ``None``
                to clear all Tier-2 entries.
        """
        if layer_uuid is None:
            self._clear_tier2_storage()
            return
        stale_keys = [
            key
            for (uid, _mode), bucket in list(self._tier2_by_layer_mode.items())
            if uid == layer_uuid
            for key in bucket
        ]
        for key in stale_keys:
            self._remove_tier2_key(key)

    @staticmethod
    def _layer_world_signature(layer: Layer) -> tuple:
        props = layer.properties
        return (
            bool(props.visible),
            props.opacity > 0.0,
            round(float(props.position[0]), 6),
            round(float(props.position[1]), 6),
            int(props.rotation),
            round(float(props.pixel_size[0]), 6),
            round(float(props.pixel_size[1]), 6),
        )

    def _sync_planner_palette(self, palette_id: str) -> None:
        """Synchronizes the default planner's ``ThreadMatcher`` with ``palette_id``."""
        if not self._uses_default_planner:
            return
        resolved = resolve_thread_palette_id(palette_id)
        self._planner.set_thread_matcher(get_thread_matcher(resolved))

    def _compute_quick_header(self, state: State) -> tuple:
        """Returns an O(layers) header avoiding partition BLAKE2b hashing on clean reads."""
        hoop = (round(float(state.hoop_size[0]), 6), round(float(state.hoop_size[1]), 6))
        palette_id = resolve_thread_palette_id(state.properties.embroidery_thread_palette)
        basting = state.basting_box_config
        basting_sig = (
            basting.enabled,
            round(basting.margin_mm, 4),
            round(basting.stitch_length_mm, 4),
            basting.color_hex,
            bool(state.remove_overlaps),
            round(float(state.remove_overlaps_bleed_mm), 4),
        )
        entries = []
        for layer in state.layers:
            props = layer.properties
            ep = layer.embroidery_params
            ep_tuple = (
                ep.pull_compensation_mm,
                ep.max_stitch_length_mm,
                ep.fill_method,
                ep.odd_pixel_angle_degrees,
                ep.even_pixel_angle_degrees,
                ep.min_jump_stitch_length_mm,
                ep.fill_underlay,
                ep.row_spacing_mm,
                ep.cross_stitch_passes,
            )
            route_len_sum = sum(len(part.route) for part in layer.partitions.values())
            stop_flags = tuple(
                bool(getattr(part, "stop_after", False)) for part in layer.partitions.values()
            )
            entries.append(
                (
                    layer.uuid,
                    bool(props.visible),
                    props.opacity > 0.0,
                    round(float(props.position[0]), 6),
                    round(float(props.position[1]), 6),
                    int(props.rotation),
                    round(float(props.pixel_size[0]), 6),
                    round(float(props.pixel_size[1]), 6),
                    ep_tuple,
                    id(layer.partitions),
                    len(layer.partitions),
                    route_len_sum,
                    stop_flags,
                    int(layer.image.cacheKey()),
                )
            )
        return (hoop, palette_id, basting_sig, tuple(entries))

    def request_plan(self, state: State | None, allow_async: bool = True) -> StitchPlan | None:
        """Return the current ``StitchPlan``, computing dirty layers sync or async.

        Args:
            state: Active project ``State``, or ``None`` to return an empty
                ``StitchPlan`` immediately.
            allow_async: When True and dirty pixels exceed ``async_pixel_threshold``,
                start a background worker and return the previous plan immediately.

        Returns:
            Current or refreshed ``StitchPlan``, or None if disposed or invalid.
        """
        if state is None or self._disposed or not shiboken6.isValid(state):
            return None
        if self._state is not state:
            self.bind_state(state)
        elif not self._plan_dirty and not self._is_digitizing and self._current_plan is not None:
            quick_header = self._compute_quick_header(state)
            if quick_header == self._last_quick_header:
                return self._current_plan
        return self._sync_plan_internal(state, allow_async=allow_async, emit_signal=True)

    def ensure_up_to_date(self, state: State | None) -> StitchPlan:
        """Cancel pending workers, flush all dirty layers, and return the latest plan.

        Used before synchronous export, stitch playback activation, and headless
        MCP render or summary requests.

        Args:
            state: Active project ``State``, or ``None`` to return an empty
                ``StitchPlan`` immediately.

        Returns:
            Up-to-date ``StitchPlan`` reflecting all current layers.
        """
        if self._disposed or state is None or not shiboken6.isValid(state):
            hoop_mm = (
                (float(state.hoop_size[0]) * 25.4, float(state.hoop_size[1]) * 25.4)
                if state is not None and shiboken6.isValid(state)
                else (100.0, 100.0)
            )
            return StitchPlan(hoop_size_mm=hoop_mm)
        if self._state is not state:
            self.bind_state(state)
        was_digitizing = self._cancel_active_worker(reset_digitizing=True, emit_signal=False)
        self._generation_id += 1
        plan = self._sync_plan_internal(state, allow_async=False, emit_signal=True)
        if (
            was_digitizing
            and not self._is_digitizing
            and not self._disposed
            and shiboken6.isValid(self)
        ):
            self.digitization_finished.emit()
        return plan

    def _cancel_active_worker(
        self,
        reset_digitizing: bool = True,
        emit_signal: bool = True,
    ) -> bool:
        had_active = self._active_cancel_event is not None or bool(self._in_flight_jobs)
        if self._active_cancel_event is not None:
            self._active_cancel_event.set()
            self._active_cancel_event = None
        self._in_flight_jobs = {}
        if had_active:
            self._generation_id += 1

        was_digitizing = self._is_digitizing
        if reset_digitizing:
            self._is_digitizing = False
            if was_digitizing and emit_signal and not self._disposed and shiboken6.isValid(self):
                self.digitization_finished.emit()
        return was_digitizing

    def _compute_world_fingerprint(
        self,
        state: State,
        active_fps: dict[str, tuple],
    ) -> tuple:
        layer_entries = []
        for layer in state.layers:
            props = layer.properties
            layer_entries.append(
                (
                    layer.uuid,
                    bool(props.visible),
                    round(float(props.opacity), 6),
                    round(float(props.position[0]), 6),
                    round(float(props.position[1]), 6),
                    int(props.rotation),
                    round(float(layer.embroidery_params.min_jump_stitch_length_mm), 6),
                    active_fps.get(layer.uuid),
                )
            )
        basting = state.basting_box_config
        return (
            round(float(state.hoop_size[0]), 6),
            round(float(state.hoop_size[1]), 6),
            resolve_thread_palette_id(state.properties.embroidery_thread_palette),
            (
                basting.enabled,
                round(basting.margin_mm, 4),
                round(basting.stitch_length_mm, 4),
                basting.color_hex,
                bool(state.remove_overlaps),
                round(float(state.remove_overlaps_bleed_mm), 4),
            ),
            tuple(layer_entries),
        )

    def _prune_removed_layers(self, state: State) -> None:
        live_uuids = {layer.uuid for layer in state.layers}
        for cached_uuid in list(self._tier1_cache):
            if cached_uuid not in live_uuids:
                self._tier1_cache.pop(cached_uuid, None)
                self.invalidate_tier2(cached_uuid)

    def _prune_stale_block_tier2(self, state: State, plan: StitchPlan) -> None:
        if not self._tier2_cache:
            return
        valid_hashes = {
            layer.uuid: (
                self.get_layer_block_hash(layer, plan, False),
                self.get_layer_block_hash(layer, plan, True),
            )
            for layer in state.layers
        }
        stale_keys = []
        for key in self._tier2_cache:
            if isinstance(key, Tier2CacheKey):
                layer_uuid = key.layer_uuid
                show_underlay = key.show_underlay
                block_hash = key.block_hash
            else:
                layer_uuid = key[0]
                show_underlay = bool(key[6])
                block_hash = key[8]
            hashes = valid_hashes.get(layer_uuid)
            if hashes is None or block_hash != hashes[1 if show_underlay else 0]:
                stale_keys.append(key)
        for key in stale_keys:
            self._remove_tier2_key(key)

    def _collect_dirty_layers(
        self, state: State
    ) -> tuple[dict[str, tuple], list[tuple[Layer, tuple]], int]:
        """Collects active layer fingerprints and layers missing from Tier 1."""
        active_fps: dict[str, tuple] = {}
        dirty_layers: list[tuple[Layer, tuple]] = []
        dirty_pixel_count = 0

        for layer in state.layers:
            if not _is_layer_active(layer):
                continue
            fp = _compute_tier1_fingerprint(layer)
            active_fps[layer.uuid] = fp
            cached = self._tier1_cache.get(layer.uuid)
            if cached is None or cached[0] != fp:
                dirty_layers.append((layer, fp))
                dirty_pixel_count += _count_layer_pixels(layer)
        return active_fps, dirty_layers, dirty_pixel_count

    def _sync_plan_internal(
        self,
        state: State,
        allow_async: bool,
        emit_signal: bool,
    ) -> StitchPlan:
        self._prune_removed_layers(state)
        active_fps, dirty_layers, dirty_pixel_count = self._collect_dirty_layers(state)

        if dirty_layers and allow_async and dirty_pixel_count > self._async_pixel_threshold:
            dirty_fp_map = {layer.uuid: fp for layer, fp in dirty_layers}
            if not (self._is_digitizing and self._in_flight_jobs == dirty_fp_map):
                self._start_async_digitization(dirty_layers, dirty_fp_map)
            if self._current_plan is not None:
                return self._current_plan
            return StitchPlan(
                hoop_size_mm=(
                    float(state.hoop_size[0]) * 25.4,
                    float(state.hoop_size[1]) * 25.4,
                )
            )

        was_digitizing = self._cancel_active_worker(reset_digitizing=True, emit_signal=False)
        for layer, fp in dirty_layers:
            local_plan = _safe_digitize_layer(self._planner, layer, layer.uuid)
            self._tier1_cache[layer.uuid] = (fp, local_plan)

        world_fp = self._compute_world_fingerprint(state, active_fps)
        if self._current_plan is not None and world_fp == self._last_world_fingerprint:
            self._plan_dirty = False
            self._last_quick_header = self._compute_quick_header(state)
            self._sync_layer_world_sigs(state)
            if (
                was_digitizing
                and not self._is_digitizing
                and emit_signal
                and not self._disposed
                and shiboken6.isValid(self)
            ):
                self.digitization_finished.emit()
            return self._current_plan

        return self._assemble_and_emit_plan(state, world_fp, was_digitizing, emit_signal)

    def _assemble_and_emit_plan(
        self,
        state: State,
        world_fp: tuple,
        was_digitizing: bool,
        emit_signal: bool,
    ) -> StitchPlan:
        """Assembles Tier-2 plan, updates cache state, and emits signals."""
        self._sync_planner_palette(state.properties.embroidery_thread_palette)
        local_plans = {layer_uuid: entry[1] for layer_uuid, entry in self._tier1_cache.items()}
        plan = self._planner.assemble_project(
            layers=state.layers,
            local_plans=local_plans,
            hoop_size_inches=state.hoop_size,
            basting_box=state.basting_box_config,
            remove_overlaps=state.remove_overlaps,
            remove_overlaps_bleed_mm=state.remove_overlaps_bleed_mm,
        )
        self._current_plan = plan
        self._plan_revision += 1
        self._cancel_active_preflight()
        self._cached_preflight_plan = None
        self._cached_preflight_report = None
        self._layer_stitch_digests = compute_plan_layer_stitch_digests(plan)
        self._last_world_fingerprint = world_fp
        self._last_quick_header = self._compute_quick_header(state)
        self._sync_layer_world_sigs(state)
        self._plan_dirty = False
        self._prune_stale_block_tier2(state, plan)
        if emit_signal and not self._disposed and shiboken6.isValid(self):
            self.plan_updated.emit(plan)
            if (
                was_digitizing
                and not self._is_digitizing
                and not self._disposed
                and shiboken6.isValid(self)
            ):
                self.digitization_finished.emit()
        return plan

    def _start_async_digitization(
        self,
        dirty_layers: list[tuple[Layer, tuple]],
        dirty_fp_map: dict[str, tuple],
    ) -> None:
        """Snapshot dirty layers and enqueue a generation-tagged worker runnable."""
        was_digitizing = self._is_digitizing
        self._cancel_active_worker(reset_digitizing=False, emit_signal=False)
        # Increment generation_id so stale queued results from superseded workers are ignored.
        self._generation_id += 1
        generation_id = self._generation_id
        cancel_event = threading.Event()
        self._active_cancel_event = cancel_event
        self._in_flight_jobs = dirty_fp_map

        jobs = [(fp, _snapshot_layer(layer)) for layer, fp in dirty_layers]
        worker = _DigitizeWorker(
            generation_id=generation_id,
            jobs=jobs,
            planner=self._planner,
            cancel_event=cancel_event,
        )
        worker.signals.finished.connect(
            self._on_worker_finished, Qt.ConnectionType.QueuedConnection
        )
        worker.signals.exited.connect(self._on_worker_exited, Qt.ConnectionType.QueuedConnection)
        self._active_workers.add(worker)
        acquire_main_thread_gc_guard()
        self._is_digitizing = True
        if not was_digitizing and not self._disposed and shiboken6.isValid(self):
            self.digitization_started.emit()
        try:
            self._thread_pool.start(worker)
        except Exception:
            if worker in self._active_workers:
                self._active_workers.discard(worker)
                release_main_thread_gc_guard()
            raise

    @Slot(object)
    def _on_worker_exited(self, worker: object) -> None:
        """Drop worker reference on the main thread and release its GC guard."""
        if worker in self._active_workers:
            self._active_workers.discard(worker)  # type: ignore[arg-type]
            release_main_thread_gc_guard()

    @Slot(int, object)
    def _on_worker_finished(
        self,
        generation_id: int,
        results: dict[str, tuple[tuple, LocalLayerPlan]],
    ) -> None:
        """Commit worker Tier-1 results if generation matches, then re-check dirty layers."""
        if self._disposed or generation_id != self._generation_id:
            return

        for layer_uuid, pair in results.items():
            self._tier1_cache[layer_uuid] = pair

        self._in_flight_jobs = {}
        self._active_cancel_event = None
        if self._state is None:
            self._is_digitizing = False
            if not self._disposed and shiboken6.isValid(self):
                self.digitization_finished.emit()
            return

        # Re-check whether layers mutated while the background worker ran.
        still_dirty = False
        for layer in self._state.layers:
            if not _is_layer_active(layer):
                continue
            fp = _compute_tier1_fingerprint(layer)
            cached = self._tier1_cache.get(layer.uuid)
            if cached is None or cached[0] != fp:
                still_dirty = True
                break

        if still_dirty:
            self._plan_dirty = True
            self._sync_plan_internal(self._state, allow_async=True, emit_signal=True)
            return

        self._is_digitizing = False
        self._sync_plan_internal(self._state, allow_async=False, emit_signal=True)
        if not self._disposed and shiboken6.isValid(self):
            self.digitization_finished.emit()

    def _sync_layer_world_sigs(self, state: State) -> None:
        self._layer_world_sigs = {
            layer.uuid: self._layer_world_signature(layer) for layer in state.layers
        }

    def _invalidate_layer_world_and_tier2(self, layer: Layer) -> None:
        self._last_world_fingerprint = None
        self._plan_dirty = True
        self._layer_world_sigs[layer.uuid] = self._layer_world_signature(layer)
        self.invalidate_tier2(layer.uuid)

    @Slot(Layer)
    def _on_layer_changed(self, layer: Layer) -> None:
        self._invalidate_layer_world_and_tier2(layer)

    @Slot(Layer)
    def _on_layer_removed(self, layer: Layer) -> None:
        self._tier1_cache.pop(layer.uuid, None)
        self._layer_world_sigs.pop(layer.uuid, None)
        self._invalidate_layer_world_and_tier2(layer)

    @Slot(Layer)
    def _on_layer_property_changed(self, layer: Layer) -> None:
        # Name and non-zero opacity edits do not affect stitch geometry or Tier-2 tiles.
        sig = self._layer_world_signature(layer)
        prev_sig = self._layer_world_sigs.get(layer.uuid)
        if prev_sig is not None and sig == prev_sig:
            return
        self._invalidate_layer_world_and_tier2(layer)

    @Slot(Layer, object)
    def _on_partition_changed(self, layer: Layer, _partition: Partition | None) -> None:
        self._invalidate_layer_world_and_tier2(layer)

    @Slot()
    def _on_layers_reordered(self) -> None:
        self._last_world_fingerprint = None
        self._plan_dirty = True

    @Slot(object, object)
    def _on_state_property_changed(self, flags: StatePropertyFlags, props: StateProperties) -> None:
        if flags & StatePropertyFlags.CANVAS_BACKGROUND_COLOR:
            self._clear_tier2_storage()
        if flags & StatePropertyFlags.HOOP_SIZE:
            self._last_world_fingerprint = None
            self._plan_dirty = True
        if flags & StatePropertyFlags.THREAD_PALETTE:
            self._sync_planner_palette(props.embroidery_thread_palette)
            self._last_world_fingerprint = None
            self._plan_dirty = True
        if flags & (StatePropertyFlags.BASTING_BOX | StatePropertyFlags.REMOVE_OVERLAPS):
            self._last_world_fingerprint = None
            self._plan_dirty = True
