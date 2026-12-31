# Pixem
# Copyright 2025 - Ricardo Quesada

"""Built-in and custom embroidery thread charts and CIEDE2000 color matcher.

Provides the 64-color Brother PEC chart, 10 additional built-in manufacturer
palettes (including Isacord Polyester, Floriani Polyester, Madeira, Sulky,
Robison-Anton, Brother Embroidery, Janome, and DMC), GIMP/Inkscape/Ink/Stitch
``.gpl`` palette parsing, and bounded CIEDE2000 perceptual color matching.
"""

import json
import os
import re
import threading
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from coloraide import Color

from .model import ThreadSpec

_HEX_3_RE = re.compile(r"^#?([0-9a-fA-F]{3})$")
_HEX_6_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
_HEX_8_RE = re.compile(r"^#?[0-9a-fA-F]{2}([0-9a-fA-F]{6})$")
_GPL_COLOR_RE = re.compile(r"^(\d+)\s+(\d+)\s+(\d+)(?:\s+(.*))?$")
_GPL_SPLIT_RE = re.compile(r"(?:\t|\s{2,})+")
_CATALOG_TOKEN_RE = re.compile(r"^[A-Za-z]*\d[A-Za-z0-9._-]*$")
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

DEFAULT_THREAD_PALETTE_ID: str = "brother_pec"
_PALETTES_DIR: Path = Path(__file__).resolve().parent / "palettes"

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
    # Keep cache at module level so ThreadMatcher instances stay lightweight
    # and garbage-collectible.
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

    def __init__(self, chart: Sequence[ThreadSpec] = BROTHER_PEC_THREADS):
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

    @property
    def chart(self) -> tuple[ThreadSpec, ...]:
        """Ordered tuple of ``ThreadSpec`` entries matched by this instance."""
        return self._chart

    @classmethod
    def from_palette(cls, palette_id: str) -> "ThreadMatcher":
        """Returns a cached ``ThreadMatcher`` for a registered thread palette.

        Args:
            palette_id: Built-in or custom palette identifier.

        Returns:
            ``ThreadMatcher`` backed by ``palette_id``.

        Raises:
            ValueError: If ``palette_id`` is not registered.
        """
        return get_thread_matcher(palette_id)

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


@dataclass(frozen=True, slots=True)
class ThreadPaletteInfo:
    """Lightweight summary metadata describing a built-in or custom thread palette.

    Attributes:
        palette_id: Stable unique palette identifier (e.g., ``"isacord_polyester"``).
        display_name: Human-readable display label (e.g., ``"Isacord Polyester"``).
        brand: Manufacturer brand name.
        chart: Optional chart/line name (e.g., ``"Polyester"``), or None.
        color_count: Number of thread entries in the palette.
        is_builtin: True for built-in palettes, False for user-imported ``.gpl`` palettes.
        source_path: Optional source ``.gpl`` file path for custom palettes, or None.
    """

    palette_id: str
    display_name: str
    brand: str
    chart: str | None
    color_count: int
    is_builtin: bool = True
    source_path: str | None = None


@dataclass(frozen=True, slots=True)
class ThreadPalette:
    """Complete embroidery thread palette containing ordered ``ThreadSpec`` entries.

    Attributes:
        palette_id: Stable unique palette identifier.
        display_name: Human-readable display label.
        brand: Manufacturer brand name.
        chart: Optional chart/line name, or None.
        threads: Ordered tuple of ``ThreadSpec`` entries.
        is_builtin: True for built-in palettes, False for custom palettes.
        source_path: Optional source ``.gpl`` file path for custom palettes, or None.
    """

    palette_id: str
    display_name: str
    brand: str
    chart: str | None
    threads: tuple[ThreadSpec, ...]
    is_builtin: bool = True
    source_path: str | None = None

    @property
    def info(self) -> ThreadPaletteInfo:
        """Summary ``ThreadPaletteInfo`` descriptor for this palette."""
        return ThreadPaletteInfo(
            palette_id=self.palette_id,
            display_name=self.display_name,
            brand=self.brand,
            chart=self.chart,
            color_count=len(self.threads),
            is_builtin=self.is_builtin,
            source_path=self.source_path,
        )


BUILTIN_PALETTE_INFOS: tuple[ThreadPaletteInfo, ...] = (
    ThreadPaletteInfo(DEFAULT_THREAD_PALETTE_ID, "Brother PEC", "Brother", "PEC", 64),
    ThreadPaletteInfo("brother_embroidery", "Brother Embroidery", "Brother", "Embroidery", 61),
    ThreadPaletteInfo("brother_kit_12", "Brother Kit (12 Colors)", "Brother", "Embroidery", 12),
    ThreadPaletteInfo("brother_kit_22", "Brother Kit (22 Colors)", "Brother", "Embroidery", 22),
    ThreadPaletteInfo("brother_kit_40", "Brother Kit (40 Colors)", "Brother", "Embroidery", 40),
    ThreadPaletteInfo("isacord_polyester", "Isacord Polyester", "Isacord", "Polyester", 398),
    ThreadPaletteInfo("floriani_polyester", "Floriani Polyester", "Floriani", "Polyester", 286),
    ThreadPaletteInfo("madeira_polyneon", "Madeira Polyneon", "Madeira", "Polyneon", 349),
    ThreadPaletteInfo("madeira_rayon", "Madeira Classic Rayon", "Madeira", "Classic Rayon", 357),
    ThreadPaletteInfo("sulky_rayon", "Sulky Rayon", "Sulky", "Rayon", 289),
    ThreadPaletteInfo(
        "robison_anton_polyester", "Robison-Anton Polyester", "Robison-Anton", "Polyester", 452
    ),
    ThreadPaletteInfo("robison_anton_rayon", "Robison-Anton Rayon", "Robison-Anton", "Rayon", 419),
    ThreadPaletteInfo("janome", "Janome", "Janome", "Janome", 78),
    ThreadPaletteInfo("dmc", "DMC Cotton", "DMC", "Cotton", 458),
)

# Official Brother Embroidery physical thread box catalog numbers (derived from
# brother_embroidery.json to avoid duplicating RGB or thread-name tables).
_BROTHER_KIT_12_NUMBERS: tuple[str, ...] = (
    "001",
    "017",
    "085",
    "124",
    "208",
    "214",
    "339",
    "405",
    "507",
    "612",
    "800",
    "900",
)
_BROTHER_KIT_22_NUMBERS: tuple[str, ...] = (
    "126",
    "202",
    "206",
    "330",
    "333",
    "337",
    "348",
    "399",
    "406",
    "415",
    "509",
    "517",
    "519",
    "542",
    "607",
    "613",
    "804",
    "807",
    "808",
    "812",
    "817",
    "869",
)
_BROTHER_KIT_40_NUMBERS: tuple[str, ...] = (
    "001",
    "005",
    "007",
    "010",
    "017",
    "019",
    "027",
    "030",
    "058",
    "070",
    "079",
    "085",
    "086",
    "107",
    "124",
    "205",
    "208",
    "209",
    "214",
    "307",
    "323",
    "328",
    "339",
    "348",
    "405",
    "420",
    "502",
    "507",
    "513",
    "515",
    "534",
    "612",
    "614",
    "620",
    "704",
    "707",
    "800",
    "810",
    "843",
    "900",
)
_BUILTIN_KIT_DEFINITIONS: Mapping[str, tuple[str, tuple[str, ...]]] = MappingProxyType(
    {
        "brother_kit_12": ("brother_embroidery", _BROTHER_KIT_12_NUMBERS),
        "brother_kit_22": ("brother_embroidery", _BROTHER_KIT_22_NUMBERS),
        "brother_kit_40": ("brother_embroidery", _BROTHER_KIT_40_NUMBERS),
    }
)

_BUILTIN_PALETTE_INFO_BY_ID: Mapping[str, ThreadPaletteInfo] = MappingProxyType(
    {info.palette_id: info for info in BUILTIN_PALETTE_INFOS}
)

_REGISTRY_LOCK = threading.RLock()
_BUILTIN_PALETTE_CACHE: dict[str, ThreadPalette] = {}
_CUSTOM_PALETTES: dict[str, ThreadPalette] = {}
_MATCHER_CACHE: dict[str, ThreadMatcher] = {}


def format_thread_catalog(
    thread: ThreadSpec,
    *,
    require_catalog_number: bool = False,
) -> str:
    """Formats thread brand, catalog number, and chart cleanly for UI and reports.

    Args:
        thread: Source ``ThreadSpec`` metadata.
        require_catalog_number: When True, return an empty string if
            ``thread.catalog_number`` is missing or blank.

    Returns:
        Compact human-readable catalog string (e.g., ``"Isacord #0015 (Polyester)"``),
        or ``""`` when ``require_catalog_number`` is True and no catalog number
        is set.
    """
    brand = (thread.brand or "").strip()
    catalog = (thread.catalog_number or "").strip()
    chart = (thread.chart or "").strip()

    if require_catalog_number and not catalog:
        return ""

    if brand and catalog:
        base = f"{brand} #{catalog}"
        if chart and chart.lower() not in brand.lower():
            return f"{base} ({chart})"
        return base
    if catalog:
        prefix = chart or "Thread"
        return f"{prefix} #{catalog}"
    if brand:
        return brand
    if chart:
        return f"{chart} Thread"
    return "Custom Thread"


def make_custom_palette_id(name: str) -> str:
    """Derives a stable ``custom:<slug>`` palette identifier from ``name``.

    Args:
        name: Human-readable palette or file stem name.

    Returns:
        Normalized identifier starting with ``"custom:"``.
    """
    ascii_text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = _SLUG_NON_ALNUM_RE.sub("_", ascii_text.strip().lower()).strip("_")
    return f"custom:{slug or 'palette'}"


def _split_gpl_name_and_catalog(rest: str, fallback_hex: str) -> tuple[str, str | None]:
    """Extracts ``(color_name, catalog_number)`` from a ``.gpl`` entry suffix."""
    cleaned = rest.strip()
    if not cleaned:
        return fallback_hex.upper(), None

    chunks = [chunk.strip() for chunk in _GPL_SPLIT_RE.split(cleaned) if chunk.strip()]
    if len(chunks) >= 2:
        color_name = " ".join(" ".join(chunks[:-1]).split())
        catalog = chunks[-1]
        if color_name and catalog:
            return color_name, catalog

    tokens = cleaned.split()
    if len(tokens) >= 2 and _CATALOG_TOKEN_RE.match(tokens[-1]):
        return " ".join(tokens[:-1]), tokens[-1]

    return " ".join(tokens), None


def parse_gpl_palette(
    text: str,
    *,
    palette_id: str | None = None,
    default_name: str = "Custom Palette",
    source_path: str | None = None,
) -> ThreadPalette:
    """Parses a GIMP/Inkscape/Ink/Stitch ``.gpl`` palette string into a ``ThreadPalette``.

    Args:
        text: Full UTF-8 text contents of a ``.gpl`` palette file.
        palette_id: Optional explicit palette identifier, or None to derive one
            from the parsed palette name.
        default_name: Fallback display name when the ``Name:`` header is missing.
        source_path: Optional source filesystem path recorded on the palette.

    Returns:
        Parsed custom ``ThreadPalette`` with ``is_builtin=False``.

    Raises:
        ValueError: If the file lacks a valid ``GIMP Palette`` header, contains
            invalid RGB channels, or yields zero color entries.
    """
    lines = text.lstrip("\ufeff").splitlines()
    first_non_empty = next((line.strip() for line in lines if line.strip()), "")
    if not first_non_empty.lower().startswith("gimp palette"):
        raise ValueError("Invalid .gpl palette: missing 'GIMP Palette' header.")

    display_name = ""
    header_brand = ""
    header_chart: str | None = None
    threads: list[ThreadSpec] = []

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            comment_body = stripped.lstrip("#").strip()
            lowered = comment_body.lower()
            if lowered.startswith("brand:"):
                header_brand = comment_body.split(":", 1)[1].strip()
            elif lowered.startswith("chart:"):
                chart_val = comment_body.split(":", 1)[1].strip()
                header_chart = chart_val or None
            continue
        lowered_line = stripped.lower()
        if lowered_line.startswith(("gimp palette", "columns:")):
            continue
        if lowered_line.startswith("name:"):
            raw_name = stripped.split(":", 1)[1].strip()
            if raw_name.lower().startswith("ink/stitch:"):
                raw_name = raw_name.split(":", 1)[1].strip()
            display_name = raw_name
            continue

        match = _GPL_COLOR_RE.match(stripped)
        if not match:
            raise ValueError(f"Malformed .gpl color row: {raw_line!r}")

        r, g, b = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if not (0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255):
            raise ValueError(f"RGB channels out of 0..255 range in .gpl row: {raw_line!r}")

        norm_hex = f"#{r:02x}{g:02x}{b:02x}"
        rest = match.group(4) or ""
        color_name, catalog_number = _split_gpl_name_and_catalog(rest, norm_hex)
        threads.append(
            ThreadSpec(
                hex_color=norm_hex,
                rgb=(r, g, b),
                name=color_name,
                catalog_number=catalog_number,
                brand=header_brand or None,
                chart=header_chart,
            )
        )

    if not threads:
        raise ValueError("Palette contains zero color entries.")

    resolved_name = display_name or default_name.strip() or "Custom Palette"
    resolved_brand = header_brand or resolved_name
    resolved_id = palette_id or make_custom_palette_id(resolved_name)

    final_threads = tuple(
        ThreadSpec(
            hex_color=spec.hex_color,
            rgb=spec.rgb,
            name=spec.name,
            catalog_number=spec.catalog_number,
            brand=spec.brand or resolved_brand,
            chart=spec.chart,
        )
        for spec in threads
    )
    return ThreadPalette(
        palette_id=resolved_id,
        display_name=resolved_name,
        brand=resolved_brand,
        chart=header_chart,
        threads=final_threads,
        is_builtin=False,
        source_path=source_path,
    )


def load_gpl_palette(
    filepath: str | os.PathLike[str],
    *,
    palette_id: str | None = None,
) -> ThreadPalette:
    """Loads and parses a ``.gpl`` palette file from disk.

    Args:
        filepath: Path to the ``.gpl`` palette file.
        palette_id: Optional explicit palette identifier, or None to derive one.

    Returns:
        Parsed custom ``ThreadPalette``.

    Raises:
        OSError: If the file cannot be opened or read.
        ValueError: If the file contents are not a valid ``.gpl`` palette.
    """
    path = Path(filepath)
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        text = handle.read()
    return parse_gpl_palette(
        text,
        palette_id=palette_id,
        default_name=path.stem,
        source_path=str(path),
    )


def _load_builtin_palette(palette_id: str) -> ThreadPalette:
    """Loads a built-in palette from ``BROTHER_PEC_THREADS`` or packaged JSON."""
    if palette_id == DEFAULT_THREAD_PALETTE_ID:
        info = _BUILTIN_PALETTE_INFO_BY_ID[DEFAULT_THREAD_PALETTE_ID]
        return ThreadPalette(
            palette_id=info.palette_id,
            display_name=info.display_name,
            brand=info.brand,
            chart=info.chart,
            threads=BROTHER_PEC_THREADS,
            is_builtin=True,
        )

    info = _BUILTIN_PALETTE_INFO_BY_ID.get(palette_id)
    if info is None:
        raise ValueError(f"Unknown built-in thread palette: {palette_id!r}")

    kit_def = _BUILTIN_KIT_DEFINITIONS.get(palette_id)
    if kit_def is not None:
        base_id, catalog_numbers = kit_def
        base_palette = _BUILTIN_PALETTE_CACHE.get(base_id)
        if base_palette is None:
            base_palette = _load_builtin_palette(base_id)
            _BUILTIN_PALETTE_CACHE[base_id] = base_palette
        by_catalog = {
            spec.catalog_number: spec
            for spec in base_palette.threads
            if spec.catalog_number is not None
        }
        kit_threads = tuple(by_catalog[num] for num in catalog_numbers if num in by_catalog)
        return ThreadPalette(
            palette_id=info.palette_id,
            display_name=info.display_name,
            brand=info.brand,
            chart=info.chart,
            threads=kit_threads,
            is_builtin=True,
        )

    json_path = _PALETTES_DIR / f"{palette_id}.json"
    with open(json_path, encoding="utf-8") as handle:
        payload = json.load(handle)

    brand = str(payload.get("brand") or info.brand)
    chart_raw = payload.get("chart", info.chart)
    chart = str(chart_raw) if chart_raw else None
    display_name = str(payload.get("name") or info.display_name)
    threads = tuple(
        ThreadSpec(
            hex_color=(norm := normalize_hex_color(str(entry[0]))),
            rgb=hex_to_rgb(norm),
            name=str(entry[1]),
            catalog_number=str(entry[2]) if len(entry) > 2 and entry[2] is not None else None,
            brand=brand,
            chart=chart,
        )
        for entry in payload["threads"]
    )
    return ThreadPalette(
        palette_id=info.palette_id,
        display_name=display_name,
        brand=brand,
        chart=chart,
        threads=threads,
        is_builtin=True,
    )


def list_thread_palettes() -> tuple[ThreadPaletteInfo, ...]:
    """Returns summary descriptors for all built-in and registered custom palettes."""
    with _REGISTRY_LOCK:
        custom_infos = tuple(palette.info for palette in _CUSTOM_PALETTES.values())
        return (*BUILTIN_PALETTE_INFOS, *custom_infos)


def has_thread_palette(palette_id: str) -> bool:
    """Returns True if ``palette_id`` refers to a built-in or registered custom palette."""
    if not isinstance(palette_id, str) or not palette_id:
        return False
    with _REGISTRY_LOCK:
        return palette_id in _BUILTIN_PALETTE_INFO_BY_ID or palette_id in _CUSTOM_PALETTES


def resolve_thread_palette_id(palette_id: str | None) -> str:
    """Resolves a thread palette identifier against the active registry.

    Args:
        palette_id: Candidate palette identifier, or ``None``.

    Returns:
        ``palette_id`` if registered; otherwise ``DEFAULT_THREAD_PALETTE_ID``
        (including when ``palette_id`` is ``None`` or unknown).
    """
    if isinstance(palette_id, str) and has_thread_palette(palette_id):
        return palette_id
    return DEFAULT_THREAD_PALETTE_ID


def get_thread_palette(palette_id: str = DEFAULT_THREAD_PALETTE_ID) -> ThreadPalette:
    """Returns the full ``ThreadPalette`` for ``palette_id``.

    Args:
        palette_id: Built-in or custom palette identifier.

    Returns:
        Loaded ``ThreadPalette``.

    Raises:
        ValueError: If ``palette_id`` is not registered.
    """
    with _REGISTRY_LOCK:
        custom_palette = _CUSTOM_PALETTES.get(palette_id)
        if custom_palette is not None:
            return custom_palette
        cached_builtin = _BUILTIN_PALETTE_CACHE.get(palette_id)
        if cached_builtin is not None:
            return cached_builtin
        if palette_id not in _BUILTIN_PALETTE_INFO_BY_ID:
            raise ValueError(f"Unknown thread palette: {palette_id!r}")
        palette = _load_builtin_palette(palette_id)
        _BUILTIN_PALETTE_CACHE[palette_id] = palette
        return palette


def get_thread_matcher(palette_id: str = DEFAULT_THREAD_PALETTE_ID) -> ThreadMatcher:
    """Returns a cached ``ThreadMatcher`` for ``palette_id``.

    Args:
        palette_id: Built-in or custom palette identifier.

    Returns:
        Cached ``ThreadMatcher`` instance.

    Raises:
        ValueError: If ``palette_id`` is not registered.
    """
    with _REGISTRY_LOCK:
        cached = _MATCHER_CACHE.get(palette_id)
        if cached is not None:
            return cached
        palette = get_thread_palette(palette_id)
        chart = BROTHER_PEC_THREADS if palette_id == DEFAULT_THREAD_PALETTE_ID else palette.threads
        matcher = ThreadMatcher(chart=chart)
        _MATCHER_CACHE[palette_id] = matcher
        return matcher


def register_custom_palette(palette: ThreadPalette) -> ThreadPalette:
    """Registers or replaces a custom thread palette in the runtime registry.

    Args:
        palette: Custom ``ThreadPalette`` to register.

    Returns:
        Stored ``ThreadPalette`` guaranteed to carry ``is_builtin=False``.

    Raises:
        ValueError: If ``palette.palette_id`` collides with a built-in palette
            or contains zero threads.
    """
    if not palette.threads:
        raise ValueError("Custom palette must contain at least one thread.")
    with _REGISTRY_LOCK:
        if palette.palette_id in _BUILTIN_PALETTE_INFO_BY_ID:
            raise ValueError(f"Cannot overwrite built-in thread palette {palette.palette_id!r}.")
        stored = (
            palette
            if not palette.is_builtin
            else ThreadPalette(
                palette_id=palette.palette_id,
                display_name=palette.display_name,
                brand=palette.brand,
                chart=palette.chart,
                threads=palette.threads,
                is_builtin=False,
                source_path=palette.source_path,
            )
        )
        _CUSTOM_PALETTES[stored.palette_id] = stored
        _MATCHER_CACHE.pop(stored.palette_id, None)
        return stored


def unregister_custom_palette(palette_id: str) -> bool:
    """Removes a custom palette from the runtime registry.

    Args:
        palette_id: Custom palette identifier to remove.

    Returns:
        True if a custom palette was removed, False if not found or built-in.
    """
    with _REGISTRY_LOCK:
        if palette_id in _BUILTIN_PALETTE_INFO_BY_ID:
            return False
        removed = _CUSTOM_PALETTES.pop(palette_id, None)
        _MATCHER_CACHE.pop(palette_id, None)
        return removed is not None


def clear_custom_palettes() -> None:
    """Removes all custom palettes and evicts their cached matchers."""
    with _REGISTRY_LOCK:
        for pid in list(_CUSTOM_PALETTES):
            _MATCHER_CACHE.pop(pid, None)
        _CUSTOM_PALETTES.clear()
