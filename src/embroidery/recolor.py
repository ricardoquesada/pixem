# Pixem
# Copyright 2026 - Ricardo Quesada

"""Perceptual OKLCH color-recoloring and palette-swap engine for embroidery threads.

Supports hue-family rotation, mood transformations (Pastel, Vivid, Soft, Autumn,
Monochrome), retro pixel-art palette mapping (Game Boy, PICO-8, NES), random
color shuffling, neutral preservation (white, black, grays), and optional
CIEDE2000 snapping to any registered manufacturer thread palette.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from coloraide import Color

from .threads import get_thread_matcher, has_thread_palette, normalize_hex_color

__all__ = [
    "RECOLOR_PRESETS",
    "RECOLOR_PRESETS_BY_ID",
    "NeutralKind",
    "PreserveNeutrals",
    "RecolorPreset",
    "classify_neutral",
    "compute_recolor_mapping",
    "shuffled_hue_shift_deg",
]

_NEUTRAL_CHROMA_LIMIT: float = 0.035
_WHITE_LIGHTNESS_MIN: float = 0.93
_BLACK_LIGHTNESS_MAX: float = 0.25


class NeutralKind(StrEnum):
    """Perceptual neutral classification in OKLCH space."""

    WHITE = "white"
    BLACK = "black"
    GRAY = "gray"


@dataclass(frozen=True, slots=True)
class PreserveNeutrals:
    """Controls which neutral thread tones stay unchanged during recoloring.

    Attributes:
        white: Keep near-white colors unchanged.
        black: Keep near-black colors unchanged.
        grays: Keep mid-gray colors unchanged.
    """

    white: bool = True
    black: bool = True
    grays: bool = False


@dataclass(frozen=True, slots=True)
class RecolorPreset:
    """Declarative palette-swap preset applied in OKLCH space or fixed retro palette.

    Attributes:
        preset_id: Stable lowercase identifier.
        display_name: Human-readable UI button/menu label.
        description: Concise tooltip summary.
        hue_shift_deg: Degrees to rotate OKLCH hue.
        chroma_scale: Multiplicative factor on OKLCH chroma (``0.0`` = grayscale).
        lightness_shift: Additive shift on OKLCH lightness (``-0.5..0.5``).
        fixed_palette: Optional tuple of target ``#rrggbb`` colors (for retro palettes).
        warm_target_hue: Optional target hue pulled toward for themed moods (e.g. Autumn).
    """

    preset_id: str
    display_name: str
    description: str
    hue_shift_deg: float = 0.0
    chroma_scale: float = 1.0
    lightness_shift: float = 0.0
    fixed_palette: tuple[str, ...] = ()
    warm_target_hue: float | None = None


_GAME_BOY_PALETTE: tuple[str, ...] = ("#0f380f", "#306230", "#8bac0f", "#9bbc0f")
_PICO8_PALETTE: tuple[str, ...] = (
    "#000000",
    "#1d2b53",
    "#7e2553",
    "#008751",
    "#ab5236",
    "#5f574f",
    "#c2c3c7",
    "#fff1e8",
    "#ff004d",
    "#ffa300",
    "#ffec27",
    "#00e436",
    "#29adff",
    "#83769c",
    "#ff77a8",
    "#ffccaa",
)
_NES_PALETTE: tuple[str, ...] = (
    "#000000",
    "#fcfcfc",
    "#7c7c7c",
    "#bcbcbc",
    "#0000bc",
    "#0078f8",
    "#3cbcfc",
    "#6844fc",
    "#d800cc",
    "#e40058",
    "#f83800",
    "#e45c10",
    "#ac7c00",
    "#f8b800",
    "#00b800",
    "#00a844",
)

RECOLOR_PRESETS: tuple[RecolorPreset, ...] = (
    RecolorPreset(
        preset_id="complementary",
        display_name="Complementary",
        description="Rotate hues 180° for an opposite player-2 palette swap.",
        hue_shift_deg=180.0,
    ),
    RecolorPreset(
        preset_id="warm_shift",
        display_name="Warm Shift",
        description="Rotate hues +45° toward warmer tones.",
        hue_shift_deg=45.0,
    ),
    RecolorPreset(
        preset_id="cool_shift",
        display_name="Cool Shift",
        description="Rotate hues -45° toward cooler tones.",
        hue_shift_deg=-45.0,
    ),
    RecolorPreset(
        preset_id="pastel",
        display_name="Pastel",
        description="Soften saturation and lift lightness for pastel threads.",
        chroma_scale=0.55,
        lightness_shift=0.14,
    ),
    RecolorPreset(
        preset_id="vivid",
        display_name="Vivid",
        description="Boost chroma for punchy arcade colors.",
        chroma_scale=1.35,
        lightness_shift=0.02,
    ),
    RecolorPreset(
        preset_id="autumn",
        display_name="Autumn",
        description="Shift chromatic threads into warm amber, rust, and gold tones.",
        chroma_scale=0.85,
        lightness_shift=-0.04,
        warm_target_hue=48.0,
    ),
    RecolorPreset(
        preset_id="monochrome",
        display_name="Monochrome",
        description="Convert all threads to perceptual grayscale values.",
        chroma_scale=0.0,
    ),
    RecolorPreset(
        preset_id="gameboy",
        display_name="Game Boy",
        description="Map sprite tones to the iconic 4-shade DMG olive palette.",
        fixed_palette=_GAME_BOY_PALETTE,
    ),
    RecolorPreset(
        preset_id="pico8",
        display_name="PICO-8",
        description="Snap every color to the classic 16-color PICO-8 palette.",
        fixed_palette=_PICO8_PALETTE,
    ),
    RecolorPreset(
        preset_id="nes",
        display_name="NES Retro",
        description="Snap colors to classic 8-bit NES hardware shades.",
        fixed_palette=_NES_PALETTE,
    ),
)

RECOLOR_PRESETS_BY_ID: Mapping[str, RecolorPreset] = MappingProxyType(
    {preset.preset_id: preset for preset in RECOLOR_PRESETS}
)


def _to_oklch(hex_color: str) -> tuple[float, float, float]:
    """Converts normalized ``#rrggbb`` to ``(L, C, H)`` in OKLCH space."""
    color = Color(normalize_hex_color(hex_color)).convert("oklch")
    l_val = float(color["lightness"])
    c_val = float(color["chroma"])
    h_raw = color["hue"]
    h_val = 0.0 if (h_raw is None or math.isnan(float(h_raw))) else float(h_raw)
    return (l_val, c_val, h_val)


def _oklch_to_hex(lightness: float, chroma: float, hue: float) -> str:
    """Converts ``(L, C, H)`` back to gamut-mapped lowercase ``#rrggbb``."""
    l_clamped = max(0.0, min(1.0, lightness))
    c_clamped = max(0.0, min(0.4, chroma))
    h_wrapped = hue % 360.0
    color = Color("oklch", [l_clamped, c_clamped, h_wrapped]).convert("srgb")
    color.fit("srgb", method="oklch-chroma")
    return normalize_hex_color(color.to_string(hex=True))


def classify_neutral(hex_color: str) -> NeutralKind | None:
    """Classifies ``hex_color`` as white, black, gray, or None (chromatic)."""
    l_val, c_val, _h = _to_oklch(hex_color)
    if c_val >= _NEUTRAL_CHROMA_LIMIT:
        return None
    if l_val >= _WHITE_LIGHTNESS_MIN:
        return NeutralKind.WHITE
    if l_val <= _BLACK_LIGHTNESS_MAX:
        return NeutralKind.BLACK
    return NeutralKind.GRAY


def _is_preserved(hex_color: str, preserve: PreserveNeutrals) -> bool:
    neutral = classify_neutral(hex_color)
    if neutral is None:
        return False
    if neutral == NeutralKind.WHITE:
        return preserve.white
    if neutral == NeutralKind.BLACK:
        return preserve.black
    return preserve.grays


def shuffled_hue_shift_deg(seed: int) -> float:
    """Returns a deterministic non-trivial hue rotation in ``[35°, 325°]``."""
    rng = random.Random(seed)
    return round(rng.uniform(35.0, 325.0), 1)


def _nearest_in_palette(hex_color: str, palette_hexes: Sequence[str], *, by_lightness: bool) -> str:
    """Finds the closest color in ``palette_hexes`` by OKLCH lightness or CIEDE2000."""
    if by_lightness:
        src_l, _c, _h = _to_oklch(hex_color)
        return min(palette_hexes, key=lambda cand: abs(_to_oklch(cand)[0] - src_l))
    src = Color(hex_color)
    return min(palette_hexes, key=lambda cand: src.delta_e(Color(cand), method="2000"))


def compute_recolor_mapping(
    source_colors: Sequence[str],
    *,
    preset_id: str | None = None,
    hue_shift_deg: float = 0.0,
    chroma_scale: float = 1.0,
    lightness_shift: float = 0.0,
    preserve: PreserveNeutrals = PreserveNeutrals(),
    limit_palette_id: str | None = None,
) -> dict[str, str]:
    """Computes a mapping ``source_hex -> target_hex`` for every color in ``source_colors``.

    Args:
        source_colors: Sequence of source hex color strings.
        preset_id: Optional ``RecolorPreset.preset_id``; when set, overrides
            ``hue_shift_deg``, ``chroma_scale``, and ``lightness_shift`` unless
            the caller uses custom sliders (``preset_id=None``).
        hue_shift_deg: Custom OKLCH hue shift in degrees.
        chroma_scale: Custom OKLCH chroma multiplier.
        lightness_shift: Custom OKLCH lightness delta.
        preserve: ``PreserveNeutrals`` flags keeping white/black/grays intact.
        limit_palette_id: Optional registered thread palette ID; when set, every
            mapped target color snaps to a real spool in that chart.

    Returns:
        Dictionary mapping normalized lowercase ``source_hex`` to ``target_hex``.
    """
    preset = RECOLOR_PRESETS_BY_ID.get(preset_id) if preset_id else None
    matcher = (
        get_thread_matcher(limit_palette_id)
        if limit_palette_id and has_thread_palette(limit_palette_id)
        else None
    )

    result: dict[str, str] = {}
    for raw_hex in source_colors:
        norm = normalize_hex_color(raw_hex)
        if norm in result:
            continue

        if _is_preserved(norm, preserve):
            mapped = norm
        elif preset is not None and preset.fixed_palette:
            use_lightness = preset.preset_id == "gameboy"
            mapped = _nearest_in_palette(norm, preset.fixed_palette, by_lightness=use_lightness)
        else:
            l_val, c_val, h_val = _to_oklch(norm)
            eff_hue = preset.hue_shift_deg if preset is not None else hue_shift_deg
            eff_chroma = preset.chroma_scale if preset is not None else chroma_scale
            eff_light = preset.lightness_shift if preset is not None else lightness_shift
            if preset is not None and preset.warm_target_hue is not None:
                # Blend chromatic hue 70% toward warm autumn target along shortest arc.
                diff = ((preset.warm_target_hue - h_val + 180.0) % 360.0) - 180.0
                new_h = h_val + 0.7 * diff
            else:
                new_h = h_val + eff_hue
            mapped = _oklch_to_hex(l_val + eff_light, c_val * eff_chroma, new_h)

        if matcher is not None and not _is_preserved(norm, preserve):
            mapped = matcher.match(mapped, preserve_color=False).hex_color
        result[norm] = mapped

    return result
