"""KiCad 10 PCB Inspection, Geometry, Impedance & DRC Auditing MCP Server.

Exposes clean, compact, strictly read-only MCP tools combining:
1. Fast pure-Python `.kicad_pcb` S-expression stackup/layer parsing and `.kicad_pro` netclass mapping.
2. Subprocess bridge to KiCad 10's bundled Python (`pcbnew`) for full board geometry,
   `PCB_GROUP` boundary tracing, and inter-group MST ratsnest crossing scoring.
3. Closed-form Hammerstad-Jensen / Ghione-Naldi / IPC-2141 stackup impedance calculations.
4. Official `kicad-cli` DRC auditing and PyMuPDF (`fitz`) layer PNG rendering.

Run over stdio:
    python -m tools.kicad_pcb_mcp.server
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .cli_tools import (
    export_layer_png as _export_layer_png,
    run_drc_summary as _run_drc_summary,
)
from .geometry import (
    extract_group_boundaries as _extract_group_boundaries,
    list_groups as _list_groups,
    list_netclasses as _list_netclasses,
    score_ratsnest_crossings as _score_ratsnest_crossings,
    summarize_board as _summarize_board,
)
from .impedance import calc_impedance_from_stackup as _calc_impedance_from_stackup
from .visual_tools import (
    render_group_boundaries_png as _render_group_boundaries_png,
    render_pcb_3d as _render_pcb_3d,
    render_viewport_shot as _render_viewport_shot,
)

mcp = FastMCP("kicad_pcb")


@mcp.tool()
def summarize_board(pcb_path: str) -> dict[str, Any]:
    """Summarize a KiCad `.kicad_pcb` board (strictly read-only).

    Returns counts of footprints, tracks, arcs, vias, zones, groups, ungrouped items,
    board outline bbox/dimensions, copper layer names, and physical stackup
    (dielectric thicknesses, Er, copper weights/oz, solder mask).
    """
    return _summarize_board(pcb_path)


@mcp.tool()
def list_groups(pcb_path: str) -> dict[str, Any]:
    """List every `PCB_GROUP` on the board plus any ungrouped footprints (strictly read-only).

    Returns index, name, friendly label, bbox, dimensions, center, footprint count,
    main ICs/connectors, and internal track/via/zone counts.
    """
    return _list_groups(pcb_path)


@mcp.tool()
def list_netclasses(pcb_path_or_pro: str) -> dict[str, Any]:
    """List netclass definitions from `.kicad_pro` and count mapped nets from `.kicad_pcb`.

    Returns widths, clearances, diff-pair width/gap, via sizes, wildcard patterns,
    and mapped net counts per netclass.
    """
    return _list_netclasses(pcb_path_or_pro)


@mcp.tool()
def extract_group_boundaries(
    pcb_path: str,
    anchor_ref: str = "U1",
    exclude_power: bool = True,
) -> dict[str, Any]:
    """Trace every `PCB_GROUP` sharing signal nets with `anchor_ref` to its outermost exit pad/TP.

    Returns the anchor IC's perimeter pin order and each connected group's per-edge (`N/E/S/W`)
    exit order and unwrapped 1D clockwise perimeter sequence.
    """
    return _extract_group_boundaries(
        pcb_path=pcb_path,
        anchor_ref=anchor_ref,
        exclude_power=exclude_power,
    )


@mcp.tool()
def score_ratsnest_crossings(
    pcb_path: str,
    exclude_power: bool = True,
) -> dict[str, Any]:
    """Build Euclidean MST per inter-group signal net and score ratsnest congestion.

    Returns total segment crossings, total wirelength (mm), pairwise group bbox overlaps,
    and top 10 crossing-hotspot nets and group pairs.
    """
    return _score_ratsnest_crossings(pcb_path=pcb_path, exclude_power=exclude_power)


@mcp.tool()
def calc_impedance_from_stackup(
    pcb_path: str,
    target_z0: float = 50.0,
    target_zdiff: float = 100.0,
    layer: str = "F.Cu",
    ref_layer: str = "In1.Cu",
) -> dict[str, Any]:
    """Compute single-ended microstrip/CPWG and edge-coupled differential microstrip trace
    widths and gaps directly from the board's actual stackup.

    Uses closed-form Hammerstad-Jensen, Ghione-Naldi CPWG, and IPC-2141/Wadell equations
    and flags compatibility with JLCPCB 4L 1oz trace/space limits.
    """
    return _calc_impedance_from_stackup(
        pcb_path=pcb_path,
        target_z0=target_z0,
        target_zdiff=target_zdiff,
        layer=layer,
        ref_layer=ref_layer,
    )


@mcp.tool()
def run_drc_summary(
    pcb_path: str,
    severity: str = "all",
) -> dict[str, Any]:
    """Run `kicad-cli pcb drc --format json --severity-all` to a temp file and return a compact summary.

    Args:
        pcb_path: Path to `.kicad_pcb` (strictly read-only; board is never saved/modified).
        severity: Filter returned violations by `'all'`, `'error'`, or `'warning'`.
    """
    return _run_drc_summary(pcb_path=pcb_path, severity=severity)


@mcp.tool()
def export_layer_png(
    pcb_path: str,
    layers: str | list[str],
    bbox: list[float] | None = None,
    dpi: int = 150,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Export selected PCB layers via `kicad-cli pcb export pdf` and render a crisp PNG via PyMuPDF.

    Args:
        pcb_path: Path to `.kicad_pcb` (strictly read-only).
        layers: Comma-separated layer string (e.g. `"F.Cu,In1.Cu,Edge.Cuts"`) or list of layer names.
        bbox: Optional crop box `[xmin, ymin, xmax, ymax]` in mm. Defaults to auto-cropping the board outline.
        dpi: Render DPI (default 150).
        out_png: Optional output PNG path; defaults to a temporary file in the scratch directory.
    """
    return _export_layer_png(
        pcb_path=pcb_path,
        layers=layers,
        bbox=bbox,
        dpi=dpi,
        out_png=out_png,
    )


@mcp.tool()
def render_viewport_shot(
    pcb_path: str,
    layers: str | list[str] = "F.Cu,B.Cu,F.SilkS,Edge.Cuts",
    bbox: list[float] | None = None,
    width_px: int = 2400,
    annotate_nets: bool = True,
    show_vias: bool = True,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Render a crisp dark KiCad viewport composite shot with distinct track shading, PTH/via rings, drill cutouts, and net annotations.

    Strictly read-only on `.kicad_pcb`; stages into `%TEMP%` so no `.lck` files are left behind.
    """
    return _render_viewport_shot(
        pcb_path=pcb_path,
        layers=layers,
        bbox=bbox,
        width_px=width_px,
        annotate_nets=annotate_nets,
        show_vias=show_vias,
        out_png=out_png,
    )


@mcp.tool()
def render_pcb_3d(
    pcb_path: str,
    preset: str = "studio_3q",
    side: str = "top",
    rotate: str | None = None,
    zoom: float = 1.0,
    width: int = 1600,
    height: int = 900,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Render a raytraced 3D PNG via `kicad-cli pcb render` with tuned studio or orthographic lighting presets.

    Strictly read-only on `.kicad_pcb`; stages into `%TEMP%` with `${KIPRJMOD}` resolved so project 3D models render cleanly.
    """
    return _render_pcb_3d(
        pcb_path=pcb_path,
        preset=preset,
        side=side,
        rotate=rotate,
        zoom=zoom,
        width=width,
        height=height,
        out_png=out_png,
    )


@mcp.tool()
def render_group_boundaries_png(
    pcb_path: str,
    anchor_ref: str = "U1",
    out_png: str | None = None,
) -> dict[str, Any]:
    """Render a 4-sided group-boundary overview card and unwrapped 1D clockwise exit sequence PNG for `anchor_ref` and all connected PCB groups."""
    return _render_group_boundaries_png(
        pcb_path=pcb_path,
        anchor_ref=anchor_ref,
        out_png=out_png,
    )


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
