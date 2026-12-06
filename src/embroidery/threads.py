# Pixem
# Copyright 2025 - Ricardo Quesada

"""Built-in Brother PEC 64-color thread chart and CIEDE2000 color matcher.

Matches arbitrary Pixem hex colors against the Brother PEC palette or a custom
thread chart. Uses CIEDE2000 perceptual color distance with bounded caching.
"""

import re
from collections.abc import Sequence
from functools import lru_cache

from coloraide import Color

from .model import ThreadSpec

_HEX_3_RE = re.compile(r"^#?([0-9a-fA-F]{3})$")
_HEX_6_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
_HEX_8_RE = re.compile(r"^#?[0-9a-fA-F]{2}([0-9a-fA-F]{6})$")

# Exact 64-color Brother PEC thread chart matching pystitch.EmbThreadPec.get_thread_set()[1..64].
BROTHER_PEC_THREADS: tuple[ThreadSpec, ...] = (
    ThreadSpec("#0e1f7c", (14, 31, 124), "Prussian Blue", "1", "Brother", "PEC"),
    ThreadSpec("#0a55a3", (10, 85, 163), "Blue", "2", "Brother", "PEC"),
    ThreadSpec("#008777", (0, 135, 119), "Teal Green", "3", "Brother", "PEC"),
    ThreadSpec("#4b6baf", (75, 107, 175), "Cornflower Blue", "4", "Brother", "PEC"),
    ThreadSpec("#ed171f", (237, 23, 31), "Red", "5", "Brother", "PEC"),
    ThreadSpec("#d15c00", (209, 92, 0), "Reddish Brown", "6", "Brother", "PEC"),
    ThreadSpec("#913697", (145, 54, 151), "Magenta", "7", "Brother", "PEC"),
    ThreadSpec("#e49acb", (228, 154, 203), "Light Lilac", "8", "Brother", "PEC"),
    ThreadSpec("#915fac", (145, 95, 172), "Lilac", "9", "Brother", "PEC"),
    ThreadSpec("#9ed67d", (158, 214, 125), "Mint Green", "10", "Brother", "PEC"),
    ThreadSpec("#e8a900", (232, 169, 0), "Deep Gold", "11", "Brother", "PEC"),
    ThreadSpec("#feba35", (254, 186, 53), "Orange", "12", "Brother", "PEC"),
    ThreadSpec("#ffff00", (255, 255, 0), "Yellow", "13", "Brother", "PEC"),
    ThreadSpec("#70bc1f", (112, 188, 31), "Lime Green", "14", "Brother", "PEC"),
    ThreadSpec("#ba9800", (186, 152, 0), "Brass", "15", "Brother", "PEC"),
    ThreadSpec("#a8a8a8", (168, 168, 168), "Silver", "16", "Brother", "PEC"),
    ThreadSpec("#7d6f00", (125, 111, 0), "Russet Brown", "17", "Brother", "PEC"),
    ThreadSpec("#ffffb3", (255, 255, 179), "Cream Brown", "18", "Brother", "PEC"),
    ThreadSpec("#4f5556", (79, 85, 86), "Pewter", "19", "Brother", "PEC"),
    ThreadSpec("#000000", (0, 0, 0), "Black", "20", "Brother", "PEC"),
    ThreadSpec("#0b3d91", (11, 61, 145), "Ultramarine", "21", "Brother", "PEC"),
    ThreadSpec("#770176", (119, 1, 118), "Royal Purple", "22", "Brother", "PEC"),
    ThreadSpec("#293133", (41, 49, 51), "Dark Gray", "23", "Brother", "PEC"),
    ThreadSpec("#2a1301", (42, 19, 1), "Dark Brown", "24", "Brother", "PEC"),
    ThreadSpec("#f64a8a", (246, 74, 138), "Deep Rose", "25", "Brother", "PEC"),
    ThreadSpec("#b27624", (178, 118, 36), "Light Brown", "26", "Brother", "PEC"),
    ThreadSpec("#fcbbc5", (252, 187, 197), "Salmon Pink", "27", "Brother", "PEC"),
    ThreadSpec("#fe370f", (254, 55, 15), "Vermilion", "28", "Brother", "PEC"),
    ThreadSpec("#f0f0f0", (240, 240, 240), "White", "29", "Brother", "PEC"),
    ThreadSpec("#6a1c8a", (106, 28, 138), "Violet", "30", "Brother", "PEC"),
    ThreadSpec("#a8ddc4", (168, 221, 196), "Seacrest", "31", "Brother", "PEC"),
    ThreadSpec("#2584bb", (37, 132, 187), "Sky Blue", "32", "Brother", "PEC"),
    ThreadSpec("#feb343", (254, 179, 67), "Pumpkin", "33", "Brother", "PEC"),
    ThreadSpec("#fff36b", (255, 243, 107), "Cream Yellow", "34", "Brother", "PEC"),
    ThreadSpec("#d0a660", (208, 166, 96), "Khaki", "35", "Brother", "PEC"),
    ThreadSpec("#d15400", (209, 84, 0), "Clay Brown", "36", "Brother", "PEC"),
    ThreadSpec("#66ba49", (102, 186, 73), "Leaf Green", "37", "Brother", "PEC"),
    ThreadSpec("#134a46", (19, 74, 70), "Peacock Blue", "38", "Brother", "PEC"),
    ThreadSpec("#878787", (135, 135, 135), "Gray", "39", "Brother", "PEC"),
    ThreadSpec("#d8ccc6", (216, 204, 198), "Warm Gray", "40", "Brother", "PEC"),
    ThreadSpec("#435607", (67, 86, 7), "Dark Olive", "41", "Brother", "PEC"),
    ThreadSpec("#fdd9de", (253, 217, 222), "Flesh Pink", "42", "Brother", "PEC"),
    ThreadSpec("#f993bc", (249, 147, 188), "Pink", "43", "Brother", "PEC"),
    ThreadSpec("#003822", (0, 56, 34), "Deep Green", "44", "Brother", "PEC"),
    ThreadSpec("#b2afd4", (178, 175, 212), "Lavender", "45", "Brother", "PEC"),
    ThreadSpec("#686ab0", (104, 106, 176), "Wisteria Violet", "46", "Brother", "PEC"),
    ThreadSpec("#efe3b9", (239, 227, 185), "Beige", "47", "Brother", "PEC"),
    ThreadSpec("#f73866", (247, 56, 102), "Carmine", "48", "Brother", "PEC"),
    ThreadSpec("#b54b64", (181, 75, 100), "Amber Red", "49", "Brother", "PEC"),
    ThreadSpec("#132b1a", (19, 43, 26), "Olive Green", "50", "Brother", "PEC"),
    ThreadSpec("#c70156", (199, 1, 86), "Dark Fuchsia", "51", "Brother", "PEC"),
    ThreadSpec("#fe9e32", (254, 158, 50), "Tangerine", "52", "Brother", "PEC"),
    ThreadSpec("#a8deeb", (168, 222, 235), "Light Blue", "53", "Brother", "PEC"),
    ThreadSpec("#00673e", (0, 103, 62), "Emerald Green", "54", "Brother", "PEC"),
    ThreadSpec("#4e2990", (78, 41, 144), "Purple", "55", "Brother", "PEC"),
    ThreadSpec("#2f7e20", (47, 126, 32), "Moss Green", "56", "Brother", "PEC"),
    ThreadSpec("#ffcccc", (255, 204, 204), "Flesh Pink", "57", "Brother", "PEC"),
    ThreadSpec("#ffd911", (255, 217, 17), "Harvest Gold", "58", "Brother", "PEC"),
    ThreadSpec("#095ba6", (9, 91, 166), "Electric Blue", "59", "Brother", "PEC"),
    ThreadSpec("#f0f970", (240, 249, 112), "Lemon Yellow", "60", "Brother", "PEC"),
    ThreadSpec("#e3f35b", (227, 243, 91), "Fresh Green", "61", "Brother", "PEC"),
    ThreadSpec("#ff9900", (255, 153, 0), "Orange", "62", "Brother", "PEC"),
    ThreadSpec("#fff08d", (255, 240, 141), "Cream Yellow", "63", "Brother", "PEC"),
    ThreadSpec("#ffc8c8", (255, 200, 200), "Applique", "64", "Brother", "PEC"),
)


def normalize_hex_color(hex_color: str) -> str:
    """Normalize ``#RGB``, ``#RRGGBB``, or ``#AARRGGBB`` into lowercase ``#rrggbb``.

    Args:
        hex_color: Hex color string with or without a leading ``#``.

    Returns:
        Canonical lowercase ``#rrggbb`` color string.

    Raises:
        ValueError: If ``hex_color`` does not match 3, 6, or 8 hex digits.

    Example:
        >>> normalize_hex_color("#FF8000")
        '#ff8000'
        >>> normalize_hex_color("abc")
        '#aabbcc'
    """
    text = hex_color.strip()
    if m6 := _HEX_6_RE.match(text):
        return f"#{m6.group(1).lower()}"
    if m3 := _HEX_3_RE.match(text):
        expanded = "".join(ch * 2 for ch in m3.group(1).lower())
        return f"#{expanded}"
    if m8 := _HEX_8_RE.match(text):
        # Drop the leading alpha byte so #AARRGGBB maps to opaque #rrggbb thread color.
        return f"#{m8.group(1).lower()}"
    raise ValueError(f"Invalid hex color string: {hex_color!r}")


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    """Parse a hex color string into an ``(r, g, b)`` integer tuple.

    Args:
        hex_color: Hex color string accepted by :func:`normalize_hex_color`.

    Returns:
        Tuple of integer channels ``(red, green, blue)`` in ``0..255``.

    Raises:
        ValueError: If ``hex_color`` is not a valid hex color string.
    """
    norm = normalize_hex_color(hex_color)
    return (int(norm[1:3], 16), int(norm[3:5], 16), int(norm[5:7], 16))


@lru_cache(maxsize=1024)
def _match_default_pec_cached(norm_hex: str) -> ThreadSpec:
    """Find the nearest Brother PEC thread using a bounded module-level LRU cache."""
    # Keep cache at module level so ThreadMatcher instances stay lightweight and garbage-collectible.
    target = Color(norm_hex)
    best_spec = BROTHER_PEC_THREADS[0]
    best_de = float("inf")
    for spec, chart_color in _PEC_CHART_COLORS:
        de = target.delta_e(chart_color, method="2000")
        if de < best_de:
            best_de = de
            best_spec = spec
    return best_spec


_PEC_CHART_COLORS: tuple[tuple[ThreadSpec, Color], ...] = tuple(
    (spec, Color(spec.hex_color)) for spec in BROTHER_PEC_THREADS
)


class ThreadMatcher:
    """CIEDE2000 thread matcher for Brother PEC or custom thread charts.

    Uses a bounded 1024-entry cache per custom chart or the shared module LRU
    cache for ``BROTHER_PEC_THREADS``.

    Example:
        >>> matcher = ThreadMatcher()
        >>> spec = matcher.match("#ee1122")
        >>> spec.brand
        'Brother'
    """

    def __init__(self, chart: Sequence[ThreadSpec] = BROTHER_PEC_THREADS) -> None:
        """Initializes the matcher with a non-empty thread chart.

        Args:
            chart: Ordered sequence of candidate ``ThreadSpec`` entries.

        Raises:
            ValueError: If ``chart`` is empty.
        """
        if not chart:
            raise ValueError("chart must contain at least one ThreadSpec")
        self._is_default_pec = chart is BROTHER_PEC_THREADS
        self._chart = BROTHER_PEC_THREADS if self._is_default_pec else tuple(chart)
        self._chart_colors = (
            _PEC_CHART_COLORS
            if self._is_default_pec
            else tuple((spec, Color(spec.hex_color)) for spec in self._chart)
        )
        self._custom_cache: dict[str, ThreadSpec] = {}

    def _lookup_cached(self, norm_hex: str) -> ThreadSpec:
        """Return the closest chart ``ThreadSpec`` for a normalized hex string."""
        if self._is_default_pec:
            return _match_default_pec_cached(norm_hex)
        cached = self._custom_cache.get(norm_hex)
        if cached is not None:
            return cached
        target = Color(norm_hex)
        best_spec = self._chart[0]
        best_de = float("inf")
        for spec, chart_color in self._chart_colors:
            de = target.delta_e(chart_color, method="2000")
            if de < best_de:
                best_de = de
                best_spec = spec
        # Bound custom cache size without keeping unbounded per-instance LRU state.
        if len(self._custom_cache) >= 1024:
            self._custom_cache.clear()
        self._custom_cache[norm_hex] = best_spec
        return best_spec

    def match(self, hex_color: str, preserve_color: bool = False) -> ThreadSpec:
        """Return the nearest chart thread via CIEDE2000 perceptual distance.

        Args:
            hex_color: Target design color string (``#RGB``, ``#RRGGBB``, or ``#AARRGGBB``).
            preserve_color: If True, keep the normalized input RGB/hex while
                copying catalog metadata from the nearest chart thread.

        Returns:
            Matched ``ThreadSpec`` entry.

        Raises:
            ValueError: If ``hex_color`` is invalid.
        """
        norm_hex = normalize_hex_color(hex_color)
        chart_spec = self._lookup_cached(norm_hex)
        if not preserve_color:
            return chart_spec
        return ThreadSpec(
            hex_color=norm_hex,
            rgb=hex_to_rgb(norm_hex),
            name=chart_spec.name,
            catalog_number=chart_spec.catalog_number,
            brand=chart_spec.brand,
            chart=chart_spec.chart,
        )
