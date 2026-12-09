# Pixem
# Copyright 2024 - Ricardo Quesada

# TEMPORARY LEGACY EXPORTER:
# Preserved temporarily for Ink/Stitch-compatible SVG export backwards compatibility.
# Direct machine-embroidery export (.pes, .dst, .exp, .jef, .vp3, .pec, .xxx,
# .u01, .csv) is handled by `embroidery.StitchPlanner` and `embroidery.EmbroideryExporter`.

"""Legacy Ink/Stitch-compatible SVG exporter for Pixem projects."""

import logging
import os.path
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path as FilePath
from typing import TextIO
from xml.sax.saxutils import escape

from embroidery.exporter import atomic_temp_output
from layer import INCHES_TO_MM, EmbroideryParameters, Layer
from partition import Partition
from shape import Path, Point, Rect

logger = logging.getLogger(__name__)


def _xml_attr(value: str | None) -> str:
    """Escapes ``value`` for safe interpolation inside a double-quoted XML attribute."""
    if value is None:
        return ""
    return escape(value, {'"': "&quot;", "'": "&apos;"})


def _xml_comment_safe(value: str) -> str:
    """Sanitizes ``value`` so it cannot prematurely terminate an XML comment."""
    safe = value
    while "--" in safe:
        safe = safe.replace("--", "- -")
    if safe.endswith("-"):
        safe = f"{safe} "
    return safe


class ExportToSvg:
    """Legacy Ink/Stitch-compatible SVG exporter.

    Translates layer pixel rects and connecting paths into SVG elements with
    Ink/Stitch attributes. For direct machine-embroidery formats, use
    ``embroidery.StitchPlanner`` and ``embroidery.EmbroideryExporter``.
    """

    def __init__(self, filename: str, hoop_size: tuple[float, float]):
        """Initializes the instance.

        Args:
            filename: Destination SVG file path.
            hoop_size: Hoop width and height in inches.
        """
        self._export_filename = filename
        self._hoop_size = hoop_size
        logger.info("Exporting to SVG %s", self._export_filename)
        self._layers: list[Layer] = []

    def _write_rect_to_svg(
        self,
        file: TextIO,
        indent: str,
        layer_idx: int,
        x: int,
        y: int,
        pixel_size: tuple[float, float],
        color: str | None,
        angle: int,
        embroidery_params: EmbroideryParameters,
    ) -> None:
        """Writes a single pixel as an Ink/Stitch-annotated SVG ``<rect>``."""
        svg_fill_method = (
            "auto_fill"
            if embroidery_params.fill_method == "cross_stitch"
            else embroidery_params.fill_method
        )
        file.write(
            f'{indent}<rect x="{x * pixel_size[0]}" y="{y * pixel_size[1]}" '
            f'width="{pixel_size[0]}" height="{pixel_size[1]}" '
            f'fill="{_xml_attr(color or "#000000")}" '
            f'id="pixel_{layer_idx}_{x}_{y}_{angle}" '
            f'style="display:inline;stroke:none" '
            f'inkstitch:fill_method="{_xml_attr(svg_fill_method)}" '
            f'inkstitch:angle="{angle}" '
            f'inkstitch:max_stitch_length_mm="{embroidery_params.max_stitch_length_mm}" '
            f'inkstitch:pull_compensation_mm="{embroidery_params.pull_compensation_mm}" '
            f'inkstitch:fill_underlay="{embroidery_params.fill_underlay}" '
        )
        if embroidery_params.min_jump_stitch_length_mm > 0.0:
            min_jump = embroidery_params.min_jump_stitch_length_mm
            file.write(f'inkstitch:min_jump_stitch_length_mm="{min_jump}" ')
        file.write("/>\n")

    def _write_path_to_svg(
        self,
        file: TextIO,
        indent: str,
        layer_idx: int,
        partition_name: str,
        shape_idx: int,
        path: Sequence[Point],
        pixel_size: tuple[float, float],
        color: str | None,
        embroidery_params: EmbroideryParameters,
    ) -> None:
        """Writes a connecting running-stitch ``Path`` as an SVG ``<path>``."""
        if not path:
            return

        points_str = " ".join(
            f"L {point.x * pixel_size[0]} {point.y * pixel_size[1]}" for point in path[1:]
        )
        d_str = f"M {path[0].x * pixel_size[0]} {path[0].y * pixel_size[1]} {points_str}"

        part_name_sanitized = _xml_attr(partition_name.replace("#", ""))
        file.write(
            f'{indent}<path d="{d_str}" '
            f'id="path_{layer_idx}_{part_name_sanitized}_{shape_idx}" '
            'style="fill:none;stroke:'
            f'{_xml_attr(color or "#000000")}'
            ';stroke-width:0.3;stroke-linecap:butt;stroke-linejoin:miter;stroke-opacity:1" '
            'inkstitch:satin_column="False" '
            'inkstitch:stroke_method="running_stitch" '
            'inkstitch:running_stitch_length_mm="2.5" '
            'inkstitch:running_stitch_tolerance_mm="0.2" '
            'inkstitch:lock_end="half_stitch" '
            'inkstitch:lock_start="half_stitch" '
        )
        if embroidery_params.min_jump_stitch_length_mm > 0.0:
            min_jump = embroidery_params.min_jump_stitch_length_mm
            file.write(f'inkstitch:min_jump_stitch_length_mm="{min_jump}" ')
        file.write("/>\n")

    def _write_svg_header(self, file: TextIO) -> None:
        """Writes the XML declaration, root ``<svg>`` attributes, and grid metadata."""
        width_mm = round(self._hoop_size[0] * INCHES_TO_MM)
        height_mm = round(self._hoop_size[1] * INCHES_TO_MM)
        file.write('<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n')
        file.write(
            "<svg\n"
            f'  width="{width_mm}mm"\n'
            f'  height="{height_mm}mm"\n'
            f'  viewBox="0 0 {width_mm} {height_mm}"\n'
            '  version="1.1"\n'
            '  id="svg8"\n'
            '  xmlns="http://www.w3.org/2000/svg"\n'
            '  xmlns:svg="http://www.w3.org/2000/svg"\n'
            '  xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd"\n'
            '  xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"\n'
            '  xmlns:inkstitch="http://inkstitch.org/namespace"\n'
            ">\n"
        )
        title = escape(os.path.basename(self._export_filename))
        file.write(f'  <title id="title1023">{title}</title>\n')
        file.write(
            "  <sodipodi:namedview\n"
            '    inkscape:document-units="mm"\n'
            '    inkscape:pagecheckerboard="true"\n'
            '    showgrid="true"\n'
            "  >\n"
        )
        file.write(
            '    <metadata id="metadata1">\n'
            "      <inkstitch:inkstitch_svg_version>3</inkstitch:inkstitch_svg_version>\n"
            "    </metadata>\n"
        )
        spacing_x, spacing_y = self._layers[0].properties.pixel_size if self._layers else (1.0, 1.0)
        file.write(
            "    <inkscape:grid\n"
            '      id="grid1"\n'
            '      units="mm"\n'
            '      originx="0"\n'
            '      originy="0"\n'
            f'      spacingx="{spacing_x}"\n'
            f'      spacingy="{spacing_y}"\n'
            '      enabled="true"\n'
            '      visible="true"\n'
            "    />\n"
        )
        file.write("  </sodipodi:namedview>\n")
        file.write('  <defs\n    id="defs1"\n  />\n')

    def _write_partition_svg(
        self,
        file: TextIO,
        layer_idx: int,
        partition: Partition,
        pixel_size: tuple[float, float],
        embroidery_params: EmbroideryParameters,
    ) -> None:
        """Writes a single partition group containing its rects and paths."""
        part_name = partition.name or ""
        part_id = _xml_attr(f"partition_{layer_idx}_{part_name}".replace("#", ""))
        file.write(f'    <g id="{part_id}">\n')
        for shape_idx, shape in enumerate(partition.route):
            if isinstance(shape, Rect):
                x, y = shape.x, shape.y
                angle = (
                    embroidery_params.even_pixel_angle_degrees
                    if (x + y) % 2 == 0
                    else embroidery_params.odd_pixel_angle_degrees
                )
                self._write_rect_to_svg(
                    file,
                    "      ",
                    layer_idx,
                    x,
                    y,
                    pixel_size,
                    partition.color,
                    angle,
                    embroidery_params,
                )
            elif isinstance(shape, Path):
                self._write_path_to_svg(
                    file,
                    "      ",
                    layer_idx,
                    part_name,
                    shape_idx,
                    shape.path,
                    pixel_size,
                    partition.color,
                    embroidery_params,
                )
            else:
                raise TypeError(f"Unknown shape type: {shape}")
        file.write("    </g>\n")

    def _write_layer_svg(self, file: TextIO, layer_idx: int, layer: Layer) -> None:
        """Writes a layer ``<g>`` element and all of its child partitions."""
        safe_uuid = _xml_comment_safe(layer.uuid)
        safe_name_comment = _xml_comment_safe(layer.name or "")
        safe_params_comment = _xml_comment_safe(str(asdict(layer.embroidery_params)))
        file.write(f"  <!--  layer uuid: {safe_uuid}, name: {safe_name_comment} -->\n")
        file.write(f"  <!-- layer embroidery params\n    {safe_params_comment}\n  -->\n")
        pixel_size = layer.properties.pixel_size
        translate = layer.properties.position
        rotation = layer.properties.rotation
        rotation_anchor_x = layer.image.width() * pixel_size[0] / 2
        rotation_anchor_y = layer.image.height() * pixel_size[1] / 2
        file.write(
            f'  <g id="{_xml_attr(layer.name)}" transform="'
            f"translate({translate[0]} {translate[1]}) "
            f"rotate({rotation} {rotation_anchor_x} {rotation_anchor_y}) "
            'scale(1 1)">\n'
        )
        for partition in layer.partitions.values():
            self._write_partition_svg(
                file, layer_idx, partition, pixel_size, layer.embroidery_params
            )
        file.write("  </g>\n")

    def write_to_svg(self) -> None:
        """Generates and atomically writes the complete SVG document to disk."""
        logger.info("Writing SVG %s", self._export_filename)
        with (
            atomic_temp_output(FilePath(self._export_filename)) as tmp_path,
            open(tmp_path, "w", encoding="utf-8") as file,
        ):
            self._write_svg_header(file)
            for layer_idx, layer in enumerate(self._layers):
                self._write_layer_svg(file, layer_idx, layer)
            file.write("</svg>\n")

    def add_layer(self, layer: Layer) -> None:
        """Appends ``layer`` to the list of layers included in the SVG export.

        Args:
            layer: Layer to include when ``write_to_svg`` is called.
        """
        self._layers.append(layer)
