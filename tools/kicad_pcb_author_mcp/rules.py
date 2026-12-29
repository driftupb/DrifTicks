"""Stage 0: Board stackup presets (JLC3313/JLC7628/2L), DRC `.kicad_dru` rules,
IPC-2152 current-capacity calculations, and `.kicad_pro` netclass configuration.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from tools.kicad_common.sexp import dump, find_child, parse, quoted
from tools.kicad_pcb_mcp.impedance import calc_impedance_from_stackup

from .pcbnew_ops import check_no_kicad_lock

# ---------------------------------------------------------------------------
# Fab Stackup & Design Rule Presets
# ---------------------------------------------------------------------------
STACKUP_PRESETS: dict[str, dict[str, Any]] = {
    "JLCPCB_4L_JLC3313_1oz": {
        "description": "JLCPCB 4-layer controlled-impedance JLC3313 (1.6mm, 1oz outer / 0.5oz inner, 0.0994mm prepreg)",
        "board_thickness_mm": 1.6,
        "copper_finish": "ENIG",
        "layers": [
            {"name": "F.SilkS", "type": "Top Silk Screen"},
            {"name": "F.Paste", "type": "Top Solder Paste"},
            {"name": "F.Mask", "type": "Top Solder Mask", "color": "Green", "thickness_mm": 0.01, "epsilon_r": 3.8},
            {"name": "F.Cu", "type": "copper", "thickness_mm": 0.035},
            {"name": "dielectric 1", "type": "prepreg", "material": "FR4", "thickness_mm": 0.0994, "epsilon_r": 4.05, "loss_tangent": 0.02},
            {"name": "In1.Cu", "type": "copper", "thickness_mm": 0.0152},
            {"name": "dielectric 2", "type": "core", "material": "FR4", "thickness_mm": 1.265, "epsilon_r": 4.5, "loss_tangent": 0.02},
            {"name": "In2.Cu", "type": "copper", "thickness_mm": 0.0152},
            {"name": "dielectric 3", "type": "prepreg", "material": "FR4", "thickness_mm": 0.0994, "epsilon_r": 4.05, "loss_tangent": 0.02},
            {"name": "B.Cu", "type": "copper", "thickness_mm": 0.035},
            {"name": "B.Mask", "type": "Bottom Solder Mask", "color": "Green", "thickness_mm": 0.01, "epsilon_r": 3.8},
            {"name": "B.Paste", "type": "Bottom Solder Paste"},
            {"name": "B.SilkS", "type": "Bottom Silk Screen"},
        ],
        "drc": {
            "min_track_width_mm": 0.127,
            "fab_min_track_width_mm": 0.09,
            "min_clearance_mm": 0.127,
            "min_via_diameter_mm": 0.50,
            "min_via_drill_mm": 0.30,
            "min_via_annular_mm": 0.10,
            "copper_edge_clearance_mm": 0.30,
            "hole_clearance_mm": 0.25,
            "hole_to_hole_mm": 0.50,
            "silk_clearance_mm": 0.15,
            "min_silk_text_height_mm": 0.80,
            "min_silk_line_width_mm": 0.12,
        },
    },
    "JLCPCB_4L_JLC7628_1oz": {
        "description": "JLCPCB 4-layer standard JLC7628 (1.6mm, 1oz outer / 0.5oz inner, 0.2104mm prepreg)",
        "board_thickness_mm": 1.6,
        "copper_finish": "HASL with lead free",
        "layers": [
            {"name": "F.SilkS", "type": "Top Silk Screen"},
            {"name": "F.Paste", "type": "Top Solder Paste"},
            {"name": "F.Mask", "type": "Top Solder Mask", "color": "Green", "thickness_mm": 0.015, "epsilon_r": 3.8},
            {"name": "F.Cu", "type": "copper", "thickness_mm": 0.035},
            {"name": "dielectric 1", "type": "prepreg", "material": "FR4", "thickness_mm": 0.2104, "epsilon_r": 4.4, "loss_tangent": 0.02},
            {"name": "In1.Cu", "type": "copper", "thickness_mm": 0.0152},
            {"name": "dielectric 2", "type": "core", "material": "FR4", "thickness_mm": 1.065, "epsilon_r": 4.5, "loss_tangent": 0.02},
            {"name": "In2.Cu", "type": "copper", "thickness_mm": 0.0152},
            {"name": "dielectric 3", "type": "prepreg", "material": "FR4", "thickness_mm": 0.2104, "epsilon_r": 4.4, "loss_tangent": 0.02},
            {"name": "B.Cu", "type": "copper", "thickness_mm": 0.035},
            {"name": "B.Mask", "type": "Bottom Solder Mask", "color": "Green", "thickness_mm": 0.015, "epsilon_r": 3.8},
            {"name": "B.Paste", "type": "Bottom Solder Paste"},
            {"name": "B.SilkS", "type": "Bottom Silk Screen"},
        ],
        "drc": {
            "min_track_width_mm": 0.15,
            "fab_min_track_width_mm": 0.09,
            "min_clearance_mm": 0.15,
            "min_via_diameter_mm": 0.55,
            "min_via_drill_mm": 0.30,
            "min_via_annular_mm": 0.125,
            "copper_edge_clearance_mm": 0.30,
            "hole_clearance_mm": 0.25,
            "hole_to_hole_mm": 0.50,
            "silk_clearance_mm": 0.15,
            "min_silk_text_height_mm": 0.80,
            "min_silk_line_width_mm": 0.12,
        },
    },
    "JLCPCB_2L_1oz": {
        "description": "JLCPCB 2-layer standard FR4 (1.6mm, 1oz copper)",
        "board_thickness_mm": 1.6,
        "copper_finish": "HASL with lead free",
        "layers": [
            {"name": "F.SilkS", "type": "Top Silk Screen"},
            {"name": "F.Paste", "type": "Top Solder Paste"},
            {"name": "F.Mask", "type": "Top Solder Mask", "color": "Green", "thickness_mm": 0.015, "epsilon_r": 3.8},
            {"name": "F.Cu", "type": "copper", "thickness_mm": 0.035},
            {"name": "dielectric 1", "type": "core", "material": "FR4", "thickness_mm": 1.51, "epsilon_r": 4.5, "loss_tangent": 0.02},
            {"name": "B.Cu", "type": "copper", "thickness_mm": 0.035},
            {"name": "B.Mask", "type": "Bottom Solder Mask", "color": "Green", "thickness_mm": 0.015, "epsilon_r": 3.8},
            {"name": "B.Paste", "type": "Bottom Solder Paste"},
            {"name": "B.SilkS", "type": "Bottom Silk Screen"},
        ],
        "drc": {
            "min_track_width_mm": 0.15,
            "fab_min_track_width_mm": 0.127,
            "min_clearance_mm": 0.15,
            "min_via_diameter_mm": 0.60,
            "min_via_drill_mm": 0.30,
            "min_via_annular_mm": 0.15,
            "copper_edge_clearance_mm": 0.30,
            "hole_clearance_mm": 0.25,
            "hole_to_hole_mm": 0.50,
            "silk_clearance_mm": 0.15,
            "min_silk_text_height_mm": 0.80,
            "min_silk_line_width_mm": 0.15,
        },
    },
}


# ---------------------------------------------------------------------------
# IPC-2152 / IPC-2221 Trace & Via Current-Capacity Calculator
# ---------------------------------------------------------------------------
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
    """Compute required PCB trace width (IPC-2152 conservative fit) and parallel via count.

    Uses the IPC-2221 baseline area curve adjusted by IPC-2152 plane-cooling / thickness
    modifiers (conservative for 1.6mm FR4 4-layer boards), plus copper DC resistance &
    voltage drop at operating temperature `ambient_c + temp_rise_c`.
    """
    if current_a <= 0:
        raise ValueError("current_a must be positive.")
    if temp_rise_c <= 0:
        raise ValueError("temp_rise_c must be positive.")
    if copper_oz <= 0:
        raise ValueError("copper_oz must be positive.")

    # IPC-2221 baseline: I = k * (dT^0.44) * (A_mil2^0.725)
    # IPC-2152 shows internal layers in 4L boards with adjacent solid planes run cooler
    # than worst-case IPC-2221 (k_int=0.024), while external without plane is close to k_ext=0.048.
    if is_internal:
        k_val = 0.036 if has_adjacent_plane else 0.024
    else:
        k_val = 0.056 if has_adjacent_plane else 0.048

    area_mil2 = (current_a / (k_val * (temp_rise_c**0.44))) ** (1.0 / 0.725)
    thickness_mil = copper_oz * 1.378  # 1 oz = 35 um = 1.378 mil
    width_mil = area_mil2 / thickness_mil
    width_mm = width_mil * 0.0254

    # Practical rounded recommendation (snap up to nearest 0.05 mm, min 0.15 mm)
    recommended_mm = max(0.15, math.ceil(width_mm / 0.05) * 0.05)

    # Copper DC resistance & voltage drop at operating temperature
    t_cu_mm = copper_oz * 0.035
    rho_20 = 1.724e-5  # Ohm * mm
    t_op = ambient_c + temp_rise_c
    rho_op = rho_20 * (1.0 + 0.00393 * (t_op - 20.0))
    r_ohm_per_mm = rho_op / (recommended_mm * t_cu_mm)
    r_total_ohm = r_ohm_per_mm * trace_length_mm
    v_drop_mv = current_a * r_total_ohm * 1000.0
    p_diss_mw = (current_a**2) * r_total_ohm * 1000.0

    # Via current rating (cylindrical copper barrel cross-section using IPC-2221 internal k)
    plating_mm = via_plating_um * 1e-3
    via_area_mm2 = math.pi * (via_drill_mm + plating_mm) * plating_mm
    via_area_mil2 = via_area_mm2 / (0.0254**2)
    single_via_a = 0.036 * (temp_rise_c**0.44) * (via_area_mil2**0.725)
    # Apply 0.75 derating for thermal crowding + plating tolerance
    derated_via_a = single_via_a * 0.75
    recommended_vias = max(1, math.ceil(current_a / max(derated_via_a, 1e-6)))

    return {
        "inputs": {
            "current_a": current_a,
            "temp_rise_c": temp_rise_c,
            "copper_oz": copper_oz,
            "layer_type": "internal" if is_internal else "external",
            "has_adjacent_plane": has_adjacent_plane,
            "via_drill_mm": via_drill_mm,
            "via_plating_um": via_plating_um,
        },
        "min_width_mm": round(width_mm, 4),
        "min_width_mil": round(width_mil, 2),
        "recommended_width_mm": round(recommended_mm, 3),
        "trace_resistance_mohm": round(r_total_ohm * 1000.0, 2),
        "voltage_drop_mv": round(v_drop_mv, 2),
        "power_loss_mw": round(p_diss_mw, 2),
        "single_via_derated_a": round(derated_via_a, 2),
        "recommended_parallel_vias": recommended_vias,
    }


# ---------------------------------------------------------------------------
# Stackup S-Expression Builder & `.kicad_dru` Generator
# ---------------------------------------------------------------------------
def _build_stackup_sexp(preset: dict[str, Any]) -> list[Any]:
    node: list[Any] = ["stackup"]
    for lyr in preset["layers"]:
        ln: list[Any] = ["layer", quoted(lyr["name"]), ["type", quoted(lyr["type"])]]
        if "color" in lyr:
            ln.append(["color", quoted(lyr["color"])])
        if "thickness_mm" in lyr:
            ln.append(["thickness", str(lyr["thickness_mm"])])
        if "material" in lyr:
            ln.append(["material", quoted(lyr["material"])])
        if "epsilon_r" in lyr:
            ln.append(["epsilon_r", str(lyr["epsilon_r"])])
        if "loss_tangent" in lyr:
            ln.append(["loss_tangent", str(lyr["loss_tangent"])])
        node.append(ln)
    node.append(["copper_finish", quoted(preset.get("copper_finish", "ENIG"))])
    node.append(["dielectric_constraints", "yes"])
    return node


def _build_kicad_dru(
    preset_name: str,
    drc: dict[str, Any],
    hv_netclasses: list[dict[str, Any]] | None = None,
) -> str:
    # Global custom clearances override the larger of the two net-class
    # clearances. Use native board minima for fabrication limits instead.
    lines = [
        "(version 1)",
        f"# Auto-generated by kicad_pcb_author_mcp ({preset_name})",
        "# Global fabrication limits live in the matching .kicad_pro.",
    ]
    for hv in hv_netclasses or []:
        nc = hv["netclass"]
        clr = hv["clearance_mm"]
        lines.extend(
            [
                "",
                f'(rule "hv_clearance_{nc}"',
                f"  (condition \"A.NetClass == '{nc}'\")",
                f"  (constraint clearance (min {clr}mm))",
                ")",
            ]
        )
    return "\n".join(lines) + "\n"


def apply_stackup_and_drc_preset(
    pcb_path: str | Path,
    preset: str = "JLCPCB_4L_JLC3313_1oz",
    output_pcb: str | Path | None = None,
    hv_netclasses: list[dict[str, Any]] | None = None,
    write_dru: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Apply a verified fabrication stackup (e.g. JLC3313 4L) to `.kicad_pcb`, update `.kicad_pro`
    board design rules, and optionally generate a matching `.kicad_dru` custom DRC file.
    """
    if preset not in STACKUP_PRESETS:
        raise ValueError(f"Unknown preset '{preset}'. Available: {sorted(STACKUP_PRESETS.keys())}")
    p_def = STACKUP_PRESETS[preset]

    src = Path(pcb_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"PCB file not found: {src}")
    dst = Path(output_pcb).expanduser().resolve() if output_pcb else src
    check_no_kicad_lock(dst, force=force)

    tree = parse(src.read_text(encoding="utf-8"))
    # Update (general (thickness ...))
    gen = find_child(tree, "general")
    if gen is not None:
        th = find_child(gen, "thickness")
        if th is not None and len(th) >= 2:
            th[1] = str(p_def["board_thickness_mm"])
        else:
            gen.append(["thickness", str(p_def["board_thickness_mm"])])

    # Update or insert (setup (stackup ...))
    setup = find_child(tree, "setup")
    if setup is None:
        setup = ["setup"]
        tree.insert(4, setup)
    new_stackup = _build_stackup_sexp(p_def)
    replaced = False
    for idx, child in enumerate(setup):
        if isinstance(child, list) and child and child[0] == "stackup":
            setup[idx] = new_stackup
            replaced = True
            break
    if not replaced:
        setup.insert(1, new_stackup)

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(dump(tree) + "\n", encoding="utf-8")

    # Update .kicad_pro design_settings.rules if present
    pro_path = dst.with_suffix(".kicad_pro")
    pro_updated = False
    if write_dru or pro_path.is_file():
        pro_data = json.loads(pro_path.read_text(encoding="utf-8")) if pro_path.is_file() else {}
        board_sec = pro_data.setdefault("board", {})
        ds = board_sec.setdefault("design_settings", {})
        rules = ds.setdefault("rules", {})
        drc = p_def["drc"]
        for name, key in {
            "min_track_width": "min_track_width_mm",
            "min_clearance": "min_clearance_mm",
            "min_via_diameter": "min_via_diameter_mm",
            "min_via_annular_width": "min_via_annular_mm",
            "min_through_hole_diameter": "min_via_drill_mm",
            "min_copper_edge_clearance": "copper_edge_clearance_mm",
            "min_hole_clearance": "hole_clearance_mm",
            "min_hole_to_hole": "hole_to_hole_mm",
            "min_silk_clearance": "silk_clearance_mm",
        }.items():
            rules[name] = max(float(rules.get(name, 0)), drc[key])
        pro_path.write_text(json.dumps(pro_data, indent=2) + "\n", encoding="utf-8")
        pro_updated = True

    dru_path = dst.with_suffix(".kicad_dru")
    if write_dru:
        dru_path.write_text(
            _build_kicad_dru(preset, p_def["drc"], hv_netclasses=hv_netclasses),
            encoding="utf-8",
        )

    # Immediately compute 50R / 90R / 100R reference impedances from the written stackup
    impedances: dict[str, Any] = {}
    if len([l for l in p_def["layers"] if l["type"] == "copper"]) >= 4:
        imp_50_100 = calc_impedance_from_stackup(str(dst), target_z0=50.0, target_zdiff=100.0)
        imp_90 = calc_impedance_from_stackup(str(dst), target_z0=50.0, target_zdiff=90.0)
        impedances = {
            "se_50_ohm_mm": imp_50_100.get("single_ended_microstrip_coated", {}).get("width_mm"),
            "diff_100_ohm_options": imp_50_100.get("differential_microstrip_options", [])[:3],
            "diff_90_ohm_options": imp_90.get("differential_microstrip_options", [])[:3],
        }

    return {
        "ok": True,
        "preset": preset,
        "description": p_def["description"],
        "output_pcb": str(dst),
        "pro_updated": pro_updated,
        "dru_file": str(dru_path) if write_dru else None,
        "drc_rules": p_def["drc"],
        "reference_impedances": impedances,
    }


def setup_pcb_netclasses(
    pro_path: str | Path,
    pcb_path: str | Path | None = None,
    power_rails: list[dict[str, Any]] | None = None,
    controlled_impedances: list[dict[str, Any]] | None = None,
    default_class: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Compute and write `.kicad_pro` `net_settings` from electrical specs (rail currents,
    target single-ended/differential impedances, clearances, and wildcard patterns).

    Each item in `power_rails`:
        `{"name": "PWR_5V", "patterns": ["+5V", "VBUS*"], "current_a": 2.0, "temp_rise_c": 10, "clearance_mm": 0.25}`
    Each item in `controlled_impedances`:
        `{"name": "USB_90", "patterns": ["*USB_D*"], "target_zdiff": 90.0, "gap_mm": 0.15}` or
        `{"name": "RF_50", "patterns": ["*CLK*", "*SMA*"], "target_z0": 50.0}`
    """
    pro = Path(pro_path).expanduser().resolve()
    check_no_kicad_lock(pro, force=force)
    pcb = Path(pcb_path).expanduser().resolve() if pcb_path else pro.with_suffix(".kicad_pcb")

    pro_data = json.loads(pro.read_text(encoding="utf-8")) if pro.is_file() else {}
    ns = pro_data.setdefault("net_settings", {})

    base_def = {
        "name": "Default",
        "clearance": 0.15,
        "track_width": 0.20,
        "via_diameter": 0.55,
        "via_drill": 0.30,
        "microvia_diameter": 0.30,
        "microvia_drill": 0.15,
        "diff_pair_width": 0.20,
        "diff_pair_gap": 0.20,
        "diff_pair_via_gap": 0.25,
    }
    if default_class:
        base_def.update(default_class)

    classes: list[dict[str, Any]] = [base_def]
    patterns: list[dict[str, str]] = []
    computed_report: list[dict[str, Any]] = []

    for rail in power_rails or []:
        cap = calc_current_capacity(
            current_a=float(rail.get("current_a", 0.5)),
            temp_rise_c=float(rail.get("temp_rise_c", 10.0)),
            copper_oz=float(rail.get("copper_oz", 1.0)),
            is_internal=bool(rail.get("is_internal", False)),
        )
        width = max(float(rail.get("min_width_mm", 0.30)), cap["recommended_width_mm"])
        cls_entry = {
            "name": rail["name"],
            "clearance": float(rail.get("clearance_mm", 0.20)),
            "track_width": round(width, 3),
            "via_diameter": float(rail.get("via_diameter_mm", 0.60)),
            "via_drill": float(rail.get("via_drill_mm", 0.30)),
            "diff_pair_width": 0.20,
            "diff_pair_gap": 0.20,
        }
        classes.append(cls_entry)
        for pat in rail.get("patterns", []):
            patterns.append({"pattern": pat, "netclass": rail["name"]})
        computed_report.append(
            {
                "netclass": rail["name"],
                "kind": "power",
                "width_mm": cls_entry["track_width"],
                "clearance_mm": cls_entry["clearance"],
                "recommended_parallel_vias": cap["recommended_parallel_vias"],
                "voltage_drop_mv_per_20mm": cap["voltage_drop_mv"],
            }
        )

    for imp_spec in controlled_impedances or []:
        if not pcb.is_file():
            raise FileNotFoundError(f"Board `.kicad_pcb` required for stackup impedance lookup: {pcb}")
        layer = imp_spec.get("layer", "F.Cu")
        ref_layer = imp_spec.get("ref_layer", "In1.Cu")
        tz0 = float(imp_spec.get("target_z0", 50.0))
        tzdiff = float(imp_spec.get("target_zdiff", 100.0))
        res = calc_impedance_from_stackup(
            str(pcb), target_z0=tz0, target_zdiff=tzdiff, layer=layer, ref_layer=ref_layer
        )
        se_w = res.get("single_ended_microstrip_coated", {}).get("width_mm") or 0.20
        diff_opts = res.get("differential_microstrip_options", [])
        want_gap = float(imp_spec.get("gap_mm", 0.15))
        chosen_diff = (
            min(diff_opts, key=lambda o: abs(o["gap_mm"] - want_gap))
            if diff_opts
            else {"width_mm": 0.15, "gap_mm": want_gap, "zdiff_ohm": tzdiff}
        )
        is_diff = "target_zdiff" in imp_spec and "target_z0" not in imp_spec
        cls_entry = {
            "name": imp_spec["name"],
            "clearance": float(imp_spec.get("clearance_mm", max(0.15, chosen_diff["gap_mm"]))),
            "track_width": round(chosen_diff["width_mm"] if is_diff else se_w, 3),
            "via_diameter": float(imp_spec.get("via_diameter_mm", 0.50)),
            "via_drill": float(imp_spec.get("via_drill_mm", 0.25)),
            "diff_pair_width": round(chosen_diff["width_mm"], 3),
            "diff_pair_gap": round(chosen_diff["gap_mm"], 3),
            "diff_pair_via_gap": round(max(0.25, chosen_diff["gap_mm"] + 0.10), 3),
        }
        classes.append(cls_entry)
        for pat in imp_spec.get("patterns", []):
            patterns.append({"pattern": pat, "netclass": imp_spec["name"]})
        computed_report.append(
            {
                "netclass": imp_spec["name"],
                "kind": "diff_impedance" if is_diff else "se_impedance",
                "track_width_mm": cls_entry["track_width"],
                "diff_pair_width_mm": cls_entry["diff_pair_width"],
                "diff_pair_gap_mm": cls_entry["diff_pair_gap"],
                "achieved_zdiff_ohm": chosen_diff.get("zdiff_ohm"),
            }
        )

    ns["classes"] = classes
    ns["netclass_patterns"] = patterns
    pro.parent.mkdir(parents=True, exist_ok=True)
    pro.write_text(json.dumps(pro_data, indent=2) + "\n", encoding="utf-8")

    return {
        "ok": True,
        "pro_file": str(pro),
        "class_count": len(classes),
        "pattern_count": len(patterns),
        "computed": computed_report,
    }
