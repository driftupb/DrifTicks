"""Stages 4 & 5: Tier-1 Decoupling Fanout & Power Planes, Rule-of-Thumb QSPICE PDN
Verification, and Headless FreeRouting Specctra DSN/SES Bridge.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from tools.kicad_pcb_mcp.impedance import _extract_layer_geometry, microstrip_z0
from tools.kicad_pcb_mcp.sexp_parser import parse_pcb_header

from .clustering import _is_decoupling_cap, _is_gnd_net, _ref_prefix
from .pcbnew_ops import apply_board_ops, extract_rich_board, get_author_scratch_dir

_C0_MM_PER_NS = 299.792458  # Speed of light in mm/ns

# Typical MLCC package ESL (nH), ESR (Ohm), and nominal DC-bias retention factor
_MLCC_PKG_PARASITICS: dict[str, tuple[float, float, float]] = {
    "0201": (0.35, 0.080, 0.55),
    "0402": (0.45, 0.035, 0.65),
    "0603": (0.65, 0.025, 0.72),
    "0805": (0.85, 0.018, 0.78),
    "1206": (1.10, 0.012, 0.85),
    "1210": (1.30, 0.010, 0.88),
}


def _parse_capacitance_f(val_str: str) -> float | None:
    """Parse common capacitor value strings (`100n`, `10uF`, `4.7u`, `47p`, `0.1uF`) into Farads."""
    if not val_str:
        return None
    s = val_str.strip().replace(",", ".")
    # Match the leading value only. In IEC notation the multiplier is the decimal point.
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([pnuµμm]?)(\d*)[fF]?(?=\s|$)", s, re.I)
    if not m:
        return None
    number, unit, fraction = m.groups()
    if fraction and (not unit or "." in number):
        return None
    num = float(number + ("." + fraction if fraction else ""))
    val = num * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "μ": 1e-6,
                 "m": 1e-3, "": 1e-6}[unit.casefold()]
    return val if 1e-13 <= val <= 1e-1 else None


def _infer_package_code(fp_id: str) -> str:
    for code in ("0201", "0402", "0603", "0805", "1206", "1210"):
        if code in (fp_id or ""):
            return code
    return "0603"


def _via_inductance_nh(height_mm: float, drill_mm: float = 0.30) -> float:
    """Goldfarb & Pucel / Bogatin via inductance approximation in nH."""
    h = max(height_mm, 0.05)
    d = max(drill_mm, 0.10)
    return 0.2 * h * (math.log((4.0 * h) / d) + 1.0)


# ---------------------------------------------------------------------------
# Stage 4A: Deterministic Tier-1 Decoupling Fanout & Power Planes
# ---------------------------------------------------------------------------
def add_decoupling_fanout_and_planes(
    pcb_path: str | Path,
    *,
    output_pcb: str | Path | None = None,
    cap_refs: list[str] | None = None,
    include_resistors: bool = True,
    plane_nets: list[str] | None = None,
    stub_length_mm: float = 0.72,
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
    """Deterministically drop locked short stubs + vias on capacitor AND resistor pads
    connected to poured internal planes (default 4L stackup: L2 `In1.Cu` = `GND`,
    L3 `In2.Cu` = `+3V3`).

    Decides which edge around each pad to drop the via on AFTER placement by scoring all
    candidate directions (axial & perpendicular) for maximum obstacle clearance rather
    than forcing vias strictly outward.
    """
    rich = extract_rich_board(pcb_path)
    from .intent import validate_corridors
    from .silkscreen import _segment_hits_box
    reserved = validate_corridors(corridors)
    footprints = sorted(rich["footprints"],key=lambda fp:fp["ref"])
    existing_vias = rich.get("vias", [])
    target_plane_nets = {n.upper() for n in (plane_nets if plane_nets is not None else ["GND", "+3V3"])}
    if pwr_plane_net:
        target_plane_nets.add(pwr_plane_net.upper())

    def _matches_plane_net(net_name: str) -> bool:
        if not net_name:
            return False
        if _is_gnd_net(net_name) and "GND" in target_plane_nets:
            return True
        leaf = net_name.rsplit("/", 1)[-1].upper()
        return leaf in target_plane_nets or net_name.upper() in target_plane_nets

    # Obstacle list (pads + existing vias) for clearance-maximizing via selection
    obstacles: list[tuple[float, float, float, str]] = []
    for fp in footprints:
        for p in fp.get("pads", []):
            r = 0.5 * max(p["w"], p["h"])
            obstacles.append((p["x"], p["y"], r, p.get("net", "")))
    for v in existing_vias:
        obstacles.append((v["x"], v["y"], 0.5 * v["size_mm"], v.get("net", "")))

    cap_filter = set(cap_refs) if cap_refs else None
    allowed_prefixes = ("C", "R") if include_resistors else ("C",)
    tracks_to_add: list[dict[str, Any]] = []
    vias_to_add: list[dict[str, Any]] = []
    fanned_parts: list[dict[str, Any]] = []
    skipped_pads: list[str] = []

    board_bb = rich.get("board_bbox_mm")
    via_r = 0.5 * via_size_mm
    min_clr = 0.20

    def _clearance_margin(vx: float, vy: float, net_name: str, self_pad_xy: tuple[float, float]) -> float:
        """Return minimum clearance margin to any obstacle (negative = illegal collision)."""
        for l,t,r,b in reserved:
            if l-via_r <= vx <= r+via_r and t-via_r <= vy <= b+via_r:
                return -1.
        if board_bb:
            edge_m = min(
                (vx - via_r) - (board_bb[0] + 0.40),
                (vy - via_r) - (board_bb[1] + 0.40),
                (board_bb[2] - 0.40) - (vx + via_r),
                (board_bb[3] - 0.40) - (vy + via_r),
            )
            if edge_m < 0.0:
                return edge_m
        best_m = 999.0
        for ox, oy, orad, onet in obstacles:
            # Skip the pad we are fanning out FROM
            if onet == net_name and abs(ox - self_pad_xy[0]) < 1e-3 and abs(oy - self_pad_xy[1]) < 1e-3:
                continue
            d = math.hypot(vx - ox, vy - oy)
            req = via_r + orad + (0.08 if onet == net_name else min_clr)
            m = d - req
            if m < 0.0:
                return m
            if m < best_m:
                best_m = m
        return best_m

    def _try_drop_via(pad: dict[str, Any], other_pad: dict[str, Any], fp_layer: str) -> list[float] | None:
        """Evaluate all 12 cardinal/diagonal directions around `pad` and pick the direction
        with the cleanest open clearance (short stub first, no forced outward-only bias).
        """
        pad_xy = (pad["x"], pad["y"])
        # Component axis (outward from other_pad) used only as a tiny tie-breaker so we avoid
        # routing directly back over the component body unless perpendiculars are blocked.
        ux = pad["x"] - other_pad["x"]
        uy = pad["y"] - other_pad["y"]
        base_ang = math.atan2(uy, ux) if math.hypot(ux, uy) > 1e-6 else 0.0
        # Evaluate 0°, ±90° (clean side exits!), ±45°, ±60°, ±30°, ±120°
        cand_offsets = [0.0, 90.0, -90.0, 45.0, -45.0, 30.0, -30.0, 60.0, -60.0, 120.0, -120.0, 135.0, -135.0]
        pad_half = 0.5 * max(pad["w"], pad["h"])
        min_step = max(stub_length_mm, pad_half + via_r + 0.22)

        for dist_mul in (1.0, 1.30, 1.65):
            step = min_step * dist_mul
            best_choice: tuple[float, float, float] | None = None
            for off_deg in cand_offsets:
                ang = base_ang + math.radians(off_deg)
                vx = round(pad["x"] + math.cos(ang) * step, 4)
                vy = round(pad["y"] + math.sin(ang) * step, 4)
                if any(_segment_hits_box(*pad_xy, vx, vy, rect, stub_width_mm/2) for rect in reserved):
                    continue
                margin = _clearance_margin(vx, vy, pad["net"], pad_xy)
                if margin >= 0.0:
                    # Score: prefer high clearance (capped at 1.0mm so we don't over-optimize far open space)
                    # and prefer clean orthogonal 0° / ±90° stubs over odd angles!
                    ortho_bonus = 0.18 if abs(off_deg) in (0.0, 90.0) else (0.08 if abs(off_deg) == 45.0 else 0.0)
                    body_pen = -0.15 if abs(off_deg) > 100.0 else 0.0
                    score = min(margin, 1.0) + ortho_bonus + body_pen
                    if best_choice is None or score > best_choice[0]:
                        best_choice = (score, vx, vy)
            if best_choice is not None:
                _, vx, vy = best_choice
                tracks_to_add.append(
                    {
                        "x1": pad["x"],
                        "y1": pad["y"],
                        "x2": vx,
                        "y2": vy,
                        "width_mm": stub_width_mm,
                        "layer": fp_layer,
                        "net": pad["net"],
                        "locked": True,
                    }
                )
                vias_to_add.append(
                    {
                        "x": vx,
                        "y": vy,
                        "size_mm": via_size_mm,
                        "drill_mm": via_drill_mm,
                        "net": pad["net"],
                        "locked": True,
                    }
                )
                obstacles.append((vx, vy, via_r, pad["net"]))
                return [vx, vy]
        return None

    vias_by_net: dict[str, int] = {}
    for fp in footprints:
        ref = fp["ref"]
        if cap_filter is not None and ref not in cap_filter:
            continue
        if include_plane_probes and _ref_prefix(ref) == "TP":
            pads = fp["pads"]
            if len(pads) != 1 or not pads[0]["is_smd"] or not _matches_plane_net(pads[0]["net"]):
                continue
            pad = pads[0]
            landing = _try_drop_via(pad, pad, fp["layer"])
            if landing is None:
                skipped_pads.append(f"{ref}.{pad['num']}({pad['net']})")
            else:
                vias_by_net[pad["net"]] = vias_by_net.get(pad["net"], 0) + 1
                fanned_parts.append({"ref": ref, "vias": {pad["net"]: landing}})
            continue
        if _ref_prefix(ref) not in allowed_prefixes:
            continue
        pads = fp.get("pads", [])
        if len(pads) != 2:
            continue
        p0, p1 = pads[0], pads[1]
        part_vias: dict[str, list[float]] = {}
        for pad, opp in ((p0, p1), (p1, p0)):
            net = pad.get("net") or ""
            if not _matches_plane_net(net):
                continue
            vxy = _try_drop_via(pad, opp, fp["layer"])
            if vxy is not None:
                part_vias[net] = vxy
                vias_by_net[net] = vias_by_net.get(net, 0) + 1
            else:
                skipped_pads.append(f"{ref}.{pad['num']}({net})")
        if part_vias:
            fanned_parts.append({"ref": ref, "vias": part_vias})

    # Avoid duplicating existing zones on the same (layer, net)
    existing_zones: set[tuple[str, str]] = set()
    try:
        from tools.kicad_pcb_mcp.pcbnew_bridge import load_board_snapshot
        snap_z = load_board_snapshot(str(pcb_path), use_cache=False)
        for z in snap_z.get("zones", []):
            existing_zones.add((z.get("layer", ""), z.get("net", "")))
    except Exception:
        pass

    zones_to_add: list[dict[str, Any]] = []
    if add_gnd_plane_layer and (add_gnd_plane_layer, "GND") not in existing_zones:
        zones_to_add.append(
            {"layer": add_gnd_plane_layer, "net": "GND", "name": "SOLID_GND", "priority": 0, "edge_inset_mm": 0.35}
        )
    if add_pwr_plane_layer and pwr_plane_net and (add_pwr_plane_layer, pwr_plane_net) not in existing_zones:
        zones_to_add.append(
            {"layer": add_pwr_plane_layer, "net": pwr_plane_net, "name": f"PWR_{pwr_plane_net}", "priority": 0, "edge_inset_mm": 0.40}
        )

    # Optional perimeter GND stitching vias
    stitch_count = 0
    bb = rich.get("board_bbox_mm")
    if add_perimeter_stitching_mm and add_perimeter_stitching_mm >= 1.5 and bb:
        pitch = float(add_perimeter_stitching_mm)
        inset = 1.2
        x0, y0, x1, y1 = bb[0] + inset, bb[1] + inset, bb[2] - inset, bb[3] - inset
        pts: list[tuple[float, float]] = []
        n_x = max(2, int((x1 - x0) / pitch))
        n_y = max(2, int((y1 - y0) / pitch))
        for i in range(n_x + 1):
            px = x0 + (x1 - x0) * i / n_x
            pts.append((px, y0))
            pts.append((px, y1))
        for j in range(1, n_y):
            py = y0 + (y1 - y0) * j / n_y
            pts.append((x0, py))
            pts.append((x1, py))
        for px, py in pts:
            if _clearance_margin(px, py, "GND", (-9999.0, -9999.0)) >= 0.0:
                vias_to_add.append(
                    {"x": round(px, 3), "y": round(py, 3), "size_mm": via_size_mm, "drill_mm": via_drill_mm, "net": "GND", "locked": True}
                )
                obstacles.append((px, py, via_r, "GND"))
                stitch_count += 1

    res = apply_board_ops(
        pcb_path,
        {
            "tracks": tracks_to_add,
            "vias": vias_to_add,
            "zones": zones_to_add,
            "fill_zones": fill_zones,
        },
        output_pcb=output_pcb,
    )
    return {
        "ok": True,
        "output_pcb": res["output_pcb"],
        "fanout_complete": not skipped_pads,
        "fanned_decoupling_caps": sum(p["ref"].startswith("C") for p in fanned_parts),
        "fanned_parts": len(fanned_parts),
        "vias_by_net": vias_by_net,
        "skipped_caps": skipped_pads,
        "added_tracks": len(tracks_to_add),
        "added_vias": len(vias_to_add),
        "perimeter_stitch_vias": stitch_count,
        "added_zones": len(zones_to_add),
        "details": fanned_parts[:20],
    }


# ---------------------------------------------------------------------------
# Stage 4B: Rule-of-Thumb Parasitic PDN Extraction & QSPICE AC Sweep
# ---------------------------------------------------------------------------
def sim_pdn_from_placement(
    pcb_path: str | Path,
    rail_net: str,
    target_ic_ref: str,
    *,
    target_impedance_ohm: float = 0.5,
    source_inductance_nh: float = 15.0,
    source_resistance_ohm: float = 0.08,
    f_start_hz: float = 1e3,
    f_stop_hz: float = 500e6,
    trace_width_mm: float = 0.30,
    via_drill_mm: float = 0.30,
    ref_gnd_layer: str = "In1.Cu",
    out_cir: str | Path | None = None,
    run_qspice: bool = True,
    plot_png: str | Path | None = None,
) -> dict[str, Any]:
    """Extract rule-of-thumb PDN parasitics (trace L' from stackup, via L_via, MLCC ESL/ESR +
    DC bias, plane cavity C) directly from placed `(x, y)` coordinates, generate a QSPICE AC
    impedance testbench (`V(vdd_ic) = Z_PDN(f)`), and optionally run it via `qspice_mcp`.
    """
    rich = extract_rich_board(pcb_path)
    hdr = parse_pcb_header(pcb_path)
    stackup_layers = hdr.get("stackup", {}).get("layers", [])

    fp_by_ref = {fp["ref"]: fp for fp in rich["footprints"]}
    if target_ic_ref not in fp_by_ref:
        raise ValueError(f"Target IC '{target_ic_ref}' not found in {pcb_path}")
    ic_fp = fp_by_ref[target_ic_ref]

    # Locate IC power pins on `rail_net`
    ic_pwr_pads = [p for p in ic_fp.get("pads", []) if p.get("net") == rail_net]
    if not ic_pwr_pads:
        raise ValueError(f"Target IC '{target_ic_ref}' has no pads on rail '{rail_net}'.")

    # Compute stackup microstrip L' (nH/mm) and via height to GND plane
    h_prepreg_mm = 0.10
    l_per_mm_nh = 0.45
    er_stack = 4.2
    if stackup_layers:
        try:
            geom = _extract_layer_geometry(stackup_layers, "F.Cu", ref_gnd_layer)
            h_prepreg_mm = geom["h_mm"]
            er_stack = geom["er"]
            z0, er_eff = microstrip_z0(
                trace_width_mm,
                h_prepreg_mm,
                geom["t_cu_mm"],
                er_stack,
                geom["solder_mask_mm"],
                geom["solder_mask_er"] or 3.5,
            )
            # Transmission-line inductance per unit length: L' = Z0 * sqrt(er_eff) / c0 (nH/mm)
            l_per_mm_nh = z0 * math.sqrt(max(er_eff, 1.0)) / _C0_MM_PER_NS
        except Exception:
            pass

    l_via_top_nh = _via_inductance_nh(h_prepreg_mm, via_drill_mm)
    board_thick = hdr.get("board_thickness_mm") or 1.6
    l_via_bot_nh = _via_inductance_nh(max(0.2, board_thick - h_prepreg_mm), via_drill_mm)

    # Find all decoupling capacitors on `rail_net`
    caps_info: list[dict[str, Any]] = []
    for fp in rich["footprints"]:
        is_decap, rnet = _is_decoupling_cap(fp)
        if not is_decap or rnet != rail_net:
            continue
        c_nom = _parse_capacitance_f(fp["value"])
        if c_nom is None:
            continue
        pkg = _infer_package_code(fp["fp_id"])
        esl_pkg, esr_pkg, bias_keep = _MLCC_PKG_PARASITICS[pkg]
        # Larger bulk caps (>4.7uF) have slightly lower ESR and stronger DC bias derating
        if c_nom >= 4.7e-6:
            bias_keep *= 0.78
            esr_pkg *= 0.7
        c_eff = c_nom * bias_keep

        # Distance from cap to nearest IC power pin on this rail
        pwr_pad = next((p for p in fp["pads"] if p.get("net") == rail_net), fp["pads"][0])
        nearest_ic_pad = min(
            ic_pwr_pads,
            key=lambda ip: math.hypot(ip["x"] - pwr_pad["x"], ip["y"] - pwr_pad["y"]),
        )
        dist_mm = math.hypot(nearest_ic_pad["x"] - pwr_pad["x"], nearest_ic_pad["y"] - pwr_pad["y"])
        l_via_pair = 2.0 * (l_via_top_nh if fp["layer"] == "F.Cu" else l_via_bot_nh)
        l_mount_nh = esl_pkg + l_via_pair + l_per_mm_nh * dist_mm
        srf_mhz = 1.0 / (2.0 * math.pi * math.sqrt(max(l_mount_nh * 1e-9 * c_eff, 1e-30))) / 1e6

        caps_info.append(
            {
                "ref": fp["ref"],
                "value": fp["value"],
                "package": pkg,
                "layer": fp["layer"],
                "c_nom_uf": round(c_nom * 1e6, 4),
                "c_eff_uf": round(c_eff * 1e6, 4),
                "dist_to_ic_pin_mm": round(dist_mm, 3),
                "target_ic_pin": nearest_ic_pad["num"],
                "esl_pkg_nh": esl_pkg,
                "l_mount_total_nh": round(l_mount_nh, 3),
                "esr_ohm": round(esr_pkg, 4),
                "srf_mhz": round(srf_mhz, 2),
            }
        )

    caps_info.sort(key=lambda c: c["dist_to_ic_pin_mm"])

    # Inter-plane parallel capacitance (rough local cluster area estimate ~ 400 mm^2)
    bb = rich.get("board_bbox_mm")
    area_mm2 = ((bb[2] - bb[0]) * (bb[3] - bb[1]) * 0.15) if bb else 400.0
    eps0_pf_per_mm = 8.854e-3
    c_plane_pf = eps0_pf_per_mm * er_stack * area_mm2 / max(h_prepreg_mm, 0.05)

    # Generate QSPICE `.cir` netlist
    cir_lines = [
        f"* Auto-extracted Rule-of-Thumb PDN AC Impedance Model: {rail_net} @ {target_ic_ref}",
        f"* Stackup: h={h_prepreg_mm:.4f}mm, Er={er_stack:.2f}, L'={l_per_mm_nh:.3f}nH/mm, L_via_top={l_via_top_nh:.3f}nH",
        "",
        "* 1A AC current injection at IC VDD pin -> |V(vdd_ic)| == |Z_PDN(f)| in Ohms",
        "I_EXC 0 vdd_ic AC 1",
        "",
        "* Upstream regulator / power plane feed impedance",
        f"R_SRC vdd_ic n_src {source_resistance_ohm:.4f}",
        f"L_SRC n_src 0 {source_inductance_nh:.3f}n",
        "",
        f"* Local power-GND plane cavity capacitance (~{area_mm2:.0f} mm^2)",
        f"C_PLANE vdd_ic 0 {c_plane_pf:.2f}p",
        "",
        "* Decoupling capacitors (ESL + via pair + placement-distance trace L + ESR + derated C)",
    ]

    for idx, c in enumerate(caps_info, start=1):
        n1 = f"n_c{idx}_a"
        n2 = f"n_c{idx}_b"
        cir_lines.append(
            f"* {c['ref']} ({c['value']}, {c['package']}, d={c['dist_to_ic_pin_mm']}mm -> L_tot={c['l_mount_total_nh']}nH, SRF={c['srf_mhz']}MHz)"
        )
        cir_lines.append(f"L_{c['ref']} vdd_ic {n1} {c['l_mount_total_nh']:.4f}n")
        cir_lines.append(f"R_{c['ref']} {n1} {n2} {c['esr_ohm']:.4f}")
        cir_lines.append(f"C_{c['ref']} {n2} 0 {c['c_eff_uf']:.6f}u")

    cir_lines.extend(
        [
            "",
            f".ac dec 80 {f_start_hz:.1f} {f_stop_hz:.1f}",
            ".end",
        ]
    )

    if out_cir is None:
        safe_rail = re.sub(r"[^A-Za-z0-9_]+", "_", rail_net).strip("_") or "rail"
        cir_path = get_author_scratch_dir("pdn_sim") / f"pdn_{target_ic_ref}_{safe_rail}.cir"
    else:
        cir_path = Path(out_cir).expanduser().resolve()
        cir_path.parent.mkdir(parents=True, exist_ok=True)
    cir_path.write_text("\n".join(cir_lines) + "\n", encoding="utf-8")

    # Optional headless QSPICE execution via existing qspice_mcp modules
    sim_result: dict[str, Any] = {"ran_qspice": False}
    warnings: list[str] = []
    for c in caps_info:
        if c["dist_to_ic_pin_mm"] > 6.0 and c["c_nom_uf"] <= 0.22:
            warnings.append(
                f"High-frequency bypass {c['ref']} ({c['value']}) is {c['dist_to_ic_pin_mm']} mm from "
                f"{target_ic_ref}.{c['target_ic_pin']} (L_mount={c['l_mount_total_nh']} nH); tighten placement radius."
            )

    if run_qspice:
        try:
            import numpy as np
            from tools.qspice_mcp.analysis import plot_waveforms
            from tools.qspice_mcp.qraw import load_qraw
            from tools.qspice_mcp.runner import find_qspice_exe, run_qspice_sim

            if find_qspice_exe():
                r_sim = run_qspice_sim(str(cir_path), timeout_s=30)
                if r_sim.get("ok") and r_sim.get("qraw_path"):
                    qdata = load_qraw(r_sim["qraw_path"])
                    freqs = np.real(qdata.data[qdata.x_name])
                    sig_name = qdata.resolve_signal("vdd_ic")
                    z_mag = np.abs(qdata.data[sig_name])
                    idx_max = int(np.argmax(z_mag))
                    max_z = float(z_mag[idx_max])
                    f_max = float(freqs[idx_max])
                    # Detect anti-resonance local maxima (> target * 0.5)
                    peaks: list[dict[str, Any]] = []
                    for k in range(2, len(z_mag) - 2):
                        if z_mag[k] > z_mag[k - 1] and z_mag[k] >= z_mag[k + 1] and z_mag[k] > target_impedance_ohm * 0.5:
                            peaks.append({"freq_mhz": round(float(freqs[k]) / 1e6, 3), "z_ohm": round(float(z_mag[k]), 4)})
                    peaks.sort(key=lambda pk: -pk["z_ohm"])

                    png_out = None
                    if plot_png is not None:
                        p_res = plot_waveforms(
                            r_sim["qraw_path"],
                            signals=[sig_name],
                            out_png=str(plot_png),
                            title=f"PDN Z(f): {rail_net} @ {target_ic_ref} (max {max_z:.3f} Ohm @ {f_max/1e6:.2f} MHz)",
                        )
                        png_out = p_res.get("png_path")

                    if max_z > target_impedance_ohm:
                        warnings.append(
                            f"Peak Z_PDN = {max_z:.3f} Ohm at {f_max/1e6:.2f} MHz exceeds target {target_impedance_ohm} Ohm."
                        )

                    sim_result = {
                        "ran_qspice": True,
                        "qraw_path": r_sim["qraw_path"],
                        "max_z_pdn_ohm": round(max_z, 4),
                        "max_z_freq_mhz": round(f_max / 1e6, 3),
                        "passes_target_z": max_z <= target_impedance_ohm,
                        "top_resonance_peaks": peaks[:5],
                        "plot_png": png_out,
                    }
                else:
                    sim_result = {"ran_qspice": False, "error": r_sim.get("error", "QSPICE run failed")}
            else:
                sim_result = {"ran_qspice": False, "note": "QSPICE64.exe not found; `.cir` testbench generated."}
        except Exception as exc:
            sim_result = {"ran_qspice": False, "error": str(exc)}

    return {
        "ok": True,
        "rail_net": rail_net,
        "target_ic": target_ic_ref,
        "target_impedance_ohm": target_impedance_ohm,
        "stackup_params": {
            "h_prepreg_mm": round(h_prepreg_mm, 4),
            "er": round(er_stack, 3),
            "l_per_mm_nh": round(l_per_mm_nh, 4),
            "l_via_top_nh": round(l_via_top_nh, 4),
            "l_via_bot_nh": round(l_via_bot_nh, 4),
            "c_plane_pf": round(c_plane_pf, 1),
        },
        "decoupling_cap_count": len(caps_info),
        "capacitors": caps_info,
        "cir_path": str(cir_path),
        "qspice": sim_result,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Stage 5: Headless FreeRouting Specctra DSN/SES Bridge
# ---------------------------------------------------------------------------
def find_freerouting_jar(explicit_path: str | None = None) -> str | None:
    if explicit_path is not None:
        p = Path(explicit_path)
        return str(p.resolve()) if p.is_file() else None
    env_jar = os.environ.get("FREEROUTING_JAR")
    if env_jar and Path(env_jar).is_file():
        return str(Path(env_jar).resolve())
    candidates = [
        Path.home() / "Documents" / "KiCad" / "10.0" / "3rdparty" / "plugins" / "app_freerouting_kicad-plugin" / "freerouting.jar",
        Path.home() / "Documents" / "KiCad" / "9.0" / "3rdparty" / "plugins" / "app_freerouting_kicad-plugin" / "freerouting.jar",
        Path("C:/Tools/freerouting/freerouting.jar"),
        Path("C:/Program Files/freerouting/freerouting.jar"),
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    # Also scan KiCad 3rdparty plugins for versioned freerouting-*.jar
    for kver in ("10.0", "9.0", "8.0"):
        pdir = Path.home() / "Documents" / "KiCad" / kver / "3rdparty" / "plugins"
        if pdir.is_dir():
            for hit in pdir.rglob("freerouting*.jar"):
                return str(hit)
    return None


def find_java_exe() -> str | None:
    """Locate the newest available `java.exe` (preferring highest Eclipse Adoptium JRE/JDK over older PATH shims)."""
    adoptium = Path("C:/Program Files/Eclipse Adoptium")
    if adoptium.is_dir():
        cands = sorted(adoptium.glob("*/bin/java.exe"), reverse=True)
        for c in cands:
            if c.is_file():
                return str(c)
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        jh = Path(java_home) / "bin" / ("java.exe" if os.name == "nt" else "java")
        if jh.is_file():
            return str(jh)
    return shutil.which("java")


def run_freerouting(
    pcb_path: str | Path,
    *,
    output_pcb: str | Path | None = None,
    dsn_path: str | Path | None = None,
    freerouting_jar: str | None = None,
    max_passes: int = 20,
    timeout_s: int = 300,
    fill_zones_after: bool = True,
    run_drc: bool = True,
) -> dict[str, Any]:
    """Export `.dsn` from `.kicad_pcb` (respecting locked Tier-1 tracks/vias), invoke FreeRouting
    headlessly if installed, import `.ses`, refill copper zones, and run `kicad-cli pcb drc`.
    """
    t0 = time.perf_counter()
    src = Path(pcb_path).expanduser().resolve()
    scratch = get_author_scratch_dir("freerouting")
    dsn = Path(dsn_path).expanduser().resolve() if dsn_path else (scratch / f"{src.stem}.dsn")
    ses = dsn.with_suffix(".ses")
    out_board = Path(output_pcb).expanduser().resolve() if output_pcb else (scratch / f"{src.stem}_routed.kicad_pcb")

    # 1. Export Specctra DSN via KiCad 10 pcbnew
    exp_res = apply_board_ops(src, {"export_dsn": str(dsn)}, output_pcb=out_board)
    if not dsn.is_file():
        return {"ok": False, "error": "KiCad pcbnew ExportSpecctraDSN did not produce a .dsn file.", "export_summary": exp_res}

    jar = find_freerouting_jar(freerouting_jar)
    java_exe = find_java_exe()
    cmd_hint = f'java -jar freerouting.jar -de "{dsn}" -do "{ses}" -mp {max_passes} --gui.enabled=false'

    if not jar or not java_exe:
        return {
            "ok": True,
            "routed": False,
            "dsn_path": str(dsn),
            "dsn_size_bytes": dsn.stat().st_size,
            "freerouting_jar_found": bool(jar),
            "java_found": bool(java_exe),
            "note": (
                "Specctra `.dsn` exported cleanly! Install FreeRouting (`FREEROUTING_JAR` env var or KiCad "
                "PCM plugin) to execute headless routing automatically."
            ),
            "command_hint": cmd_hint,
            "runtime_s": round(time.perf_counter() - t0, 3),
        }

    # 2. Execute FreeRouting CLI headlessly
    proc = subprocess.run(
        [java_exe, "-jar", jar, "-de", str(dsn), "-do", str(ses), "-mp", str(max_passes)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0 or not ses.is_file():
        return {
            "ok": False,
            "routed": False,
            "dsn_path": str(dsn),
            "returncode": proc.returncode,
            "stderr_tail": (proc.stderr or proc.stdout or "")[-800:],
            "runtime_s": round(time.perf_counter() - t0, 3),
        }

    # 3. Import .ses back into out_board + refill zones
    imp_res = apply_board_ops(
        out_board,
        {"import_ses": str(ses), "fill_zones_after_ses": fill_zones_after},
        output_pcb=out_board,
    )

    drc_summary = None
    if run_drc:
        from tools.kicad_pcb_mcp.cli_tools import run_drc_summary

        drc_summary = run_drc_summary(str(out_board))

    return {
        "ok": True,
        "routed": True,
        "dsn_path": str(dsn),
        "ses_path": str(ses),
        "output_pcb": imp_res["output_pcb"],
        "import_summary": imp_res["summary"],
        "drc": drc_summary.get("summary") if isinstance(drc_summary, dict) else None,
        "runtime_s": round(time.perf_counter() - t0, 3),
    }
