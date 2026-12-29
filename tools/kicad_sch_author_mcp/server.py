"""KiCad 10 Schematic Authoring, Pin-Anchored Layout & Validation MCP Server (`kicad_sch_author`).

Provides stateful, batched, pin-anchored KiCad 10 schematic creation (multi-sheet hierarchies,
hierarchical sheet pins, multi-unit symbol splitting, native vector tables, section frames,
auto-split 4-way wire routing, auto cross-sheet net references, `.kicad_pro` netclasses)
paired with deep geometric/alignment/collision audits, lock-safe `kicad-cli` ERC/BOM checks,
netlist equivalence diffing, and targeted PNG crop rendering.

Run over stdio:
    python -m tools.kicad_sch_author_mcp.server
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from .audit import (
    audit_geometry as _audit_geometry,
    diff_netlists as _diff_netlists,
    query_sheet_layout as _query_sheet_layout,
    render_sheet_crop as _render_sheet_crop,
    run_erc_and_bom_audit as _run_erc_and_bom_audit,
)
from .primitives import set_netclasses as _set_netclasses
from .session import AuthorSession, get_session, register_session
from .symbol_ops import customize_symbol as _customize_symbol

mcp = FastMCP("kicad_sch_author")


@mcp.tool()
def create_project_session(
    session_id: str,
    project_dir: str,
    project_name: str,
    extra_lib_dirs: list[str] | None = None,
    root_paper: str = "A3",
    root_title: str | None = None,
    rev: str = "1.0",
    company: str = "",
    date: str = "",
    comment1: str = "",
) -> dict[str, Any]:
    """Initialize a new KiCad 10 schematic authoring session (creates `.kicad_pro`, lib tables, and JSON manifest)."""
    sess = AuthorSession.create(
        project_dir=project_dir,
        project_name=project_name,
        extra_lib_dirs=extra_lib_dirs,
        root_paper=root_paper,
        root_title=root_title,
        rev=rev,
        company=company,
        date=date,
        comment1=comment1,
    )
    register_session(session_id, sess)
    return {
        "session_id": session_id,
        "project_dir": str(sess.project_dir),
        "project_name": sess.project_name,
        "root_uuid": sess.root_uuid,
        "manifest": str(sess.manifest_path),
    }


@mcp.tool()
def apply_sheet_template(
    session_id: str,
    rev: str | None = None,
    company: str | None = None,
    date: str | None = None,
    comment1: str | None = None,
    comment2: str | None = None,
    accent_rgb: list[int] | None = None,
    logos: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Configure shared title-block fields, accent header color, and footer logos for all sheets in a session."""
    sess = get_session(session_id)
    return sess.set_template(
        rev=rev,
        company=company,
        date=date,
        comment1=comment1,
        comment2=comment2,
        accent_rgb=accent_rgb,
        logos=logos,
    )


@mcp.tool()
def set_netclasses(
    pro_path: str,
    classes: list[dict[str, Any]],
    patterns: list[dict[str, str]],
    check_lock: bool = True,
) -> dict[str, Any]:
    """Safely update `.kicad_pro` `net_settings` (`classes` & `netclass_patterns`), refusing if a `.lck` file exists."""
    return _set_netclasses(Path(pro_path), classes=classes, patterns=patterns, check_lock=check_lock)


@mcp.tool()
def create_sheet(
    session_id: str,
    sheet_id: str,
    filename: str,
    title: str,
    paper: str = "A3",
    page: int | None = None,
    parent_sheet_id: str = "root",
    use_page_frame: bool = True,
) -> dict[str, Any]:
    """Add a new schematic sheet (`A4`/`A3`/`A2`/`A1`) to the session hierarchy with unique UUID and `#PWR` offset."""
    sess = get_session(session_id)
    return sess.create_sheet(
        sheet_id=sheet_id,
        filename=filename,
        title=title,
        paper=paper,
        page=page,
        parent_sheet_id=parent_sheet_id,
        use_page_frame=use_page_frame,
    )


@mcp.tool()
def add_subsheet(
    session_id: str,
    parent_sheet_id: str,
    child_sheet_id: str,
    x: float,
    y: float,
    w: float,
    h: float,
    pins: list[dict[str, Any]] | None = None,
    fill_rgb: list[int] | None = None,
    border_rgb: list[int] | None = None,
    display_name: str | None = None,
) -> dict[str, Any]:
    """Place a hierarchical `(sheet ...)` block with typed `(pin ...)` ports on `parent_sheet_id`, returning exact pin coords."""
    sess = get_session(session_id)
    return sess.add_subsheet(
        parent_sheet_id=parent_sheet_id,
        child_sheet_id=child_sheet_id,
        x=x,
        y=y,
        w=w,
        h=h,
        pins=pins,
        fill_rgb=fill_rgb,
        border_rgb=border_rgb,
        display_name=display_name,
    )


@mcp.tool()
def customize_symbol(
    source_lib: str,
    source_symbol: str,
    target_lib_path: str,
    new_name: str | None = None,
    units: list[dict[str, Any]] | None = None,
    left: list[str | None] | None = None,
    right: list[str | None] | None = None,
    top: list[str | None] | None = None,
    bottom: list[str | None] | None = None,
    collapse_pins: dict[str, list[str]] | None = None,
    pin_type_overrides: dict[str, str] | None = None,
    properties_override: dict[str, str] | None = None,
    min_width: float = 15.24,
    min_height: float = 10.16,
    register_in_session: str | None = None,
    register_lib_name: str | None = None,
) -> dict[str, Any]:
    """Flatten `(extends ...)`, reorder pins by signal flow, stack hidden duplicate power pins, or split into multi-unit symbols."""
    search_dirs: list[Path] = []
    sess = None
    if register_in_session:
        sess = get_session(register_in_session)
        search_dirs = [sess.project_dir] + sess.extra_lib_dirs

    res = _customize_symbol(
        source_lib=source_lib,
        source_symbol=source_symbol,
        target_lib_path=target_lib_path,
        new_name=new_name,
        units=units,
        left=left,
        right=right,
        top=top,
        bottom=bottom,
        collapse_pins=collapse_pins,
        pin_type_overrides=pin_type_overrides,
        properties_override=properties_override,
        min_width=min_width,
        min_height=min_height,
        search_dirs=search_dirs,
    )
    if sess is not None:
        lib_path = Path(res["target_lib"])
        lname = register_lib_name or lib_path.stem
        sess.register_project_lib(lname, lib_path)
    return res


@mcp.tool()
def apply_block_ops(
    session_id: str,
    sheet_id: str,
    block_name: str,
    ops: list[dict[str, Any]],
    replace: bool = True,
) -> dict[str, Any]:
    """Execute a batched list of pin-anchored placement, routing, table, frame, diagram, and note ops on a sheet."""
    sess = get_session(session_id)
    return sess.apply_block_ops(sheet_id=sheet_id, block_name=block_name, ops=ops, replace=replace)


@mcp.tool()
def move_block(
    session_id: str,
    sheet_id: str,
    block_name: str,
    dx: float,
    dy: float,
) -> dict[str, Any]:
    """Translate a named block and all of its internal absolute coords by `(dx, dy)` (snapped to 1.27 mm grid)."""
    sess = get_session(session_id)
    return sess.move_block(sheet_id=sheet_id, block_name=block_name, dx=dx, dy=dy)


@mcp.tool()
def annotate_sheet_xrefs(session_id: str) -> dict[str, Any]:
    """Auto-annotate every inter-sheet global label with `'From Sh. XX'` / `'To Sh. XX'` references."""
    sess = get_session(session_id)
    return sess.annotate_sheet_xrefs()


@mcp.tool()
def write_project(session_id: str) -> dict[str, Any]:
    """Emit all `.kicad_sch` files in the session (with auto-split 4-way wire junctions) and persist the manifest."""
    sess = get_session(session_id)
    return sess.write_project()


@mcp.tool()
def query_sheet_layout(sch_path: str) -> dict[str, Any]:
    """Inspect any `.kicad_sch` to retrieve exact pin coords, symbol bounding boxes, content bounds, and free zones."""
    return _query_sheet_layout(sch_path)


@mcp.tool()
def audit_geometry(
    sch_path: str,
    grid_mm: float = 1.27,
    check_vertical_pullups: bool = True,
    max_gnd_stem_mm: float = 5.08,
    proj_fp_dir: str | None = None,
    allowed_lga_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Audit collisions (symbol/wire/GND/text), off-grid pins/wires, unsplit T/4-way crossings, long GND stems, and horizontal pull-ups."""
    return _audit_geometry(
        sch_path=sch_path,
        grid_mm=grid_mm,
        check_vertical_pullups=check_vertical_pullups,
        max_gnd_stem_mm=max_gnd_stem_mm,
        proj_fp_dir=proj_fp_dir,
        allowed_lga_refs=allowed_lga_refs,
    )


@mcp.tool()
def run_erc_and_bom_audit(
    sch_path: str,
    severity: str = "all",
    min_passive: str = "0603",
    allow_0402_values: list[str] | None = None,
    forbid_packages: list[str] | None = None,
    allowed_package_refs: list[str] | None = None,
    proj_fp_dir: str | None = None,
) -> dict[str, Any]:
    """Run lock-safe `kicad-cli` ERC (`--severity-all`) + BOM completeness + passive/package policy audit."""
    return _run_erc_and_bom_audit(
        sch_path=sch_path,
        severity=severity,
        min_passive=min_passive,
        allow_0402_values=allow_0402_values,
        forbid_packages=forbid_packages,
        allowed_package_refs=allowed_package_refs,
        proj_fp_dir=proj_fp_dir,
    )


@mcp.tool()
def diff_netlists(
    baseline_path: str,
    current_path: str,
    ignore_tp: bool = True,
) -> dict[str, Any]:
    """Compare two `.net` or `.kicad_sch` files by exact pin-set connectivity (`zero_electrical_drift`)."""
    return _diff_netlists(baseline_path=baseline_path, current_path=current_path, ignore_tp=ignore_tp)


@mcp.tool()
def render_sheet_crop(
    sch_path: str,
    page: int = 1,
    dpi: int = 150,
    crop_bbox_mm: list[float] | None = None,
    focus_refs: list[str] | None = None,
    margin_mm: float = 15.0,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Export PDF via `kicad-cli` (staged in `%TEMP%`) and render full page, bbox crop, or `focus_refs` crop to PNG."""
    return _render_sheet_crop(
        sch_path=sch_path,
        page=page,
        dpi=dpi,
        crop_bbox_mm=crop_bbox_mm,
        focus_refs=focus_refs,
        margin_mm=margin_mm,
        out_png=out_png,
    )


if __name__ == "__main__":
    mcp.run()
