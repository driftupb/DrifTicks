"""KiCad 10 Deterministic PCB Layout Authoring, Optimization & Verification MCP Server (`kicad_pcb_author`).

Companion authoring & combinatorial-solver MCP to read-only `kicad_pcb_mcp`.
Implements the 7-stage deterministic headless PCB layout methodology:
  Stage 0: JLC3313/fab stackup & DRC presets, IPC-2152 current capacity, `.kicad_pro` netclasses
  Stage 1: Functional IC clustering & VF2 structural isomorphism for replicated channels
  Stage 2: OR-Tools CP-SAT local IC-cluster placer (with via halos & decoupling constraints) + replication
  Stage 3: Multi-start Simulated Annealing macro floorplanner (MST crossings + pinring hook)
  Stage 4: Deterministic Tier-1 decoupling via fanout, planes, and QSPICE rule-of-thumb PDN gate
  Stage 5: Headless FreeRouting Specctra DSN/SES bridge + zone refill + DRC
  Stage 6: CP-SAT Point-Feature Label Placement (RefDes) with automatic F.SilkS callout arrows

Run over stdio:
    python -m tools.kicad_pcb_author_mcp.server
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .board_bootstrap import bootstrap_board_from_schematic as _bootstrap_board_from_schematic
from .cluster_solver import (
    replicate_cluster_layout as _replicate_cluster_layout,
    solve_local_cluster as _solve_local_cluster,
)
from .clustering import extract_clusters_and_blocks as _extract_clusters_and_blocks
from .floorplan_solver import (
    audit_placement_quality as _audit_placement_quality,
    solve_floorplan as _solve_floorplan,
)
from .pcbnew_ops import apply_board_ops as _apply_board_ops, extract_rich_board as _extract_rich_board
from .routing_and_pdn import (
    add_decoupling_fanout_and_planes as _add_decoupling_fanout_and_planes,
    run_freerouting as _run_freerouting,
    sim_pdn_from_placement as _sim_pdn_from_placement,
)
from .rules import (
    STACKUP_PRESETS,
    apply_stackup_and_drc_preset as _apply_stackup_and_drc_preset,
    calc_current_capacity as _calc_current_capacity,
    setup_pcb_netclasses as _setup_pcb_netclasses,
)
from .silkscreen import place_refdes_and_arrows as _place_refdes_and_arrows

mcp = FastMCP("kicad_pcb_author")


# ---------------------------------------------------------------------------
# Stage 0: From-Scratch Bootstrap, Stackup, DRC, IPC-2152 & Netclasses
# ---------------------------------------------------------------------------
@mcp.tool()
def bootstrap_board_from_schematic(
    sch_path: str,
    output_pcb: str,
    width_mm: float = 100.0,
    height_mm: float = 100.0,
    corner_radius_mm: float = 4.0,
    origin_x_mm: float = 50.0,
    origin_y_mm: float = 50.0,
    stackup_preset: str = "JLCPCB_4L_JLC3313_1oz",
    corner_mounting_holes: dict[str, Any] | None = None,
    edge_connectors: list[dict[str, Any]] | None = None,
    locked_placements: list[dict[str, Any]] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Create a brand-new KiCad 10 `.kicad_pcb` directly from a `.kicad_sch` schematic with zero
    manual GUI import: generates rounded-corner `Edge.Cuts`, imports all footprints & nets,
    applies the mandated 4L stackup (L1=Sig/Pwr, L2=GND, L3=+3V3, L4=Sig), and declaratively
    places & locks corner mounting holes and edge-assigned connectors.
    """
    return _bootstrap_board_from_schematic(
        sch_path=sch_path,
        output_pcb=output_pcb,
        width_mm=width_mm,
        height_mm=height_mm,
        corner_radius_mm=corner_radius_mm,
        origin_x_mm=origin_x_mm,
        origin_y_mm=origin_y_mm,
        stackup_preset=stackup_preset,
        corner_mounting_holes=corner_mounting_holes,
        edge_connectors=edge_connectors,
        locked_placements=locked_placements,
        force=force,
    )


@mcp.tool()
def list_stackup_presets() -> dict[str, Any]:
    """List available fabrication stackup & DRC presets (e.g. `JLCPCB_4L_JLC3313_1oz`)."""
    return {
        name: {
            "description": cfg["description"],
            "board_thickness_mm": cfg["board_thickness_mm"],
            "copper_finish": cfg["copper_finish"],
            "drc": cfg["drc"],
        }
        for name, cfg in STACKUP_PRESETS.items()
    }


@mcp.tool()
def apply_stackup_and_drc_preset(
    pcb_path: str,
    preset: str = "JLCPCB_4L_JLC3313_1oz",
    output_pcb: str | None = None,
    hv_netclasses: list[dict[str, Any]] | None = None,
    write_dru: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Apply a verified stackup (e.g. JLC3313 4L) to `.kicad_pcb`, update `.kicad_pro` DRC rules,
    generate `.kicad_dru` custom constraints, and return reference 50/90/100 Ohm trace geometries.
    """
    return _apply_stackup_and_drc_preset(
        pcb_path=pcb_path,
        preset=preset,
        output_pcb=output_pcb,
        hv_netclasses=hv_netclasses,
        write_dru=write_dru,
        force=force,
    )


@mcp.tool()
def calc_current_capacity(
    current_a: float,
    temp_rise_c: float = 10.0,
    copper_oz: float = 1.0,
    is_internal: bool = False,
    has_adjacent_plane: bool = True,
    via_drill_mm: float = 0.30,
    via_plating_um: float = 20.0,
    trace_length_mm: float = 20.0,
    ambient_c: float = 25.0,
) -> dict[str, Any]:
    """Compute IPC-2152 trace width (mm/mil), DC voltage drop, and required parallel via count."""
    return _calc_current_capacity(
        current_a=current_a,
        temp_rise_c=temp_rise_c,
        copper_oz=copper_oz,
        is_internal=is_internal,
        has_adjacent_plane=has_adjacent_plane,
        via_drill_mm=via_drill_mm,
        via_plating_um=via_plating_um,
        trace_length_mm=trace_length_mm,
        ambient_c=ambient_c,
    )


@mcp.tool()
def setup_pcb_netclasses(
    pro_path: str,
    pcb_path: str | None = None,
    power_rails: list[dict[str, Any]] | None = None,
    controlled_impedances: list[dict[str, Any]] | None = None,
    default_class: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Compute trace widths/gaps from stackup impedance + IPC-2152 current specs and write `.kicad_pro` netclasses."""
    return _setup_pcb_netclasses(
        pro_path=pro_path,
        pcb_path=pcb_path,
        power_rails=power_rails,
        controlled_impedances=controlled_impedances,
        default_class=default_class,
        force=force,
    )


# ---------------------------------------------------------------------------
# Stage 1: Functional Clustering & Isomorphic Block Detection
# ---------------------------------------------------------------------------
@mcp.tool()
def extract_clusters_and_blocks(
    path: str,
    max_hops: int = 2,
    min_iso_components: int = 3,
    include_decoupling_bindings: bool = True,
    intent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Partition a `.kicad_pcb` or `.kicad_sch` into active-IC functional clusters, bind decoupling
    caps to target IC power pins, and detect copy-pasted isomorphic blocks via VF2 graph matching.
    """
    return _extract_clusters_and_blocks(
        path=path,
        max_hops=max_hops,
        min_iso_components=min_iso_components,
        include_decoupling_bindings=include_decoupling_bindings,
        intent=intent,
    )


# ---------------------------------------------------------------------------
# Stage 2: CP-SAT Local IC-Cluster Placement & Replication
# ---------------------------------------------------------------------------
@mcp.tool()
def solve_local_cluster(
    pcb_path: str,
    anchor_ref: str,
    passive_refs: list[str],
    grid_mm: float = 0.1,
    ic_clearance_mm: float = 0.55,
    passive_clearance_mm: float = 0.35,
    board_edge_margin_mm: float = 0.6,
    decoupling_max_dist_mm: float = 3.5,
    decoupling_via_halo_mm: float = 0.85,
    enable_via_halos: bool = True,
    plane_nets: list[str] | None = None,
    respect_board_obstacles: bool = True,
    use_external_net_gravity: bool = True,
    include_anchor_power_rails: bool = True,
    alpha_compactness: float = 1.2,
    gamma_anti_sprawl: float = 0.12,
    search_radius_mm: float = 18.0,
    time_limit_s: float = 8.0,
    decoupling_overrides: list[dict[str, Any]] | None = None,
    side_preferences: dict[str, str] | None = None,
    paired_components: list[list[str]] | None = None,
    keep_order: list[dict[str, Any]] | None = None,
    hot_loop_nets: list[str] | None = None,
    semantic_rules: list[dict[str, Any]] | None = None,
    output_pcb: str | None = None,
    create_group: bool = True,
    refill_zones: bool = True,
) -> dict[str, Any]:
    """Deterministically place passives `(x, y, rot)` around locked `anchor_ref` using OR-Tools CP-SAT.

    Enforces hard board-wide obstacle avoidance (`respect_board_obstacles=True`), external net gravity
    toward connectors/neighbor ICs, anchor power-rail awareness, outward GND via halos for ALL
    shunt-to-GND caps, LLM semantic rules (`adjacent_indicator`, `serviceable`, `inline_corridor`),
    and automatic zone refill.
    """
    return _solve_local_cluster(
        pcb_path=pcb_path,
        anchor_ref=anchor_ref,
        passive_refs=passive_refs,
        grid_mm=grid_mm,
        ic_clearance_mm=ic_clearance_mm,
        passive_clearance_mm=passive_clearance_mm,
        board_edge_margin_mm=board_edge_margin_mm,
        decoupling_max_dist_mm=decoupling_max_dist_mm,
        decoupling_via_halo_mm=decoupling_via_halo_mm,
        enable_via_halos=enable_via_halos,
        plane_nets=plane_nets,
        respect_board_obstacles=respect_board_obstacles,
        use_external_net_gravity=use_external_net_gravity,
        include_anchor_power_rails=include_anchor_power_rails,
        alpha_compactness=alpha_compactness,
        gamma_anti_sprawl=gamma_anti_sprawl,
        search_radius_mm=search_radius_mm,
        time_limit_s=time_limit_s,
        decoupling_overrides=decoupling_overrides,
        side_preferences=side_preferences,
        paired_components=paired_components,
        keep_order=keep_order,
        hot_loop_nets=hot_loop_nets,
        semantic_rules=semantic_rules,
        output_pcb=output_pcb,
        create_group=create_group,
        refill_zones=refill_zones,
    )


@mcp.tool()
def replicate_cluster_layout(
    pcb_path: str,
    source_anchor: str,
    target_anchor: str,
    ref_map: dict[str, str],
    target_anchor_xy: list[float] | None = None,
    target_anchor_rot_deg: float | None = None,
    output_pcb: str | None = None,
    group_name: str | None = None,
) -> dict[str, Any]:
    """Stamp a solved canonical cluster's relative `(dx, dy, drot)` layout onto an isomorphic block."""
    return _replicate_cluster_layout(
        pcb_path=pcb_path,
        source_anchor=source_anchor,
        target_anchor=target_anchor,
        ref_map=ref_map,
        target_anchor_xy=target_anchor_xy,
        target_anchor_rot_deg=target_anchor_rot_deg,
        output_pcb=output_pcb,
        group_name=group_name,
    )


# ---------------------------------------------------------------------------
# Stage 3: Inter-Group Macro Floorplanning
# ---------------------------------------------------------------------------
@mcp.tool()
def synthesize_layout(pcb_path: str) -> dict[str, Any]:
    """Plan from a fresh bootstrap with mechanical locks only. Read-only.

    Infer the connectivity hierarchy, evaluate protected two-lane interfaces and
    reserve analytical escapes before filling free space. Inspect interfaces,
    access, bindings and unresolved nets. ok means placement checks passed,
    not electrical completeness. Use footprints and tracks together in
    apply_board_ops on a copy, then run native DRC with schematic parity.
    """
    from .synthesis import synthesize_layout as plan
    return plan(_extract_rich_board(pcb_path))


@mcp.tool()
def plan_from_interfaces(pcb_path: str, fixed: dict[str, list[float]],
                         intent: dict[str, Any] | None = None,
                         margin_mm: float = 1.0, gap_mm: float = 0.15,
                         corridors: list[list[float]] | None = None,
                         probe_banks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Plan a front-side board without writing. Supply fixed {ref:[x,y,angle]} anchors.
    Intent accepts owners {passive:anchor}, links [{from:"U1.1",to:"R1.1",max_mm:3}],
    and defer_test_points. Optional probe_banks use name, center [x,y], rows of TP refs and pitch (mm) on B.Cu.
    ok checks declared links, inferred capacitor distances and rectangular geometry. Review bindings and run DRC.
    """
    from .constructive import construct_placement
    return construct_placement(_extract_rich_board(pcb_path), fixed, intent, margin_mm, gap_mm, corridors, probe_banks)


@mcp.tool()
def audit_electrical_links(pcb_path: str, intent: dict[str, Any],
                           corridors: list[list[float]] | None = None,
                           bindings: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Verify links, optional plan_from_interfaces bindings and empty corridors on disk."""
    from .intent import compile_intent, audit_links, audit_corridors, audit_bindings
    board = _extract_rich_board(pcb_path, include_tracks=bool(corridors))
    parts = {p["ref"]: p for p in board["footprints"]}
    spaces = audit_corridors(board, corridors) if corridors else []
    _, links = compile_intent(parts, intent)
    caps = audit_bindings(parts, bindings or [])
    if not links and not spaces and not caps:
        raise ValueError("Provide at least one electrical link, capacitor binding or routing corridor")
    checks = audit_links(parts, links)
    ok = all(c["ok"] for c in checks + spaces) and all(c["within_target"] for c in caps)
    return {"ok": ok, "links": checks, "corridors": spaces, "bindings": caps}


@mcp.tool()
def solve_floorplan(
    pcb_path: str,
    clusters: list[dict[str, Any]],
    locked_clusters: list[str] | None = None,
    board_bbox_mm: list[float] | None = None,
    edge_margin_mm: float = 1.5,
    corridor_mm: float = 1.5,
    grid_mm: float = 0.5,
    zone_targets: dict[str, list[float]] | None = None,
    net_weights: dict[str, float] | None = None,
    chain_groups: list[list[str]] | None = None,
    auto_dock_frontends: bool = True,
    weight_crossings: float = 8.0,
    weight_wirelength: float = 1.0,
    iterations: int = 1200,
    restarts: int = 3,
    seed: int = 42,
    mcu_anchor_cluster: str | None = None,
    output_pcb: str | None = None,
) -> dict[str, Any]:
    """Optimize inter-group rigid macro `(x, y, rot)` placement via multi-start Simulated Annealing,
    directly minimizing exact MST ratsnest crossings, wirelength, overlap, and zone violations.
    """
    return _solve_floorplan(
        pcb_path=pcb_path,
        clusters=clusters,
        locked_clusters=locked_clusters,
        board_bbox_mm=board_bbox_mm,
        edge_margin_mm=edge_margin_mm,
        corridor_mm=corridor_mm,
        grid_mm=grid_mm,
        zone_targets=zone_targets,
        net_weights=net_weights,
        chain_groups=chain_groups,
        auto_dock_frontends=auto_dock_frontends,
        weight_crossings=weight_crossings,
        weight_wirelength=weight_wirelength,
        iterations=iterations,
        restarts=restarts,
        seed=seed,
        mcu_anchor_cluster=mcu_anchor_cluster,
        output_pcb=output_pcb,
    )


@mcp.tool()
def audit_placement_quality(
    pcb_path: str,
    pad_edge_min_mm: float = 0.30,
    max_esd_rf_dist_mm: float = 15.0,
    max_frontend_ic_dist_mm: float = 25.0,
) -> dict[str, Any]:
    """Fail-fast mechanical & EE placement audit: checks out-of-board pads, courtyard overlaps,
    and connector-to-ESD/RF/front-end-IC docking distances.
    """
    return _audit_placement_quality(
        pcb_path=pcb_path,
        pad_edge_min_mm=pad_edge_min_mm,
        max_esd_rf_dist_mm=max_esd_rf_dist_mm,
        max_frontend_ic_dist_mm=max_frontend_ic_dist_mm,
    )


# ---------------------------------------------------------------------------
# Stage 4 & 5: Fanout, QSPICE PDN Verification & FreeRouting
# ---------------------------------------------------------------------------
@mcp.tool()
def add_decoupling_fanout_and_planes(
    pcb_path: str,
    output_pcb: str | None = None,
    cap_refs: list[str] | None = None,
    plane_nets: list[str] | None = None,
    stub_length_mm: float = 0.75,
    stub_width_mm: float = 0.30,
    via_size_mm: float = 0.55,
    via_drill_mm: float = 0.30,
    add_gnd_plane_layer: str | None = "In1.Cu",
    add_pwr_plane_layer: str | None = "In2.Cu",
    pwr_plane_net: str | None = "+3V3",
    add_perimeter_stitching_mm: float | None = None,
    corridors: list[list[float]] | None = None,
    fill_zones: bool = True,
    include_plane_probes: bool = False,
) -> dict[str, Any]:
    """Drop locked Tier-1 short stubs + vias on capacitor pads for BOTH `GND` (L2 `In1.Cu`)
    and `+3V3` (L3 `In2.Cu`) planes, and pour/refill both internal planes.
    """
    return _add_decoupling_fanout_and_planes(
        pcb_path=pcb_path,
        output_pcb=output_pcb,
        cap_refs=cap_refs,
        plane_nets=plane_nets,
        stub_length_mm=stub_length_mm,
        stub_width_mm=stub_width_mm,
        via_size_mm=via_size_mm,
        via_drill_mm=via_drill_mm,
        add_gnd_plane_layer=add_gnd_plane_layer,
        add_pwr_plane_layer=add_pwr_plane_layer,
        pwr_plane_net=pwr_plane_net,
        add_perimeter_stitching_mm=add_perimeter_stitching_mm,
        corridors=corridors,
        fill_zones=fill_zones,
        include_plane_probes=include_plane_probes,
    )


@mcp.tool()
def sim_pdn_from_placement(
    pcb_path: str,
    rail_net: str,
    target_ic_ref: str,
    target_impedance_ohm: float = 0.5,
    source_inductance_nh: float = 15.0,
    source_resistance_ohm: float = 0.08,
    f_start_hz: float = 1e3,
    f_stop_hz: float = 500e6,
    trace_width_mm: float = 0.30,
    via_drill_mm: float = 0.30,
    ref_gnd_layer: str = "In1.Cu",
    out_cir: str | None = None,
    run_qspice: bool = True,
    plot_png: str | None = None,
) -> dict[str, Any]:
    """Extract rule-of-thumb PDN parasitics (stackup L', via L, MLCC ESL/ESR + DC bias) from placed
    coordinates, emit a QSPICE AC impedance testbench, and optionally run QSPICE via `qspice_mcp`.
    """
    return _sim_pdn_from_placement(
        pcb_path=pcb_path,
        rail_net=rail_net,
        target_ic_ref=target_ic_ref,
        target_impedance_ohm=target_impedance_ohm,
        source_inductance_nh=source_inductance_nh,
        source_resistance_ohm=source_resistance_ohm,
        f_start_hz=f_start_hz,
        f_stop_hz=f_stop_hz,
        trace_width_mm=trace_width_mm,
        via_drill_mm=via_drill_mm,
        ref_gnd_layer=ref_gnd_layer,
        out_cir=out_cir,
        run_qspice=run_qspice,
        plot_png=plot_png,
    )


@mcp.tool()
def run_freerouting(
    pcb_path: str,
    output_pcb: str | None = None,
    dsn_path: str | None = None,
    freerouting_jar: str | None = None,
    max_passes: int = 20,
    timeout_s: int = 300,
    fill_zones_after: bool = True,
    run_drc: bool = True,
) -> dict[str, Any]:
    """Export Specctra `.dsn`, run FreeRouting CLI headlessly if available, import `.ses`, refill zones, and run DRC."""
    return _run_freerouting(
        pcb_path=pcb_path,
        output_pcb=output_pcb,
        dsn_path=dsn_path,
        freerouting_jar=freerouting_jar,
        max_passes=max_passes,
        timeout_s=timeout_s,
        fill_zones_after=fill_zones_after,
        run_drc=run_drc,
    )


# ---------------------------------------------------------------------------
# Stage 6: Silkscreen RefDes & Callout-Arrow Placement + Low-Level Batch Apply
# ---------------------------------------------------------------------------
@mcp.tool()
def place_refdes_and_arrows(
    pcb_path: str,
    refs: list[str] | None = None,
    layer: str = "F.Cu",
    char_size_mm: float = 0.80,
    pad_clearance_mm: float = 0.18,
    text_clearance_mm: float = 0.15,
    enable_callout_arrows: bool = True,
    max_arrow_dist_mm: float = 8.0,
    assembly_fallback: bool = False,
    time_limit_s: float = 5.0,
    output_pcb: str | None = None,
) -> dict[str, Any]:
    """Optimize RefDes silkscreen positions (CP-SAT PFLP) avoiding exposed pads/vias, with automatic
    `F.SilkS` leader-line callout arrows when dense components have no open adjacent slot.
    Opt-in assembly_fallback moves unresolved labels to Fab instead and disables arrows.
    """
    return _place_refdes_and_arrows(
        pcb_path=pcb_path,
        refs=refs,
        layer=layer,
        char_size_mm=char_size_mm,
        pad_clearance_mm=pad_clearance_mm,
        text_clearance_mm=text_clearance_mm,
        enable_callout_arrows=enable_callout_arrows,
        max_arrow_dist_mm=max_arrow_dist_mm,
        assembly_fallback=assembly_fallback,
        time_limit_s=time_limit_s,
        output_pcb=output_pcb,
    )


@mcp.tool()
def apply_board_ops(
    pcb_path: str,
    ops: dict[str, Any],
    output_pcb: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Atomically apply batched board mutations (footprint transforms, board outline, PCB groups,
    locked tracks/vias, zones, RefDes, silk lines, DSN export / SES import) to `output_pcb`.
    """
    return _apply_board_ops(pcb_path=pcb_path, ops=ops, output_pcb=output_pcb, force=force)


@mcp.tool()
def inspect_rich_board(pcb_path: str) -> dict[str, Any]:
    """Extract true footprint courtyards (both board and rot=0 local), local pad coordinates,
    sheet hierarchy paths, RefDes text geometry, groups, and vias (read-only).
    """
    return _extract_rich_board(pcb_path)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
