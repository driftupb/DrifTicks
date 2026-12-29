"""KiCad 10 Surgical Schematic Editing, Semantic Analysis & EE-Review MCP Server (`kicad_sch_edit`).

Complements `kicad_sch_lib` (read-only library/ERC) and `kicad_sch_author` (greenfield
manifest-driven generation) by enabling:
- Surgical in-place AST edits (`patch_component_properties`, `nudge_elements` with wire
  rubber-banding, `sync_symbol_from_lib`, atomic `apply_patch_batch` with zero-drift guard)
- Semantic circuit understanding (`trace_signal_path`, `extract_power_tree`,
  `detect_subcircuits`, `map_sheet_interfaces`)
- EE-level static analysis & revision diffing (`audit_electrical_rules`, `diff_schematic_revisions`)

Run over stdio:
    python -m tools.kicad_sch_edit_mcp.server
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .patch import (
    apply_patch_batch as _apply_patch_batch,
    nudge_elements as _nudge_elements,
    patch_component_properties as _patch_component_properties,
    sync_symbol_from_lib as _sync_symbol_from_lib,
)
from .review import (
    audit_electrical_rules as _audit_electrical_rules,
    diff_schematic_revisions as _diff_schematic_revisions,
)
from .semantics import (
    detect_subcircuits as _detect_subcircuits,
    extract_power_tree as _extract_power_tree,
    map_sheet_interfaces as _map_sheet_interfaces,
    trace_signal_path as _trace_signal_path,
)

mcp = FastMCP("kicad_sch_edit")


@mcp.tool()
def patch_component_properties(
    sch_path: str,
    patches: list[dict[str, Any]],
    traverse_hierarchy: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Batch-update `Value`, `Footprint`, `MPN`, `Datasheet`, `dnp`, `in_bom`, or custom properties in-place without touching coordinates or UUIDs."""
    return _patch_component_properties(
        sch_path=sch_path,
        patches=patches,
        traverse_hierarchy=traverse_hierarchy,
        dry_run=dry_run,
    )


@mcp.tool()
def nudge_elements(
    sch_path: str,
    nudges: list[dict[str, Any]],
    dry_run: bool = False,
) -> dict[str, Any]:
    """Surgically shift component Ref/Value fields, labels, text boxes, or symbols (with automatic wire rubber-banding) in-place."""
    return _nudge_elements(sch_path=sch_path, nudges=nudges, dry_run=dry_run)


@mcp.tool()
def sync_symbol_from_lib(
    sch_path: str,
    lib_id: str,
    source_lib_path: str,
    source_symbol: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Refresh an embedded `(lib_symbols ...)` entry in-place from a `.kicad_sym` file to clear `lib_symbol_mismatch` warnings."""
    return _sync_symbol_from_lib(
        sch_path=sch_path,
        lib_id=lib_id,
        source_lib_path=source_lib_path,
        source_symbol=source_symbol,
        dry_run=dry_run,
    )


@mcp.tool()
def apply_patch_batch(
    root_sch_path: str,
    property_patches: list[dict[str, Any]] | None = None,
    nudges_by_sheet: dict[str, list[dict[str, Any]]] | None = None,
    allow_netlist_change: bool = False,
    run_geometry_check: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Atomically apply property patches + nudges in `%TEMP%`, verify zero unintended netlist drift + geometry, and commit only if clean."""
    return _apply_patch_batch(
        root_sch_path=root_sch_path,
        property_patches=property_patches,
        nudges_by_sheet=nudges_by_sheet,
        allow_netlist_change=allow_netlist_change,
        run_geometry_check=run_geometry_check,
        dry_run=dry_run,
    )


@mcp.tool()
def trace_signal_path(
    sch_or_net: str,
    start: str,
    max_hops: int = 8,
) -> dict[str, Any]:
    """Walk from a pin (`'J1.1'`, `'U5.15'`) or net (`'RF_ANT_50R'`) across series passives and return the end-to-end signal chain + shunt branches."""
    return _trace_signal_path(sch_or_net=sch_or_net, start=start, max_hops=max_hops)


@mcp.tool()
def extract_power_tree(sch_or_net: str) -> dict[str, Any]:
    """Trace power rails, inter-rail conversion/filtering devices, powered ICs, and total decoupling capacitance per rail."""
    return _extract_power_tree(sch_or_net=sch_or_net)


@mcp.tool()
def detect_subcircuits(sch_or_net: str) -> dict[str, Any]:
    """Detect resistor dividers (ratio/Vout), RC low-pass filters (fc in Hz), LED chains (I_LED in mA), and pull-up/pull-down resistors."""
    return _detect_subcircuits(sch_or_net=sch_or_net)


@mcp.tool()
def map_sheet_interfaces(root_sch_path: str) -> dict[str, Any]:
    """Map global/hierarchical labels across all sheets and flag orphaned global labels or multi-output direction conflicts."""
    return _map_sheet_interfaces(root_sch_path=root_sch_path)


@mcp.tool()
def audit_electrical_rules(
    sch_or_net: str,
    min_led_ma: float = 0.5,
    max_led_ma: float = 20.0,
) -> dict[str, Any]:
    """Run EE-level design checks beyond KiCad ERC (missing I2C pull-ups, un-decoupled IC rails, voltage-domain pull-up mismatches, LED current range)."""
    return _audit_electrical_rules(sch_or_net=sch_or_net, min_led_ma=min_led_ma, max_led_ma=max_led_ma)


@mcp.tool()
def diff_schematic_revisions(
    old_sch_or_net: str,
    new_sch_or_net: str,
    ignore_tp: bool = True,
) -> dict[str, Any]:
    """Generate a high-level engineering changelog (added/removed/modified parts, net topology diff, revision summary) between two revisions."""
    return _diff_schematic_revisions(old_sch_or_net=old_sch_or_net, new_sch_or_net=new_sch_or_net, ignore_tp=ignore_tp)


if __name__ == "__main__":
    mcp.run()
