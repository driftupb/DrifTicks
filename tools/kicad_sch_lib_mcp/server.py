"""KiCad 10 Schematic, Library & Footprint Inspection/Verification MCP Server.

Read-only by default; temp artifacts from `kicad-cli` are isolated in a system temp
directory so the repository is never littered or mutated silently.

Run over stdio:
    python -m tools.kicad_sch_lib_mcp.server
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .footprint_audit import (
    audit_land_pattern_spec as _audit_land_pattern_spec,
    plot_footprint_overlay as _plot_footprint_overlay,
)
from .lib_inspect import (
    check_3d_links as _check_3d_links,
    inspect_footprint_pads as _inspect_footprint_pads,
    inspect_symbol_pins as _inspect_symbol_pins,
    search_footprints as _search_footprints,
    search_symbols as _search_symbols,
)
from .sch_verify import (
    audit_schematic_constraints as _audit_schematic_constraints,
    diff_netlists as _diff_netlists,
    export_netlist_summary as _export_netlist_summary,
    render_sch_page as _render_sch_page,
    run_erc_summary as _run_erc_summary,
)
from .zip_import import plan_vendor_zip_import as _plan_vendor_zip_import

mcp = FastMCP("kicad_sch_lib")


@mcp.tool()
def search_symbols(
    query: str,
    lib_dir: str | None = None,
    max_results: int = 20,
) -> dict[str, Any]:
    """Search KiCad 10 built-in or project `.kicad_sym` libraries for symbols matching `query`.

    Args:
        query: Substring or space-separated tokens (e.g. "LM66100", "STM32", "USB_C").
        lib_dir: Optional `.kicad_sym` file or directory to search; defaults to KiCad 10 built-ins.
        max_results: Maximum matches to return (default 20).
    """
    return _search_symbols(query=query, lib_dir=lib_dir, max_results=max_results)


@mcp.tool()
def inspect_symbol_pins(lib_path: str, symbol_name: str) -> dict[str, Any]:
    """Return exact pin table (`number`, `name`, `type`, `pos`, `hidden`, `extends`) and properties for a symbol."""
    return _inspect_symbol_pins(lib_path=lib_path, symbol_name=symbol_name)


@mcp.tool()
def search_footprints(
    query: str,
    lib_dir: str | None = None,
    max_results: int = 20,
) -> dict[str, Any]:
    """Search KiCad 10 built-in or project `.pretty` directories for `.kicad_mod` footprints."""
    return _search_footprints(query=query, lib_dir=lib_dir, max_results=max_results)


@mcp.tool()
def inspect_footprint_pads(
    kicad_mod_path: str,
    kiprjmod_dir: str | None = None,
) -> dict[str, Any]:
    """Return exact pad geometry, grouped pad spans, `F.Fab`/`F.CrtYd` bboxes, and 3D `(model ...)` link status."""
    return _inspect_footprint_pads(kicad_mod_path=kicad_mod_path, kiprjmod_dir=kiprjmod_dir)


@mcp.tool()
def check_3d_links(
    pretty_dir: str,
    kiprjmod_dir: str | None = None,
) -> dict[str, Any]:
    """Audit an entire `.pretty` library for broken, missing, or non-portable absolute 3D model paths."""
    return _check_3d_links(pretty_dir=pretty_dir, kiprjmod_dir=kiprjmod_dir)


@mcp.tool()
def export_netlist_summary(
    sch_path: str,
    out_net: str | None = None,
    ref_prefix: str | None = None,
    net_prefix: str | None = None,
) -> dict[str, Any]:
    """Export live netlist via `kicad-cli` and return compact grouped BOM + net-to-pin summary (read-only on schematic)."""
    return _export_netlist_summary(
        sch_path=sch_path,
        out_net=out_net,
        ref_prefix=ref_prefix,
        net_prefix=net_prefix,
    )


@mcp.tool()
def diff_netlists(baseline_net: str, current_net: str) -> dict[str, Any]:
    """Compare two KiCad `.net` files for exact component/property (`Value`, `Footprint`, `MPN`, `Datasheet`) and net-to-pin diffs."""
    return _diff_netlists(baseline_net=baseline_net, current_net=current_net)


@mcp.tool()
def run_erc_summary(sch_path: str, severity: str = "all") -> dict[str, Any]:
    """Run `kicad-cli sch erc --format json` in a temp directory and return rule counts + concise violations."""
    return _run_erc_summary(sch_path=sch_path, severity=severity)


@mcp.tool()
def audit_schematic_constraints(
    sch_path: str,
    netlist_path: str | None = None,
    min_passive: str = "0603",
    forbid_packages: list[str] = ["BGA", "LGA"],
    proj_fp_dir: str | None = None,
    allowed_package_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Run `compact_sch.audit_schematic` (collisions, crossings, BOM fields, footprint existence) plus passive/package policy checks."""
    return _audit_schematic_constraints(
        sch_path=sch_path,
        netlist_path=netlist_path,
        min_passive=min_passive,
        forbid_packages=forbid_packages,
        proj_fp_dir=proj_fp_dir,
        allowed_package_refs=allowed_package_refs,
    )


@mcp.tool()
def render_sch_page(
    sch_path: str,
    page: int = 1,
    dpi: int = 150,
    crop_bbox: list[float] | None = None,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Export schematic PDF via `kicad-cli` and render `page` (or `crop_bbox` `[x0,y0,x1,y1]`) to PNG via PyMuPDF."""
    return _render_sch_page(
        sch_path=sch_path,
        page=page,
        dpi=dpi,
        crop_bbox=crop_bbox,
        out_png=out_png,
    )


@mcp.tool()
def plan_vendor_zip_import(
    zip_path: str,
    target_lib_dir: str,
    library_name: str | None = None,
    model_prefix: str = "${KIPRJMOD}/../libraries/kicad/3dmodels",
) -> dict[str, Any]:
    """Dry-run preview of symbols, footprints, 3D models, and disk conflicts inside a SamacSys/Mouser `LIB_*.zip`.

    When `library_name` is omitted, infers the library name from `target_lib_dir` or falls back to `"project"`.
    """
    return _plan_vendor_zip_import(
        zip_path=zip_path,
        target_lib_dir=target_lib_dir,
        library_name=library_name,
        model_prefix=model_prefix,
    )


@mcp.tool()
def plot_footprint_overlay(
    kicad_mod_path: str,
    expected_spec: dict[str, Any] | None = None,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Render a millimeter-scaled matplotlib overlay of footprint pads, paste, F.Fab, F.SilkS, and F.CrtYd.

    Optionally overlays datasheet nominal pad/body/EP specs (`pitch`, `pad_w`, `pad_h`,
    `span_x`, `span_y`, `body_w`, `body_h`, `ep_w`, `ep_h`) for visual toe/heel verification.
    """
    return _plot_footprint_overlay(
        kicad_mod_path=kicad_mod_path,
        expected_spec=expected_spec,
        out_png=out_png,
    )


@mcp.tool()
def audit_land_pattern_spec(
    kicad_mod_path: str,
    expected_spec: dict[str, Any],
) -> dict[str, Any]:
    """Return structured pass/warn/fail millimeter deltas for pad width, length, pitch, inner/outer span, EP, and courtyard clearance."""
    return _audit_land_pattern_spec(
        kicad_mod_path=kicad_mod_path,
        expected_spec=expected_spec,
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
