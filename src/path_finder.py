# Pixem
# Copyright 2025 - Ricardo Quesada

"""Graph-based pixel pathfinding and route optimization for embroidery layers.

Provides grid-vertex shortest-path queries (``find_shortest_pixel_path``) and a
three-stage single-needle route optimizer (``optimize_route``) combining:
1. Stitch-order-aware bridge weighting (same-color, buried later-color, opt-in foreign).
2. Global Open-TSP island ordering with portal hints.
3. Orthogonal-first Warnsdorff traversal, corner-BFS dead-end escapes, and
   Open 2-Opt / Or-Opt chain-splicing refinement.
"""

import heapq
import logging
import math
import sys
import threading
from collections import deque
from collections.abc import Collection, Iterable, Sequence

from coloraide import Color
from PySide6.QtGui import QImage

from shape import Path, Point, Rect, Shape

logger = logging.getLogger(__name__)

_ORTHO_DIRS: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))
_DIAG_DIRS: tuple[tuple[int, int], ...] = ((1, 1), (1, -1), (-1, 1), (-1, -1))
_ALL_8_DIRS: tuple[tuple[int, int], ...] = _ORTHO_DIRS + _DIAG_DIRS

# Stage 1 bridge edge weights (same-color < buried later-color < foreign color).
_SAME_COLOR_EDGE_WEIGHT: float = 1.0
_COVERED_COLOR_EDGE_WEIGHT: float = 1.15
_FOREIGN_MIN_EDGE_WEIGHT: float = 1.2

# Stage 3 intra-component transition penalties for 2-Opt / Or-Opt local search.
_DIAGONAL_STEP_PENALTY: float = 0.3
_BRIDGE_INITIATION_PENALTY: float = 1.5
_FLOAT_EPSILON: float = 1e-9

# Stage 2 Open-TSP and portal-planning bounds.
_UNREACHABLE_PAIR_PENALTY: float = 1_000_000.0
_EXACT_TSP_MAX_COMPONENTS: int = 64
_MULTI_START_TSP_MAX_COMPONENTS: int = 32
_PORTAL_EXACT_PAIR_PRODUCT_LIMIT: int = 50_000
_VERTEX_GRAPH_CACHE_LIMIT: int = 4


class ParseCancelledError(Exception):
    """Raised when background image parsing or route optimization is cancelled."""


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    """Raises ``ParseCancelledError`` when ``cancel_event`` is set."""
    if cancel_event is not None and cancel_event.is_set():
        raise ParseCancelledError("Image parsing cancelled")


def _pixel_corners(pixel: tuple[int, int]) -> tuple[tuple[int, int], ...]:
    """Returns the four grid vertices bounding ``pixel`` ``(x, y)``."""
    x, y = pixel
    return ((x, y), (x + 1, y), (x, y + 1), (x + 1, y + 1))


def _build_target_corner_map(
    pixels: Iterable[tuple[int, int]],
) -> dict[tuple[int, int], tuple[int, int]]:
    """Maps each corner of ``pixels`` to its deterministic ``(y, x)``-first owner pixel.

    Adjacent pixels share grid vertices, so sorting ``pixels`` by ``(y, x)`` and
    using ``setdefault`` guarantees that any target vertex reached by BFS or
    Dijkstra always resolves to the same top-most, left-most pixel regardless of
    set iteration order.

    Args:
        pixels: Target pixel coordinates ``(x, y)``.

    Returns:
        Mapping from each grid vertex ``(vx, vy)`` to its owning pixel ``(px, py)``.
    """
    target_corner_map: dict[tuple[int, int], tuple[int, int]] = {}
    for px in sorted(pixels, key=lambda p: (p[1], p[0])):
        for corner in _pixel_corners(px):
            target_corner_map.setdefault(corner, px)
    return target_corner_map


def _build_same_color_vertex_adj(
    block_nodes: set[tuple[int, int]],
) -> dict[tuple[int, int], set[tuple[int, int]]]:
    """Builds an unweighted vertex adjacency map strictly around ``block_nodes``.

    Each pixel cell ``(x, y)`` contributes the four perimeter edges of its unit
    square so intra-component escapes stay inside the component's own tiles,
    even when coordinates are transparent or out of image bounds.

    Args:
        block_nodes: Set of ``(x, y)`` pixel coordinates in one connected component.

    Returns:
        Adjacency dict mapping each perimeter vertex to its neighbor vertices.
    """
    vadj: dict[tuple[int, int], set[tuple[int, int]]] = {}
    for px, py in block_nodes:
        tl = (px, py)
        tr = (px + 1, py)
        bl = (px, py + 1)
        br = (px + 1, py + 1)
        vadj.setdefault(tl, set()).update((tr, bl))
        vadj.setdefault(tr, set()).update((tl, br))
        vadj.setdefault(bl, set()).update((tl, br))
        vadj.setdefault(br, set()).update((tr, bl))
    return vadj


def _bfs_vertex_dist(
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    start_px: tuple[int, int],
    target_px: tuple[int, int],
    max_steps: int | None = None,
) -> int | None:
    """Returns shortest corner-to-corner unweighted grid distance, or None.

    Uses the exact L1 bounding-box lower bound ``max(0, |dx|-1) + max(0, |dy|-1)``
    to prune searches exceeding ``max_steps``, since any 4-corner walk between
    unit squares must cross at least that many horizontal and vertical edges.

    Args:
        vadj: Unweighted vertex adjacency map from ``_build_same_color_vertex_adj``.
        start_px: Source pixel ``(x, y)``.
        target_px: Destination pixel ``(x, y)``.
        max_steps: Optional inclusive step cap for budget pruning.

    Returns:
        Minimum vertex-edge steps between any corner of ``start_px`` and any
        corner of ``target_px``, or None when unreachable within ``max_steps``.
    """
    if max_steps is not None and max_steps < 0:
        return None
    if start_px == target_px:
        return 0

    lb = max(0, abs(target_px[0] - start_px[0]) - 1) + max(0, abs(target_px[1] - start_px[1]) - 1)
    if max_steps is not None and lb > max_steps:
        return None

    target_corners = set(_pixel_corners(target_px))
    visited: set[tuple[int, int]] = set()
    queue: deque[tuple[tuple[int, int], int]] = deque()

    for corner in _pixel_corners(start_px):
        if corner in target_corners:
            return 0
        if corner in vadj and corner not in visited:
            visited.add(corner)
            queue.append((corner, 0))

    while queue:
        u, d = queue.popleft()
        if max_steps is not None and d >= max_steps:
            continue
        nd = d + 1
        for v in vadj.get(u, ()):
            if v in target_corners:
                return nd
            if v not in visited:
                visited.add(v)
                queue.append((v, nd))
    return None


def _target_owner_for_vertex(
    vertex: tuple[int, int],
    target_pixels: set[tuple[int, int]],
) -> tuple[int, int] | None:
    """Returns the deterministic ``(y, x)``-first pixel in ``target_pixels`` touching ``vertex``."""
    vx, vy = vertex
    for cand in ((vx - 1, vy - 1), (vx, vy - 1), (vx - 1, vy), (vx, vy)):
        if cand in target_pixels:
            return cand
    return None


def _bfs_vertex_path_to_targets(
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    start_px: tuple[int, int],
    target_pixels: set[tuple[int, int]],
) -> tuple[int, tuple[int, int], list[tuple[int, int]]] | None:
    """Finds the shortest unweighted corner path from ``start_px`` to any target pixel.

    All tie-breaking uses explicit ``(y, x)`` coordinates for determinism.

    Args:
        vadj: Unweighted vertex adjacency map around the component.
        start_px: Source pixel ``(x, y)``.
        target_pixels: Non-empty set of candidate destination pixels.

    Returns:
        Tuple ``(steps, target_pixel, vertex_path)`` for the shortest path, or
        None if no target pixel is reachable.
    """
    if not target_pixels:
        return None

    parent: dict[tuple[int, int], tuple[int, int] | None] = {}
    queue: deque[tuple[tuple[int, int], int]] = deque()

    for corner in _pixel_corners(start_px):
        target_px = _target_owner_for_vertex(corner, target_pixels)
        if target_px is not None:
            return 0, target_px, [corner]
        if corner in vadj and corner not in parent:
            parent[corner] = None
            queue.append((corner, 0))

    best_dist: int | None = None
    best_hit: tuple[int, int, tuple[int, int], tuple[int, int]] | None = None

    while queue:
        u, d = queue.popleft()
        # Finish expanding the full frontier at best_dist before breaking so
        # (tp[1], tp[0], v, tp) tie-breaking evaluates every shortest target hit.
        if best_dist is not None and d >= best_dist:
            break
        nd = d + 1
        for v in sorted(vadj.get(u, ()), key=lambda p: (p[1], p[0])):
            if v not in parent:
                parent[v] = u
                tp = _target_owner_for_vertex(v, target_pixels)
                if tp is not None:
                    cand = (tp[1], tp[0], v, tp)
                    best_dist = nd
                    if best_hit is None or cand < best_hit:
                        best_hit = cand
                elif best_dist is None:
                    queue.append((v, nd))

    if best_hit is None or best_dist is None:
        return None

    _, _, end_corner, target_px = best_hit
    vpath: list[tuple[int, int]] = []
    cur: tuple[int, int] | None = end_corner
    while cur is not None:
        vpath.append(cur)
        cur = parent[cur]
    vpath.reverse()
    return best_dist, target_px, vpath


def _transition_cost(
    a: tuple[int, int],
    b: tuple[int, int],
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    bfs_cache: dict[tuple[tuple[int, int], tuple[int, int]], int | None],
    max_budget: float | None = None,
) -> float:
    """Computes transition cost between pixels ``a`` and ``b`` with memoized BFS.

    Returns ``0.0`` for orthogonal neighbors, ``_DIAGONAL_STEP_PENALTY`` for
    diagonal neighbors, and ``bfs_dist + _BRIDGE_INITIATION_PENALTY`` for
    non-adjacent pairs. When ``max_budget`` is given, BFS prunes early and
    returns ``float("inf")`` if no bridge can cost strictly less than the budget.

    Args:
        a: First pixel ``(x, y)``.
        b: Second pixel ``(x, y)``.
        vadj: Unweighted same-component vertex adjacency map.
        bfs_cache: Symmetric pair cache storing exact BFS distances (or None).
        max_budget: Optional strict upper bound on acceptable bridge cost.

    Returns:
        Non-negative transition cost, or ``float("inf")`` when budget-pruned.
    """
    dx = abs(a[0] - b[0])
    dy = abs(a[1] - b[1])
    if dx + dy <= 1:
        return 0.0
    if dx == 1 and dy == 1:
        return _DIAGONAL_STEP_PENALTY

    key = (a, b) if a <= b else (b, a)
    try:
        cached_d = bfs_cache[key]
    except KeyError:
        pass
    else:
        if cached_d is None:
            return _UNREACHABLE_PAIR_PENALTY + dx + dy
        return cached_d + _BRIDGE_INITIATION_PENALTY

    max_steps: int | None = None
    if max_budget is not None:
        max_steps = math.floor(max_budget - _BRIDGE_INITIATION_PENALTY - _FLOAT_EPSILON)
        if max_steps < 1:
            return float("inf")

    d = _bfs_vertex_dist(vadj, a, b, max_steps=max_steps)
    if d is not None:
        bfs_cache[key] = d
        return d + _BRIDGE_INITIATION_PENALTY
    if max_steps is None:
        bfs_cache[key] = None
        return _UNREACHABLE_PAIR_PENALTY + dx + dy
    return float("inf")


def _eval_2opt_reversal(
    edge_cost: float,
    other_a: tuple[int, int],
    other_b: tuple[int, int],
    new1_a: tuple[int, int],
    new1_b: tuple[int, int],
    new2_a: tuple[int, int],
    new2_b: tuple[int, int],
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    bfs_cache: dict[tuple[tuple[int, int], tuple[int, int]], int | None],
) -> float:
    """Computes cost gain from replacing ``edge_cost`` and ``(other_a, other_b)``.

    Args:
        edge_cost: Precomputed transition cost of the first broken edge.
        other_a: Start pixel of the second broken edge.
        other_b: End pixel of the second broken edge.
        new1_a: Start pixel of the first replacement edge.
        new1_b: End pixel of the first replacement edge.
        new2_a: Start pixel of the second replacement edge.
        new2_b: End pixel of the second replacement edge.
        vadj: Unweighted same-component vertex adjacency map.
        bfs_cache: Memoized BFS distance cache.

    Returns:
        Positive when the two replacement edges are cheaper than the two old edges.
    """
    old_cost = edge_cost + _transition_cost(other_a, other_b, vadj, bfs_cache)
    sc1 = _transition_cost(new1_a, new1_b, vadj, bfs_cache)
    sc2 = _transition_cost(new2_a, new2_b, vadj, bfs_cache, max_budget=old_cost - sc1)
    return old_cost - (sc1 + sc2)


def _eval_nb_a_2opt(
    work: list[tuple[int, int]],
    i: int,
    j: int,
    edge_cost: float,
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    bfs_cache: dict[tuple[tuple[int, int], tuple[int, int]], int | None],
) -> tuple[float, tuple[int, int]] | None:
    """Evaluates 2-Opt reversal when an 8-neighbor of ``work[i]`` sits at ``j``.

    Args:
        work: Current pixel sequence.
        i: Index of ``a = work[i]`` in broken edge ``(i, i + 1)``.
        j: Index of an 8-neighbor of ``a``.
        edge_cost: Precomputed transition cost between ``work[i]`` and ``work[i + 1]``.
        vadj: Unweighted same-component vertex adjacency map.
        bfs_cache: Memoized BFS distance cache.

    Returns:
        ``(gain, (lo, hi))`` slice bounds to reverse, or None when ``j`` is adjacent.
    """
    n = len(work)
    a, b = work[i], work[i + 1]
    if i + 1 < j < n - 1:
        gain = _eval_2opt_reversal(
            edge_cost, work[j], work[j + 1], a, work[j], b, work[j + 1], vadj, bfs_cache
        )
        return gain, (i + 1, j + 1)
    if j < i - 1:
        gain = _eval_2opt_reversal(
            edge_cost, work[j], work[j + 1], work[j], a, work[j + 1], b, vadj, bfs_cache
        )
        return gain, (j + 1, i + 1)
    return None


def _eval_nb_b_2opt(
    work: list[tuple[int, int]],
    i: int,
    j: int,
    edge_cost: float,
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    bfs_cache: dict[tuple[tuple[int, int], tuple[int, int]], int | None],
) -> tuple[float, tuple[int, int]] | None:
    """Evaluates 2-Opt reversal when an 8-neighbor of ``work[i + 1]`` sits at ``j``.

    Args:
        work: Current pixel sequence.
        i: Index of ``a = work[i]`` in broken edge ``(i, i + 1)``.
        j: Index of an 8-neighbor of ``b = work[i + 1]``.
        edge_cost: Precomputed transition cost between ``work[i]`` and ``work[i + 1]``.
        vadj: Unweighted same-component vertex adjacency map.
        bfs_cache: Memoized BFS distance cache.

    Returns:
        ``(gain, (lo, hi))`` slice bounds to reverse, or None when ``j`` is adjacent.
    """
    a, b = work[i], work[i + 1]
    if j > i + 2:
        gain = _eval_2opt_reversal(
            edge_cost, work[j - 1], work[j], b, work[j], a, work[j - 1], vadj, bfs_cache
        )
        return gain, (i + 1, j)
    if 1 <= j < i:
        gain = _eval_2opt_reversal(
            edge_cost, work[j - 1], work[j], work[j], b, work[j - 1], a, vadj, bfs_cache
        )
        return gain, (j, i + 1)
    return None


def _find_best_2opt_reversal(
    work: list[tuple[int, int]],
    pos: dict[tuple[int, int], int],
    i: int,
    edge_cost: float,
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    bfs_cache: dict[tuple[tuple[int, int], tuple[int, int]], int | None],
    fixed_start: bool,
    fixed_end: bool,
) -> tuple[int, int] | None:
    """Finds the highest-gain Open 2-Opt or endpoint reversal for edge ``(i, i + 1)``.

    Checks open prefix/suffix reversals (unless pinned by ``fixed_start`` or
    ``fixed_end``) and interior reversals guided by 8-neighbors of ``work[i]``
    and ``work[i + 1]``.

    Args:
        work: Current pixel sequence.
        pos: Mapping from pixel coordinate to its index in ``work``.
        i: Start index of the candidate edge ``(i, i + 1)``.
        edge_cost: Precomputed transition cost across ``(i, i + 1)``.
        vadj: Unweighted same-component vertex adjacency map.
        bfs_cache: Memoized BFS distance cache.
        fixed_start: When True, ``work[0]`` cannot move.
        fixed_end: When True, ``work[-1]`` cannot move.

    Returns:
        ``(lo, hi)`` slice bounds to reverse for maximum gain, or None.
    """
    n = len(work)
    a, b = work[i], work[i + 1]
    best_gain = _FLOAT_EPSILON
    best_rev: tuple[int, int] | None = None

    if not fixed_start and i >= 1:
        gain = edge_cost - _transition_cost(work[0], b, vadj, bfs_cache, max_budget=edge_cost)
        if gain > best_gain:
            best_gain = gain
            best_rev = (0, i + 1)

    if not fixed_end and i + 1 < n - 1:
        gain = edge_cost - _transition_cost(a, work[-1], vadj, bfs_cache, max_budget=edge_cost)
        if gain > best_gain:
            best_gain = gain
            best_rev = (i + 1, n)

    for dx, dy in _ALL_8_DIRS:
        probes = (
            (pos.get((a[0] + dx, a[1] + dy)), _eval_nb_a_2opt),
            (pos.get((b[0] + dx, b[1] + dy)), _eval_nb_b_2opt),
        )
        for j, evaluator in probes:
            if j is None:
                continue
            cand = evaluator(work, i, j, edge_cost, vadj, bfs_cache)
            if cand is not None and cand[0] > best_gain:
                best_gain, best_rev = cand

    return best_rev


def _run_2opt_pass(
    work: list[tuple[int, int]],
    pos: dict[tuple[int, int], int],
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    bfs_cache: dict[tuple[tuple[int, int], tuple[int, int]], int | None],
    fixed_start: bool,
    fixed_end: bool,
    *,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Runs one 8-neighbor-guided Open 2-Opt and endpoint-flip pass in-place.

    Args:
        work: Pixel sequence modified in-place when improving reversals are found.
        pos: Pixel-to-index map kept synchronized with ``work``.
        vadj: Unweighted same-component vertex adjacency map.
        bfs_cache: Memoized BFS distance cache.
        fixed_start: When True, ``work[0]`` remains pinned.
        fixed_end: When True, ``work[-1]`` remains pinned.
        cancel_event: Optional cooperative cancellation event.

    Returns:
        True if at least one reversal reduced tour cost.
    """
    n = len(work)
    improved = False
    for i in range(n - 1):
        if i % 64 == 0:
            _check_cancelled(cancel_event)
        edge_cost = _transition_cost(work[i], work[i + 1], vadj, bfs_cache)
        if edge_cost == 0.0:
            continue
        best_rev = _find_best_2opt_reversal(
            work, pos, i, edge_cost, vadj, bfs_cache, fixed_start, fixed_end
        )
        if best_rev is None:
            continue
        lo, hi = best_rev
        work[lo:hi] = reversed(work[lo:hi])
        for k in range(lo, hi):
            pos[work[k]] = k
        improved = True
    return improved


def _split_or_opt_chains(
    work: list[tuple[int, int]],
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    bfs_cache: dict[tuple[tuple[int, int], tuple[int, int]], int | None],
) -> list[tuple[int, int]]:
    """Splits ``work`` into contiguous slice bounds ``(start, end)`` at bridge breaks.

    Edges with cost ``> 0.5`` are non-adjacent ``Path`` jumps (since orthogonal is
    ``0.0`` and diagonal is ``0.3``), defining contiguous local chains for Or-Opt.

    Args:
        work: Current pixel sequence.
        vadj: Unweighted same-component vertex adjacency map.
        bfs_cache: Memoized BFS distance cache.

    Returns:
        List of half-open slice intervals ``(start, end)`` covering ``work``.
    """
    chains: list[tuple[int, int]] = []
    start_idx = 0
    for i in range(len(work) - 1):
        if _transition_cost(work[i], work[i + 1], vadj, bfs_cache) > 0.5:
            chains.append((start_idx, i + 1))
            start_idx = i + 1
    chains.append((start_idx, len(work)))
    return chains


def _collect_or_opt_insertions(
    chain: list[tuple[int, int]],
    s: int,
    e: int,
    pos: dict[tuple[int, int], int],
) -> list[int]:
    """Collects sorted candidate insertion indices in ``rem`` near chain endpoints.

    Maps 8-neighbor positions in ``work`` to indices in ``rem = work[:s] + work[e:]``
    by shifting positions after ``e`` down by ``e - s``.

    Args:
        chain: Contiguous pixel slice ``work[s:e]``.
        s: Inclusive start index of ``chain`` in ``work``.
        e: Exclusive end index of ``chain`` in ``work``.
        pos: Pixel-to-index map for ``work``.

    Returns:
        Sorted unique insertion indices in ``rem``.
    """
    candidate_ins: set[int] = set()
    for endpoint in (chain[0], chain[-1]):
        for dx, dy in _ALL_8_DIRS:
            nb_idx = pos.get((endpoint[0] + dx, endpoint[1] + dy))
            if nb_idx is None or s <= nb_idx < e:
                continue
            rem_idx = nb_idx if nb_idx < s else nb_idx - (e - s)
            candidate_ins.add(rem_idx)
            candidate_ins.add(rem_idx + 1)
    return sorted(candidate_ins)


def _rem_at(work: Sequence[tuple[int, int]], s: int, e: int, idx: int) -> tuple[int, int]:
    """Reads ``idx`` from the logical list ``work[:s] + work[e:]`` in O(1)."""
    return work[idx] if idx < s else work[idx + (e - s)]


def _eval_or_opt_insertion(
    work: Sequence[tuple[int, int]],
    s: int,
    e: int,
    rem_len: int,
    ins: int,
    orientations: tuple[list[tuple[int, int]], ...],
    base_delta: float,
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    bfs_cache: dict[tuple[tuple[int, int], tuple[int, int]], int | None],
) -> tuple[float, list[tuple[int, int]]] | None:
    """Evaluates forward and reversed chain insertions at virtual index ``ins``."""
    broken_rem = (
        _transition_cost(_rem_at(work, s, e, ins - 1), _rem_at(work, s, e, ins), vadj, bfs_cache)
        if 0 < ins < rem_len
        else 0.0
    )
    budget = broken_rem - base_delta
    if budget <= _FLOAT_EPSILON:
        return None

    best_gain = _FLOAT_EPSILON
    best_chain: list[tuple[int, int]] | None = None
    for cand_chain in orientations:
        if ins > 0:
            left_new = _transition_cost(
                _rem_at(work, s, e, ins - 1), cand_chain[0], vadj, bfs_cache, max_budget=budget
            )
        else:
            left_new = 0.0
        if left_new >= budget - _FLOAT_EPSILON:
            continue
        if ins < rem_len:
            right_new = _transition_cost(
                cand_chain[-1],
                _rem_at(work, s, e, ins),
                vadj,
                bfs_cache,
                max_budget=budget - left_new,
            )
        else:
            right_new = 0.0
        gain = budget - (left_new + right_new)
        if gain > best_gain:
            best_gain = gain
            best_chain = cand_chain

    if best_chain is None:
        return None
    return best_gain, best_chain


def _find_best_or_opt_move(
    work: list[tuple[int, int]],
    pos: dict[tuple[int, int], int],
    s: int,
    e: int,
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    bfs_cache: dict[tuple[tuple[int, int], tuple[int, int]], int | None],
    fixed_start: bool,
    fixed_end: bool,
) -> list[tuple[int, int]] | None:
    """Finds the best reordered pixel list from relocating ``work[s:e]``, or None."""
    n = len(work)
    rem_len = n - (e - s)
    if rem_len <= 0:
        return None
    chain = work[s:e]

    old_links = (_transition_cost(work[s - 1], work[s], vadj, bfs_cache) if s > 0 else 0.0) + (
        _transition_cost(work[e - 1], work[e], vadj, bfs_cache) if e < n else 0.0
    )
    rem_join = _transition_cost(work[s - 1], work[e], vadj, bfs_cache) if (s > 0 and e < n) else 0.0
    base_delta = rem_join - old_links

    orientations = (chain,) if len(chain) == 1 else (chain, list(reversed(chain)))
    best_gain = _FLOAT_EPSILON
    best_move: tuple[int, list[tuple[int, int]]] | None = None

    for ins in _collect_or_opt_insertions(chain, s, e, pos):
        if (fixed_start and ins == 0) or (fixed_end and ins == rem_len):
            continue
        cand = _eval_or_opt_insertion(
            work, s, e, rem_len, ins, orientations, base_delta, vadj, bfs_cache
        )
        if cand is not None and cand[0] > best_gain:
            best_gain = cand[0]
            best_move = (ins, cand[1])

    if best_move is None:
        return None
    ins, cand_chain = best_move
    rem = work[:s] + work[e:]
    return rem[:ins] + cand_chain + rem[ins:]


def _run_or_opt_pass(
    work: list[tuple[int, int]],
    pos: dict[tuple[int, int], int],
    vadj: dict[tuple[int, int], set[tuple[int, int]]],
    bfs_cache: dict[tuple[tuple[int, int], tuple[int, int]], int | None],
    fixed_start: bool,
    fixed_end: bool,
    *,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Relocates one disconnected chain next to an 8-neighbor in-place if cost drops.

    Returns immediately on the first accepted move because chain boundaries shift
    once ``work`` is reordered.

    Args:
        work: Pixel sequence modified in-place on improvement.
        pos: Pixel-to-index map rebuilt after a relocation.
        vadj: Unweighted same-component vertex adjacency map.
        bfs_cache: Memoized BFS distance cache.
        fixed_start: When True, chains starting at ``0`` cannot move and no chain
            may insert at index ``0``.
        fixed_end: When True, chains ending at ``len(work)`` cannot move and no
            chain may insert at the end.
        cancel_event: Optional cooperative cancellation event.

    Returns:
        True if a chain was relocated.
    """
    _check_cancelled(cancel_event)
    chains = _split_or_opt_chains(work, vadj, bfs_cache)
    if len(chains) <= 1:
        return False

    n = len(work)
    for s, e in chains:
        _check_cancelled(cancel_event)
        if (fixed_start and s == 0) or (fixed_end and e == n):
            continue
        reordered = _find_best_or_opt_move(work, pos, s, e, vadj, bfs_cache, fixed_start, fixed_end)
        if reordered is None:
            continue
        work[:] = reordered
        pos.clear()
        for idx, px in enumerate(work):
            pos[px] = idx
        return True

    return False


def _dijkstra_to_targets(
    vadj_w: dict[tuple[int, int], list[tuple[tuple[int, int], float]]],
    start_pixels: Iterable[tuple[int, int]],
    target_corner_map: dict[tuple[int, int], tuple[int, int]],
) -> tuple[float, tuple[int, int], list[tuple[int, int]]] | None:
    """Runs multi-source, multi-target Dijkstra over 4 corners of candidate pixels.

    Seeding all four corners of each pixel in ``start_pixels`` at cost ``0.0``
    avoids top-left corner bias. Guards corners absent from ``vadj_w`` and
    tie-breaks heap entries by ``(distance, y, x)`` for full determinism.

    Args:
        vadj_w: Weighted vertex adjacency map from ``_build_weighted_vertex_adj``.
        start_pixels: Source pixel coordinates whose corners seed the search.
        target_corner_map: Mapping from target grid corners to deterministic
            owner pixels from ``_build_target_corner_map``.

    Returns:
        ``(total_weight, target_pixel, vertex_path)`` for the cheapest reachable
        target corner, or None if unreachable.
    """
    if not target_corner_map:
        return None

    dist: dict[tuple[int, int], float] = {}
    parent: dict[tuple[int, int], tuple[int, int] | None] = {}
    heap: list[tuple[float, int, int, tuple[int, int]]] = []

    for px in sorted(start_pixels, key=lambda p: (p[1], p[0])):
        for corner in _pixel_corners(px):
            if corner not in vadj_w or corner in dist:
                continue
            dist[corner] = 0.0
            parent[corner] = None
            heapq.heappush(heap, (0.0, corner[1], corner[0], corner))

    while heap:
        d, _, _, u = heapq.heappop(heap)
        if d > dist.get(u, float("inf")):
            continue
        target_px = target_corner_map.get(u)
        if target_px is not None:
            vpath: list[tuple[int, int]] = []
            cur: tuple[int, int] | None = u
            while cur is not None:
                vpath.append(cur)
                cur = parent[cur]
            vpath.reverse()
            return d, target_px, vpath

        for v, w in vadj_w.get(u, ()):
            nd = d + w
            if nd < dist.get(v, float("inf")):
                dist[v] = nd
                parent[v] = u
                heapq.heappush(heap, (nd, v[1], v[0], v))

    return None


def _component_centroids(
    blocks: list[set[tuple[int, int]]],
) -> list[tuple[float, float]]:
    """Computes ``(cx, cy)`` centroids for each component."""
    return [
        (sum(x for x, _ in blk) / len(blk), sum(y for _, y in blk) / len(blk)) for blk in blocks
    ]


def _build_initial_component_order(
    block_nodes: set[tuple[int, int]],
    vadj_same: dict[tuple[int, int], set[tuple[int, int]]],
    entry_pixel: tuple[int, int] | None = None,
    exit_pixel: tuple[int, int] | None = None,
) -> list[tuple[int, int]]:
    """Builds an orthogonal-first Warnsdorff tour across one 8-connected component.

    Always prefers 4-connected unstitched neighbors over diagonals, breaking
    ties by ``(is_exit, deg4, deg8, dir_change, y, x)`` to avoid dead-end
    corners, keep straight runs together, and defer ``exit_pixel`` until last.
    Falls back to 8-connected diagonals and then multi-corner same-color BFS
    escapes when trapped.

    Args:
        block_nodes: Pixel coordinates forming one 8-connected component.
        vadj_same: Unweighted vertex adjacency map built from ``block_nodes``.
        entry_pixel: Optional pinned start pixel for this component, or None.
        exit_pixel: Optional preferred final pixel to defer until last, or None.

    Returns:
        Ordered list visiting every pixel in ``block_nodes`` exactly once.
    """
    nbr4: dict[tuple[int, int], list[tuple[int, int]]] = {}
    nbr8: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for x, y in block_nodes:
        nbr4[(x, y)] = [
            (x + dx, y + dy) for dx, dy in _ORTHO_DIRS if (x + dx, y + dy) in block_nodes
        ]
        nbr8[(x, y)] = [
            (x + dx, y + dy) for dx, dy in _ALL_8_DIRS if (x + dx, y + dy) in block_nodes
        ]

    unstitched = set(block_nodes)
    if entry_pixel is not None and entry_pixel in unstitched:
        curr = entry_pixel
    else:
        curr = min(
            unstitched,
            key=lambda p: (
                1 if (p == exit_pixel and len(unstitched) > 1) else 0,
                len(nbr8[p]),
                len(nbr4[p]),
                p[1],
                p[0],
            ),
        )

    order: list[tuple[int, int]] = []
    prev_dir: tuple[int, int] | None = None

    while unstitched:
        order.append(curr)
        unstitched.remove(curr)
        if not unstitched:
            break

        def _cand_key(
            n: tuple[int, int],
            cur: tuple[int, int] = curr,
            pdir: tuple[int, int] | None = prev_dir,
        ) -> tuple[int, int, int, int, int, int]:
            is_exit = 1 if (n == exit_pixel and len(unstitched) > 1) else 0
            deg4 = sum(1 for nb in nbr4[n] if nb in unstitched)
            deg8 = sum(1 for nb in nbr8[n] if nb in unstitched)
            step = (n[0] - cur[0], n[1] - cur[1])
            dir_change = 0 if (pdir is not None and step == pdir) else 1
            return (is_exit, deg4, deg8, dir_change, n[1], n[0])

        ortho_cands = [n for n in nbr4[curr] if n in unstitched]
        if ortho_cands:
            nxt = min(ortho_cands, key=_cand_key)
            prev_dir = (nxt[0] - curr[0], nxt[1] - curr[1])
            curr = nxt
            continue

        diag_cands = [n for n in nbr8[curr] if n in unstitched]
        if diag_cands:
            nxt = min(diag_cands, key=_cand_key)
            prev_dir = (nxt[0] - curr[0], nxt[1] - curr[1])
            curr = nxt
            continue

        escape_targets = (
            unstitched - {exit_pixel}
            if (exit_pixel is not None and exit_pixel in unstitched and len(unstitched) > 1)
            else unstitched
        )
        bfs_res = _bfs_vertex_path_to_targets(vadj_same, curr, escape_targets)
        if bfs_res is not None:
            curr = bfs_res[1]
        else:
            curr = min(escape_targets, key=lambda p: (p[1], p[0]))
        prev_dir = None

    return order


class PathFinder:
    """Graph helper for computing weighted pixel-grid paths and stitch routes."""

    def __init__(self, image: QImage):
        """Initializes the instance from a ``QImage``.

        Args:
            image: Source ``QImage`` whose opaque pixels form traversable cells.
        """
        self._image_matrix: list[list[int]] = []
        self._opaque_pixels: list[tuple[int, int, int]] = []
        self._vertex_graph: dict[
            tuple[int, bool], dict[tuple[int, int], dict[tuple[int, int], int]]
        ] = {}
        self._weighted_vertex_adj: dict[
            tuple[int, frozenset[int], bool],
            dict[tuple[int, int], list[tuple[tuple[int, int], float]]],
        ] = {}
        self._width = image.width()
        self._height = image.height()

        self._put_pixels_in_matrix(image)

    @property
    def opaque_pixels(self) -> Sequence[tuple[int, int, int]]:
        """Ordered ``(x, y, rgb24)`` tuples for all fully opaque pixels in ``image``."""
        return self._opaque_pixels

    def _put_pixels_in_matrix(self, img: QImage) -> None:
        """Populates the internal 2D pixel matrix and opaque-pixel list cleanly."""
        width, height = self._width, self._height
        matrix = [[-1] * height for _ in range(width)]
        self._image_matrix = matrix
        self._opaque_pixels = []
        if width <= 0 or height <= 0:
            return

        argb_img = (
            img
            if img.format() == QImage.Format.Format_ARGB32
            else img.convertToFormat(QImage.Format.Format_ARGB32)
        )
        stride_px = argb_img.bytesPerLine() // 4
        if sys.byteorder == "little" and stride_px >= width:
            buf = memoryview(argb_img.constBits()).cast("I")
            # Iterate in (x, y) order so ImageParser partition order stays preserved.
            for x in range(width):
                col = matrix[x]
                for y in range(height):
                    argb = buf[y * stride_px + x]
                    if (argb >> 24) == 0xFF:
                        rgb = argb & 0xFFFFFF
                        col[y] = rgb
                        self._opaque_pixels.append((x, y, rgb))
            return

        for x in range(width):
            col = matrix[x]
            for y in range(height):
                argb = argb_img.pixel(x, y)
                if ((argb >> 24) & 0xFF) == 255:
                    rgb = argb & 0xFFFFFF
                    col[y] = rgb
                    self._opaque_pixels.append((x, y, rgb))

    def _is_solid(self, pixel_x: int, pixel_y: int) -> bool:
        """Returns whether ``(pixel_x, pixel_y)`` is an in-bounds opaque pixel."""
        return (
            0 <= pixel_x < self._width
            and 0 <= pixel_y < self._height
            and self._image_matrix[pixel_x][pixel_y] != -1
        )

    def _compute_pixel_weight(
        self,
        target_color: int,
        pixel_x: int,
        pixel_y: int,
        use_weights: bool,
        weight_cache: dict[int, int],
    ) -> int:
        """Computes traversal edge weight adjacent to ``(pixel_x, pixel_y)``."""
        if not use_weights or target_color < 0:
            return 1
        if not (0 <= pixel_x < self._width and 0 <= pixel_y < self._height):
            return sys.maxsize

        pixel_color = self._image_matrix[pixel_x][pixel_y]
        if pixel_color == -1:
            return sys.maxsize

        cached = weight_cache.get(pixel_color)
        if cached is not None:
            return cached

        color1 = Color(f"#{target_color:06x}")
        color2 = Color(f"#{pixel_color:06x}")
        delta_e = color1.delta_e(color2, method="2000")
        weight_val = int(1 + 0.1 * (delta_e**2))
        weight_cache[pixel_color] = weight_val
        return weight_val

    def get_pixel_color(self, x: int, y: int) -> int:
        """Returns the 24-bit RGB color at ``(x, y)``, or ``-1`` if transparent/OOB.

        Args:
            x: Horizontal pixel coordinate.
            y: Vertical pixel coordinate.

        Returns:
            24-bit ``0xRRGGBB`` integer, or ``-1`` when transparent or out of
            bounds.
        """
        if 0 <= x < self._width and 0 <= y < self._height:
            return self._image_matrix[x][y]
        return -1

    def get_vertex_graph(
        self, color: int, use_weights: bool
    ) -> dict[tuple[int, int], dict[tuple[int, int], int]]:
        """Builds and caches an undirected vertex adjacency map of valid grid edges.

        An edge connects two adjacent vertices when at least one adjacent pixel
        is opaque.

        Args:
            color: Target 24-bit RGB color used to weight color differences.
            use_weights: When True, weight edges by CIEDE2000 delta-E from
                ``color``; otherwise all edges have weight 1.

        Returns:
            Cached adjacency mapping ``vertex -> {neighbor: weight}``.
        """
        graph_key = (color, use_weights)
        cached_graph = self._vertex_graph.get(graph_key)
        if cached_graph is not None:
            return cached_graph

        weight_cache: dict[int, int] = {}
        adj: dict[tuple[int, int], dict[tuple[int, int], int]] = {}
        w_vertex, h_vertex = self._width + 1, self._height + 1

        for y in range(h_vertex):
            for x in range(w_vertex):
                u = (x, y)
                if x + 1 < w_vertex and (self._is_solid(x, y - 1) or self._is_solid(x, y)):
                    weight = min(
                        self._compute_pixel_weight(color, x, y - 1, use_weights, weight_cache),
                        self._compute_pixel_weight(color, x, y, use_weights, weight_cache),
                    )
                    v = (x + 1, y)
                    adj.setdefault(u, {})[v] = weight
                    adj.setdefault(v, {})[u] = weight

                if y + 1 < h_vertex and (self._is_solid(x - 1, y) or self._is_solid(x, y)):
                    weight = min(
                        self._compute_pixel_weight(color, x - 1, y, use_weights, weight_cache),
                        self._compute_pixel_weight(color, x, y, use_weights, weight_cache),
                    )
                    v = (x, y + 1)
                    adj.setdefault(u, {})[v] = weight
                    adj.setdefault(v, {})[u] = weight

        if len(self._vertex_graph) >= _VERTEX_GRAPH_CACHE_LIMIT:
            self._vertex_graph.pop(next(iter(self._vertex_graph)))
        self._vertex_graph[graph_key] = adj
        return adj

    def find_shortest_pixel_path(
        self,
        color: int,
        start_node: tuple[int, int],
        end_node: tuple[int, int],
        use_weights: bool,
    ) -> list[tuple[int, int]] | None:
        """Finds the shortest path between two vertices on the pixel grid.

        Args:
            color: Target 24-bit RGB color for weighted routing.
            start_node: Start vertex ``(x, y)``.
            end_node: Target vertex ``(x, y)``.
            use_weights: Whether to minimize color-weighted path cost via
                Dijkstra instead of fewest segments via BFS.

        Returns:
            Ordered list of ``(x, y)`` vertex coordinates, or None if either
            endpoint is missing from the graph or no path exists.
        """
        adj = self.get_vertex_graph(color, use_weights)
        if start_node not in adj or end_node not in adj:
            logger.warning(
                "Start or end node not in vertex graph. Start: %s, End: %s",
                start_node,
                end_node,
            )
            return None
        if start_node == end_node:
            return [start_node]

        parent: dict[tuple[int, int], tuple[int, int] | None] = {start_node: None}
        reached = False

        if not use_weights:
            queue: deque[tuple[int, int]] = deque([start_node])
            while queue:
                u = queue.popleft()
                if u == end_node:
                    reached = True
                    break
                for v in adj[u]:
                    if v not in parent:
                        parent[v] = u
                        if v == end_node:
                            reached = True
                            break
                        queue.append(v)
                if reached:
                    break
        else:
            dist: dict[tuple[int, int], int] = {start_node: 0}
            heap: list[tuple[int, tuple[int, int]]] = [(0, start_node)]
            while heap:
                d, u = heapq.heappop(heap)
                if u == end_node:
                    reached = True
                    break
                if d > dist.get(u, sys.maxsize):
                    continue
                for v, w in adj[u].items():
                    nd = d + w
                    if nd < dist.get(v, sys.maxsize):
                        dist[v] = nd
                        parent[v] = u
                        heapq.heappush(heap, (nd, v))

        if not reached:
            logger.info("No path found between %s and %s", start_node, end_node)
            return None

        path: list[tuple[int, int]] = []
        cur: tuple[int, int] | None = end_node
        while cur is not None:
            path.append(cur)
            cur = parent[cur]
        path.reverse()
        return path

    def remove_redundant_points_from_start_and_end_nodes(
        self, node_path: Sequence[tuple[int, int]]
    ) -> list[tuple[int, int]]:
        """Trims a vertex path to exit the start pixel and enter the end pixel cleanly.

        Args:
            node_path: Ordered sequence of grid vertices.

        Returns:
            Trimmed vertex list, or a single-point/original list when the path
            is too short to trim without overlap.
        """
        if len(node_path) < 2:
            return list(node_path)

        start_x, start_y = node_path[0]
        start_pixel_vertices = {
            (start_x, start_y),
            (start_x + 1, start_y),
            (start_x, start_y + 1),
            (start_x + 1, start_y + 1),
        }

        end_x, end_y = node_path[-1]
        end_pixel_vertices = {
            (end_x, end_y),
            (end_x + 1, end_y),
            (end_x, end_y + 1),
            (end_x + 1, end_y + 1),
        }

        start_idx = 0
        for i, point in enumerate(node_path):
            if point not in start_pixel_vertices:
                break
            start_idx = i

        end_idx = len(node_path) - 1
        for i, point in enumerate(reversed(node_path)):
            if point not in end_pixel_vertices:
                break
            end_idx = len(node_path) - 1 - i

        if start_idx >= end_idx:
            if start_idx == end_idx:
                return [node_path[start_idx]]
            if node_path[0] == node_path[-1]:
                return [node_path[0]]
            return list(node_path)

        return list(node_path[start_idx : end_idx + 1])

    def simplify_path_to_points(self, node_path: Sequence[tuple[int, int]]) -> list[Point]:
        """Simplifies a vertex sequence by removing intermediate collinear vertices.

        Args:
            node_path: Ordered sequence of ``(x, y)`` vertex coordinates.

        Returns:
            List of corner, start, and end ``Point`` instances.
        """
        if len(node_path) < 2:
            return [Point(node[0], node[1]) for node in node_path]

        simplified = [Point(node_path[0][0], node_path[0][1])]
        for i in range(1, len(node_path) - 1):
            p_prev = node_path[i - 1]
            p_curr = node_path[i]
            p_next = node_path[i + 1]

            dx1 = p_curr[0] - p_prev[0]
            dy1 = p_curr[1] - p_prev[1]
            dx2 = p_next[0] - p_curr[0]
            dy2 = p_next[1] - p_curr[1]

            if dx1 != dx2 or dy1 != dy2:
                simplified.append(Point(p_curr[0], p_curr[1]))

        simplified.append(Point(node_path[-1][0], node_path[-1][1]))
        return simplified

    def _build_weighted_vertex_adj(
        self,
        color: int,
        covered_colors: Collection[int] | None = None,
        allow_foreign_bridges: bool = False,
        *,
        cancel_event: threading.Event | None = None,
    ) -> dict[tuple[int, int], list[tuple[tuple[int, int], float]]]:
        """Builds and caches the stitch-order-aware weighted vertex adjacency map.

        Weight tiers:
        - ``1.0``: same ``color``
        - ``1.15``: later-stitched ``covered_colors`` (buried under future fills)
        - ``max(1.2, 1.0 + 0.1 * delta_e**2)``: foreign colors (only when
          ``allow_foreign_bridges=True``; flat ``1.2`` if ``color < 0``)

        Args:
            color: Target 24-bit RGB integer for the partition being routed.
            covered_colors: Optional later-stitched 24-bit RGB integers.
            allow_foreign_bridges: When True, allow bridges over already-stitched
                colors weighted by CIEDE2000 delta-E.
            cancel_event: Optional cooperative cancellation event.

        Returns:
            Cached adjacency dict mapping each vertex to ``(neighbor, weight)`` pairs.
        """
        _check_cancelled(cancel_event)
        covered_set = frozenset(covered_colors or ())
        cache_key = (color, covered_set, allow_foreign_bridges)
        cached = self._weighted_vertex_adj.get(cache_key)
        if cached is not None:
            return cached

        target_color_obj = (
            Color(f"#{color:06x}") if (allow_foreign_bridges and color >= 0) else None
        )
        color_weight_cache: dict[int, float | None] = {}
        edge_weights: dict[tuple[tuple[int, int], tuple[int, int]], float] = {}

        for idx, (px, py, pixel_color) in enumerate(self._opaque_pixels):
            if idx % 2048 == 0:
                _check_cancelled(cancel_event)
            weight = color_weight_cache.get(pixel_color, -1.0)
            if weight == -1.0:
                if pixel_color == color:
                    weight = _SAME_COLOR_EDGE_WEIGHT
                elif pixel_color in covered_set:
                    weight = _COVERED_COLOR_EDGE_WEIGHT
                elif not allow_foreign_bridges:
                    weight = None
                elif target_color_obj is None:
                    weight = _FOREIGN_MIN_EDGE_WEIGHT
                else:
                    delta_e = target_color_obj.delta_e(Color(f"#{pixel_color:06x}"), method="2000")
                    weight = max(_FOREIGN_MIN_EDGE_WEIGHT, 1.0 + 0.1 * (delta_e**2))
                color_weight_cache[pixel_color] = weight
            if weight is None:
                continue

            tl = (px, py)
            tr = (px + 1, py)
            bl = (px, py + 1)
            br = (px + 1, py + 1)
            for edge in ((tl, tr), (bl, br), (tl, bl), (tr, br)):
                existing = edge_weights.get(edge)
                if existing is None or weight < existing:
                    edge_weights[edge] = weight

        vadj: dict[tuple[int, int], list[tuple[tuple[int, int], float]]] = {}
        for (u, v), weight in sorted(edge_weights.items()):
            vadj.setdefault(u, []).append((v, weight))
            vadj.setdefault(v, []).append((u, weight))

        if len(self._weighted_vertex_adj) >= _VERTEX_GRAPH_CACHE_LIMIT:
            self._weighted_vertex_adj.pop(next(iter(self._weighted_vertex_adj)))
        self._weighted_vertex_adj[cache_key] = vadj
        return vadj

    @staticmethod
    def _vertex_connected_components(
        vadj_w: dict[tuple[int, int], list[tuple[tuple[int, int], float]]],
    ) -> dict[tuple[int, int], int]:
        """Labels connected vertex components of ``vadj_w`` in O(V + E)."""
        vertex_cc: dict[tuple[int, int], int] = {}
        cc_id = 0
        for seed in vadj_w:
            if seed in vertex_cc:
                continue
            vertex_cc[seed] = cc_id
            queue: deque[tuple[int, int]] = deque([seed])
            while queue:
                u = queue.popleft()
                for v, _ in vadj_w.get(u, ()):
                    if v not in vertex_cc:
                        vertex_cc[v] = cc_id
                        queue.append(v)
            cc_id += 1
        return vertex_cc

    @staticmethod
    def _block_component_ids(
        blocks: list[set[tuple[int, int]]],
        vertex_cc: dict[tuple[int, int], int],
    ) -> list[set[int]]:
        """Maps each pixel island index to the set of ``vadj_w`` CC IDs it touches."""
        block_ccs: list[set[int]] = []
        for blk in blocks:
            ccs: set[int] = set()
            for px in blk:
                for corner in _pixel_corners(px):
                    cid = vertex_cc.get(corner)
                    if cid is not None:
                        ccs.add(cid)
            block_ccs.append(ccs)
        return block_ccs

    @classmethod
    def _build_component_cost_matrix(
        cls,
        blocks: list[set[tuple[int, int]]],
        centroids: list[tuple[float, float]],
        vadj_w: dict[tuple[int, int], list[tuple[tuple[int, int], float]]],
        block_ccs: list[set[int]] | None = None,
        *,
        cancel_event: threading.Event | None = None,
    ) -> list[list[float]]:
        """Builds a symmetric ``K x K`` inter-component transition cost matrix.

        For ``K <= _EXACT_TSP_MAX_COMPONENTS`` (64), runs one multi-source
        Dijkstra per component over ``vadj_w``, symmetrizes finite pairs with
        ``min(c_ij, c_ji)`` to prevent float ULP asymmetry, and scores unreachable
        gaps above ``jump_base = max_finite * 2.0 + _UNREACHABLE_PAIR_PENALTY``
        so walkable corridors always group before open jumps. For ``K > 64``,
        falls back to Euclidean centroid distances to bound runtime.

        Args:
            blocks: Connected component pixel sets.
            centroids: Precomputed ``(cx, cy)`` centroids aligned with ``blocks``.
            vadj_w: Weighted vertex adjacency map.
            block_ccs: Optional precomputed component connectivity sets.
            cancel_event: Optional cooperative cancellation event.

        Returns:
            Symmetric ``K x K`` float matrix of pairwise transition costs.
        """
        k = len(blocks)
        if k > _EXACT_TSP_MAX_COMPONENTS:
            fallback: list[list[float]] = []
            for i in range(k):
                _check_cancelled(cancel_event)
                row: list[float] = []
                for j in range(k):
                    if i == j:
                        row.append(0.0)
                    else:
                        row.append(
                            math.hypot(
                                centroids[i][0] - centroids[j][0],
                                centroids[i][1] - centroids[j][1],
                            )
                        )
                fallback.append(row)
            return fallback

        if block_ccs is None:
            vertex_cc = cls._vertex_connected_components(vadj_w)
            block_ccs = cls._block_component_ids(blocks, vertex_cc)

        corner_to_comp: dict[tuple[int, int], int] = {}
        for comp_idx, blk in enumerate(blocks):
            for px in blk:
                for corner in _pixel_corners(px):
                    corner_to_comp[corner] = comp_idx

        walk_cost: list[list[float | None]] = [[None] * k for _ in range(k)]
        for i in range(k):
            _check_cancelled(cancel_event)
            target_count = sum(1 for j in range(k) if j != i and (block_ccs[i] & block_ccs[j]))
            if target_count <= 0:
                continue
            dist: dict[tuple[int, int], float] = {}
            heap: list[tuple[float, int, int, tuple[int, int]]] = []
            for px in sorted(blocks[i], key=lambda p: (p[1], p[0])):
                for corner in _pixel_corners(px):
                    if corner not in vadj_w or corner in dist:
                        continue
                    dist[corner] = 0.0
                    heapq.heappush(heap, (0.0, corner[1], corner[0], corner))

            found = 0
            while heap and found < target_count:
                d, _, _, u = heapq.heappop(heap)
                if d > dist.get(u, float("inf")):
                    continue
                comp_j = corner_to_comp.get(u)
                if comp_j is not None and comp_j != i and walk_cost[i][comp_j] is None:
                    walk_cost[i][comp_j] = d
                    found += 1
                    if found >= target_count:
                        break
                for v, w in vadj_w.get(u, ()):
                    nd = d + w
                    if nd < dist.get(v, float("inf")):
                        dist[v] = nd
                        heapq.heappush(heap, (nd, v[1], v[0], v))

        # Symmetrize finite pairs to eliminate float-addition ULP asymmetry,
        # then place unwalkable jumps strictly above every walkable path cost.
        max_finite = 0.0
        for i in range(k):
            for j in range(i + 1, k):
                c_ij = walk_cost[i][j]
                c_ji = walk_cost[j][i]
                if c_ij is not None and c_ji is not None:
                    sym: float | None = min(c_ij, c_ji)
                else:
                    sym = c_ij if c_ij is not None else c_ji
                walk_cost[i][j] = walk_cost[j][i] = sym
                if sym is not None and sym > max_finite:
                    max_finite = sym

        jump_base = max_finite * 2.0 + _UNREACHABLE_PAIR_PENALTY
        matrix: list[list[float]] = [[0.0] * k for _ in range(k)]
        for i in range(k):
            for j in range(i + 1, k):
                wc = walk_cost[i][j]
                if wc is not None:
                    cost = wc
                else:
                    cost = jump_base + math.hypot(
                        centroids[i][0] - centroids[j][0],
                        centroids[i][1] - centroids[j][1],
                    )
                matrix[i][j] = matrix[j][i] = cost
        return matrix

    @classmethod
    def _order_components_open_tsp(
        cls,
        blocks: list[set[tuple[int, int]]],
        vadj_w: dict[tuple[int, int], list[tuple[tuple[int, int], float]]],
        block_ccs: list[set[int]] | None = None,
        *,
        cancel_event: threading.Event | None = None,
    ) -> list[int]:
        """Globally orders disconnected islands via Open-TSP (multi-start NN + Open 2-Opt).

        Uses multi-start Nearest Neighbor for ``K <= _MULTI_START_TSP_MAX_COMPONENTS``
        (32) or a single top-left start otherwise, refines with full Open 2-Opt
        (prefix, suffix, and interior reversals), and orients the final path so
        its start centroid lies closer to ``(0, 0)``.

        Args:
            blocks: Disconnected same-color pixel components.
            vadj_w: Weighted vertex adjacency map for inter-component bridge costs.
            block_ccs: Optional precomputed component connectivity sets.
            cancel_event: Optional cooperative cancellation event.

        Returns:
            Ordered list of component indices into ``blocks``.
        """
        _check_cancelled(cancel_event)
        k = len(blocks)
        if k <= 1:
            return list(range(k))

        centroids = _component_centroids(blocks)
        cost_matrix = cls._build_component_cost_matrix(
            blocks, centroids, vadj_w, block_ccs=block_ccs, cancel_event=cancel_event
        )

        if k <= _MULTI_START_TSP_MAX_COMPONENTS:
            starts = list(range(k))
        else:
            top_left_idx = min(
                range(k),
                key=lambda i: (
                    centroids[i][0] ** 2 + centroids[i][1] ** 2,
                    centroids[i][1],
                    centroids[i][0],
                    i,
                ),
            )
            starts = [top_left_idx]

        best_tour: list[int] = []
        best_cost = float("inf")
        for start in starts:
            _check_cancelled(cancel_event)
            tour = [start]
            unvisited = set(range(k))
            unvisited.remove(start)
            cur = start
            total = 0.0
            while unvisited:
                nxt = min(
                    unvisited,
                    key=lambda j: (cost_matrix[cur][j], centroids[j][1], centroids[j][0], j),
                )
                total += cost_matrix[cur][nxt]
                tour.append(nxt)
                unvisited.remove(nxt)
                cur = nxt
            if total < best_cost - _FLOAT_EPSILON:
                best_cost = total
                best_tour = tour

        # Full Open 2-Opt refinement (prefix, suffix, and interior reversals).
        max_tsp_iters = 50
        for _ in range(max_tsp_iters):
            _check_cancelled(cancel_event)
            improved = False
            for b in range(1, k - 1):
                gain = (
                    cost_matrix[best_tour[b]][best_tour[b + 1]]
                    - cost_matrix[best_tour[0]][best_tour[b + 1]]
                )
                if gain > _FLOAT_EPSILON:
                    best_tour[: b + 1] = reversed(best_tour[: b + 1])
                    improved = True

            for a in range(k - 2):
                gain = (
                    cost_matrix[best_tour[a]][best_tour[a + 1]]
                    - cost_matrix[best_tour[a]][best_tour[-1]]
                )
                if gain > _FLOAT_EPSILON:
                    best_tour[a + 1 :] = reversed(best_tour[a + 1 :])
                    improved = True

            for a in range(k - 2):
                row_a = cost_matrix[best_tour[a]]
                row_a1 = cost_matrix[best_tour[a + 1]]
                cur_a_a1 = row_a[best_tour[a + 1]]
                for b in range(a + 2, k - 1):
                    old_pair = cur_a_a1 + cost_matrix[best_tour[b]][best_tour[b + 1]]
                    new_pair = row_a[best_tour[b]] + row_a1[best_tour[b + 1]]
                    if new_pair < old_pair - _FLOAT_EPSILON:
                        best_tour[a + 1 : b + 1] = reversed(best_tour[a + 1 : b + 1])
                        # Refresh row_a1 immediately because best_tour[a + 1] just changed;
                        # otherwise later b iterations score against the pre-reversal component.
                        row_a1 = cost_matrix[best_tour[a + 1]]
                        cur_a_a1 = row_a[best_tour[a + 1]]
                        improved = True

            if not improved:
                break

        start_c = centroids[best_tour[0]]
        end_c = centroids[best_tour[-1]]
        if (end_c[0] ** 2 + end_c[1] ** 2, end_c[1], end_c[0]) < (
            start_c[0] ** 2 + start_c[1] ** 2,
            start_c[1],
            start_c[0],
        ):
            best_tour.reverse()

        return best_tour

    def _plan_component_portals(
        self,
        blocks: list[set[tuple[int, int]]],
        comp_order: list[int],
        vadj_w: dict[tuple[int, int], list[tuple[tuple[int, int], float]]],
        block_ccs: list[set[int]] | None = None,
        *,
        cancel_event: threading.Event | None = None,
    ) -> list[tuple[int, int] | None]:
        """Plans initial exit portal hints between consecutive ordered components.

        For each consecutive pair ``(b_curr, b_next)``, chooses the source pixel
        of the cheapest Dijkstra bridge if walkable, else the closest Euclidean
        pair (when ``|b_curr| * |b_next| <= _PORTAL_EXACT_PAIR_PRODUCT_LIMIT``)
        or the pixel nearest ``b_next``'s centroid. Entry pixels are resolved
        dynamically in ``optimize_route`` once the preceding component finishes.

        Args:
            blocks: Connected component pixel sets.
            comp_order: Component visitation order from ``_order_components_open_tsp``.
            vadj_w: Weighted vertex adjacency map.
            block_ccs: Optional precomputed component connectivity sets.
            cancel_event: Optional cooperative cancellation event.

        Returns:
            List aligned with ``comp_order`` giving each component's exit hint
            pixel (or None for the final component).
        """
        n_comps = len(comp_order)
        portals_exit: list[tuple[int, int] | None] = [None] * n_comps

        for idx in range(n_comps - 1):
            _check_cancelled(cancel_event)
            curr_idx = comp_order[idx]
            next_idx = comp_order[idx + 1]
            b_curr = blocks[curr_idx]
            b_next = blocks[next_idx]

            reachable = (
                True if block_ccs is None else bool(block_ccs[curr_idx] & block_ccs[next_idx])
            )
            res = None
            if reachable:
                target_corner_map = _build_target_corner_map(b_next)
                res = _dijkstra_to_targets(vadj_w, b_curr, target_corner_map)
            if res is not None:
                _, _, vpath = res
                vx, vy = vpath[0]
                owner_candidates = (
                    (vx, vy),
                    (vx - 1, vy),
                    (vx, vy - 1),
                    (vx - 1, vy - 1),
                )
                portals_exit[idx] = min(
                    (p for p in owner_candidates if p in b_curr),
                    key=lambda p: (p[1], p[0]),
                )
                continue

            if len(b_curr) * len(b_next) <= _PORTAL_EXACT_PAIR_PRODUCT_LIMIT:
                best_key: tuple[int, int, int] | None = None
                best_exit: tuple[int, int] | None = None
                for p1 in b_curr:
                    for p2 in b_next:
                        dist2 = (p1[0] - p2[0]) ** 2 + (p1[1] - p2[1]) ** 2
                        cand_key = (dist2, p1[1], p1[0])
                        if best_key is None or cand_key < best_key:
                            best_key = cand_key
                            best_exit = p1
                portals_exit[idx] = best_exit
            else:
                c2_x = sum(x for x, _ in b_next) / len(b_next)
                c2_y = sum(y for _, y in b_next) / len(b_next)
                portals_exit[idx] = min(
                    b_curr,
                    key=lambda p: ((p[0] - c2_x) ** 2 + (p[1] - c2_y) ** 2, p[1], p[0]),
                )

        return portals_exit

    @classmethod
    def _optimize_component_order(
        cls,
        order: list[tuple[int, int]],
        vadj: dict[tuple[int, int], set[tuple[int, int]]],
        fixed_start: bool = False,
        fixed_end: bool = False,
        max_iters: int = 30,
        *,
        cancel_event: threading.Event | None = None,
    ) -> list[tuple[int, int]]:
        """Refines an intra-component pixel order via Open 2-Opt and Or-Opt chain splicing.

        Transition cost ``sc(a, b)`` is ``0.0`` (orthogonal), ``0.3`` (diagonal), or
        ``bfs_dist + 1.5`` (bridge initiation penalty plus corner BFS steps).

        Args:
            order: Initial component visitation order.
            vadj: Unweighted same-component vertex adjacency map.
            fixed_start: When True, pin ``order[0]`` (e.g., an incoming bridge
                entry pixel from the preceding component).
            fixed_end: When True, pin ``order[-1]``.
            max_iters: Maximum alternating 2-Opt / Or-Opt refinement passes.
            cancel_event: Optional cooperative cancellation event.

        Returns:
            Refined pixel visitation order.
        """
        _check_cancelled(cancel_event)
        if len(order) <= 2:
            return list(order)

        work = list(order)
        pos: dict[tuple[int, int], int] = {px: idx for idx, px in enumerate(work)}
        bfs_cache: dict[tuple[tuple[int, int], tuple[int, int]], int | None] = {}

        for _ in range(max_iters):
            _check_cancelled(cancel_event)
            improved_2opt = _run_2opt_pass(
                work, pos, vadj, bfs_cache, fixed_start, fixed_end, cancel_event=cancel_event
            )
            improved_or = _run_or_opt_pass(
                work, pos, vadj, bfs_cache, fixed_start, fixed_end, cancel_event=cancel_event
            )
            if not (improved_2opt or improved_or):
                break

        return work

    def optimize_route(
        self,
        color: int,
        rects: Sequence[Rect],
        covered_colors: Collection[int] | None = None,
        allow_foreign_bridges: bool = False,
        *,
        cancel_event: threading.Event | None = None,
    ) -> list[Shape]:
        """Orders pixel ``Rect`` shapes into a low-jump route with connecting ``Path``s.

        Runs a three-stage single-needle route optimizer:
        1. Builds a stitch-order-aware bridge graph (skipped when only one
           8-connected component exists).
        2. Orders disconnected components globally via Open-TSP and plans exit
           portal hints.
        3. Resolves each realized inter-component bridge sequentially, traverses
           each component via orthogonal-first Warnsdorff + Open 2-Opt / Or-Opt,
           and emits simplified corner-BFS ``Path``s across any residual gaps.

        Args:
            color: Target 24-bit RGB color used for bridge path weights.
            rects: Unordered pixel rectangles sharing ``color``.
            covered_colors: Colors belonging to later-stitched partitions under
                which travel stitches can be safely buried.
            allow_foreign_bridges: When True, allow bridges over already-stitched
                opaque pixels weighted by CIEDE2000 delta-E. Defaults to False.
            cancel_event: Optional cooperative cancellation event.

        Returns:
            Ordered sequence of ``Rect`` and ``Path`` shapes.

        Raises:
            ParseCancelledError: If ``cancel_event`` is set during routing.
        """
        _check_cancelled(cancel_event)
        if not rects:
            return []

        pixel_coords = {(rect.x, rect.y) for rect in rects}
        unvisited = set(pixel_coords)
        raw_blocks: list[set[tuple[int, int]]] = []
        while unvisited:
            _check_cancelled(cancel_event)
            seed = unvisited.pop()
            comp = {seed}
            queue: deque[tuple[int, int]] = deque([seed])
            while queue:
                px, py = queue.popleft()
                for dx, dy in _ALL_8_DIRS:
                    nb = (px + dx, py + dy)
                    if nb in unvisited:
                        unvisited.remove(nb)
                        comp.add(nb)
                        queue.append(nb)
            raw_blocks.append(comp)

        blocks = sorted(raw_blocks, key=min)
        if not blocks:
            return []

        if len(blocks) == 1:
            # Skip building the full-image weighted bridge graph for single-island routes.
            comp_order = [0]
            portals_exit: list[tuple[int, int] | None] = [None]
            vadj_w: dict[tuple[int, int], list[tuple[tuple[int, int], float]]] = {}
            block_ccs: list[set[int]] | None = None
        else:
            vadj_w = self._build_weighted_vertex_adj(
                color,
                covered_colors=covered_colors,
                allow_foreign_bridges=allow_foreign_bridges,
                cancel_event=cancel_event,
            )
            vertex_cc = self._vertex_connected_components(vadj_w)
            block_ccs = self._block_component_ids(blocks, vertex_cc)
            comp_order = self._order_components_open_tsp(
                blocks, vadj_w, block_ccs=block_ccs, cancel_event=cancel_event
            )
            portals_exit = self._plan_component_portals(
                blocks, comp_order, vadj_w, block_ccs=block_ccs, cancel_event=cancel_event
            )

        shapes: list[Shape] = []
        entry_pixel: tuple[int, int] | None = None
        prev_last_px: tuple[int, int] | None = None

        for idx, comp_idx in enumerate(comp_order):
            _check_cancelled(cancel_event)
            blk = blocks[comp_idx]

            if idx > 0 and prev_last_px is not None:
                # Resolve the incoming bridge from the *realized* previous exit pixel so
                # the emitted Path endpoint and pinned entry_pixel (fixed_start=True) match.
                prev_comp_idx = comp_order[idx - 1]
                reachable = (
                    True
                    if block_ccs is None
                    else bool(block_ccs[prev_comp_idx] & block_ccs[comp_idx])
                )
                bridge_res = None
                if reachable:
                    target_corner_map = _build_target_corner_map(blk)
                    bridge_res = _dijkstra_to_targets(vadj_w, [prev_last_px], target_corner_map)
                if bridge_res is not None:
                    _, entry_pixel, vpath = bridge_res
                    if len(vpath) >= 2:
                        shapes.append(Path(self.simplify_path_to_points(vpath)))
                else:
                    entry_pixel = min(
                        blk,
                        key=lambda p: (
                            (p[0] - prev_last_px[0]) ** 2 + (p[1] - prev_last_px[1]) ** 2,
                            p[1],
                            p[0],
                        ),
                    )

            exit_pixel = portals_exit[idx]
            # Clear conflicting exit hint so Stage 3 never defers entry_pixel.
            if exit_pixel == entry_pixel and len(blk) > 1:
                exit_pixel = None

            vadj_same = _build_same_color_vertex_adj(blk)
            initial_order = _build_initial_component_order(
                blk, vadj_same, entry_pixel=entry_pixel, exit_pixel=exit_pixel
            )
            opt_order = self._optimize_component_order(
                initial_order,
                vadj_same,
                fixed_start=(idx > 0),
                fixed_end=False,
                cancel_event=cancel_event,
            )

            for step_idx, px in enumerate(opt_order):
                if step_idx > 0:
                    prev_px = opt_order[step_idx - 1]
                    if max(abs(px[0] - prev_px[0]), abs(px[1] - prev_px[1])) > 1:
                        # Convert 4-corner BFS vpath directly via simplify_path_to_points
                        # because remove_redundant_points_from_start_and_end_nodes
                        # assumes top-left coords.
                        vpath_res = _bfs_vertex_path_to_targets(vadj_same, prev_px, {px})
                        if vpath_res is not None:
                            _, _, intra_vpath = vpath_res
                            if len(intra_vpath) >= 2:
                                shapes.append(Path(self.simplify_path_to_points(intra_vpath)))
                shapes.append(Rect(px[0], px[1]))

            prev_last_px = opt_order[-1]

        return shapes
