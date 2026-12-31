# Pixem
# Copyright 2026 - Ricardo Quesada

"""Curated fabric presets for pixel-art machine embroidery digitization.

Provides eight real-world garment fabric profiles that adjust fill density
(``row_spacing_mm``), edge ``pull_compensation_mm``, and ``fill_underlay`` to
match fabric stability without altering a layer's chosen ``fill_method`` or
pixel angles.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TypeVar

from .model import FillParams, FillParamsLike

__all__ = [
    "CUSTOM_FABRIC_PRESET_ID",
    "FABRIC_PRESETS",
    "FABRIC_PRESETS_BY_ID",
    "FabricPreset",
    "apply_fabric_preset",
    "get_fabric_preset",
    "has_fabric_preset",
    "match_fabric_preset",
    "resolve_fabric_preset_id",
]

CUSTOM_FABRIC_PRESET_ID: str = "custom"
_MATCH_EPSILON: float = 1e-4

_ParamsT = TypeVar("_ParamsT", bound=FillParamsLike)


@dataclass(frozen=True, slots=True)
class FabricPreset:
    """Digitization defaults tuned for a physical embroidery substrate.

    Attributes:
        preset_id: Stable lowercase identifier saved in project files.
        display_name: Human-readable label shown in UI dropdowns.
        description: Short practical guidance on when to pick this fabric.
        row_spacing_mm: Recommended fill row/ring spacing in millimeters.
        pull_compensation_mm: Recommended half-width edge expansion in millimeters.
        fill_underlay: Whether perpendicular underlay should run under scanline fills.
    """

    preset_id: str
    display_name: str
    description: str
    row_spacing_mm: float
    pull_compensation_mm: float
    fill_underlay: bool


FABRIC_PRESETS: tuple[FabricPreset, ...] = (
    FabricPreset(
        preset_id="standard",
        display_name="Standard (Twill, Denim, Patches)",
        description="Balanced coverage and moderate pull compensation for stable woven fabrics.",
        row_spacing_mm=0.35,
        pull_compensation_mm=0.15,
        fill_underlay=True,
    ),
    FabricPreset(
        preset_id="light_woven",
        display_name="Light Woven (Shirts, Quilting Cotton)",
        description="Slightly lighter density to reduce puckering on thin cotton fabrics.",
        row_spacing_mm=0.38,
        pull_compensation_mm=0.12,
        fill_underlay=True,
    ),
    FabricPreset(
        preset_id="thin_cap",
        display_name="Thin Cotton Cap (Unstructured)",
        description="Open density with extra pull compensation for curved, soft caps.",
        row_spacing_mm=0.40,
        pull_compensation_mm=0.20,
        fill_underlay=True,
    ),
    FabricPreset(
        preset_id="structured_cap",
        display_name="Structured Cap (Buckram Front)",
        description="Crisp stitch density for stiffened cap fronts.",
        row_spacing_mm=0.38,
        pull_compensation_mm=0.15,
        fill_underlay=True,
    ),
    FabricPreset(
        preset_id="knit",
        display_name="Knit (T-Shirt, Jersey, Hoodie, Beanie)",
        description="Stronger pull compensation and underlay to keep pixel edges closed on stretch.",
        row_spacing_mm=0.36,
        pull_compensation_mm=0.30,
        fill_underlay=True,
    ),
    FabricPreset(
        preset_id="performance_knit",
        display_name="Performance Knit (Polo, Athletic)",
        description="Lighter stitch density to prevent rippling on thin synthetic knits.",
        row_spacing_mm=0.42,
        pull_compensation_mm=0.25,
        fill_underlay=True,
    ),
    FabricPreset(
        preset_id="high_pile",
        display_name="Towel & High Pile (Terry, Sherpa)",
        description="Dense coverage with underlay and high pull compensation to suppress nap.",
        row_spacing_mm=0.32,
        pull_compensation_mm=0.35,
        fill_underlay=True,
    ),
    FabricPreset(
        preset_id="leather",
        display_name="Leather & Vinyl",
        description="Wider spacing without underlay to avoid perforating leather or vinyl.",
        row_spacing_mm=0.45,
        pull_compensation_mm=0.05,
        fill_underlay=False,
    ),
)

FABRIC_PRESETS_BY_ID: Mapping[str, FabricPreset] = MappingProxyType(
    {preset.preset_id: preset for preset in FABRIC_PRESETS}
)


def has_fabric_preset(preset_id: str | None) -> bool:
    """Returns True if ``preset_id`` is a known built-in fabric preset."""
    return isinstance(preset_id, str) and preset_id in FABRIC_PRESETS_BY_ID


def resolve_fabric_preset_id(preset_id: str | None) -> str:
    """Normalizes a preset identifier to a valid preset ID or ``"custom"``."""
    if isinstance(preset_id, str) and preset_id in FABRIC_PRESETS_BY_ID:
        return preset_id
    return CUSTOM_FABRIC_PRESET_ID


def get_fabric_preset(preset_id: str) -> FabricPreset | None:
    """Returns the ``FabricPreset`` for ``preset_id``, or None if unknown/custom."""
    return FABRIC_PRESETS_BY_ID.get(preset_id)


def match_fabric_preset(params: FillParamsLike) -> str:
    """Returns the matching built-in fabric preset ID for ``params``, or ``"custom"``.

    For ``cross_stitch`` layers, row spacing and pull compensation are unused,
    so matching returns ``"custom"`` to avoid misleading labels.

    Args:
        params: Layer embroidery parameter object.

    Returns:
        Matching ``FabricPreset.preset_id`` or ``CUSTOM_FABRIC_PRESET_ID``.
    """
    if params.fill_method == "cross_stitch":
        return CUSTOM_FABRIC_PRESET_ID

    uses_underlay = params.fill_method in ("auto_fill", "legacy_fill")
    for preset in FABRIC_PRESETS:
        if not math.isclose(params.row_spacing_mm, preset.row_spacing_mm, abs_tol=_MATCH_EPSILON):
            continue
        if not math.isclose(
            params.pull_compensation_mm, preset.pull_compensation_mm, abs_tol=_MATCH_EPSILON
        ):
            continue
        if uses_underlay and bool(params.fill_underlay) != preset.fill_underlay:
            continue
        return preset.preset_id
    return CUSTOM_FABRIC_PRESET_ID


def apply_fabric_preset(params: _ParamsT, preset_id: str) -> _ParamsT:
    """Returns a copy of ``params`` updated with ``preset_id`` defaults.

    Preserves ``fill_method``, checkerboard pixel angles, ``max_stitch_length_mm``,
    ``min_jump_stitch_length_mm``, and ``cross_stitch_passes``. When ``preset_id``
    is ``"custom"`` or unknown, or when ``fill_method == "cross_stitch"``, returns
    an unchanged copy.

    Args:
        params: Existing ``FillParams`` or ``EmbroideryParameters`` dataclass.
        preset_id: Target preset identifier.

    Returns:
        New dataclass instance of the same type as ``params``.
    """
    preset = FABRIC_PRESETS_BY_ID.get(preset_id)
    if preset is None or params.fill_method == "cross_stitch":
        return replace(params)  # type: ignore[type-var]

    updates: dict[str, object] = {
        "row_spacing_mm": preset.row_spacing_mm,
        "pull_compensation_mm": preset.pull_compensation_mm,
        "fill_underlay": preset.fill_underlay,
    }
    if isinstance(params, FillParams):
        return replace(params, **updates)  # type: ignore[return-value]
    return replace(params, **updates)  # type: ignore[type-var]
