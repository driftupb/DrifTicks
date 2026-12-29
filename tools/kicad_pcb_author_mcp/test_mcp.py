"""Fast offline unit & real-board benchmark tests for tools/kicad_pcb_author_mcp.

Strictly read-only on repository hardware fixtures (all writes go to isolated `%TEMP%`
directories, with post-run zero-`.lck` verification).

Run from repo root:
    python -m tools.kicad_pcb_author_mcp.test_mcp
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from tools.kicad_common.kicad_env import find_kicad_python
from tools.kicad_pcb_author_mcp.cluster_solver import replicate_cluster_layout, solve_local_cluster
from tools.kicad_pcb_author_mcp.clustering import extract_clusters_and_blocks
from tools.kicad_pcb_author_mcp.floorplan_solver import solve_floorplan
from tools.kicad_pcb_author_mcp.pcbnew_ops import rotate_local_bbox, rotate_local_xy
from tools.kicad_pcb_author_mcp.routing_and_pdn import (
    add_decoupling_fanout_and_planes,
    run_freerouting,
    sim_pdn_from_placement,
)
from tools.kicad_pcb_author_mcp.rules import (
    apply_stackup_and_drc_preset,
    calc_current_capacity,
    setup_pcb_netclasses,
)
from tools.kicad_pcb_author_mcp.server import list_stackup_presets, mcp
from tools.kicad_pcb_author_mcp.silkscreen import place_refdes_and_arrows
from tools.kicad_pcb_mcp.sexp_parser import parse_pcb_header

REPO_ROOT = Path(__file__).resolve().parents[2]
REV11_PCB = REPO_ROOT / "hardware" / "DrifTicks-REV1.1" / "DrifTicks-REV1.1.kicad_pcb"

_SYNTH_PCB = """(kicad_pcb
  (version 20241229)
  (generator "pcbnew")
  (generator_version "10.0")
  (general (thickness 1.6))
  (paper "A4")
  (layers
    (0 "F.Cu" signal)
    (1 "In1.Cu" power)
    (2 "In2.Cu" power)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup (pad_to_mask_clearance 0))
  (net 0 "")
  (net 1 "GND")
  (net 2 "+3V3")
  (net 3 "USB_DP")
  (net 4 "USB_DM")
  (gr_rect (start 100 100) (end 140 130) (stroke (width 0.15) (type solid)) (layer "Edge.Cuts"))
)
"""


def test_rotation_math_and_rules_offline() -> None:
    assert mcp.name == "kicad_pcb_author"
    presets = list_stackup_presets()
    assert "JLCPCB_4L_JLC3313_1oz" in presets

    # Verify KiCad 10 rotation sign convention (pad at (-1.475, 0) -> 90° gives (0, +1.475))
    rx, ry = rotate_local_xy(-1.475, 0.0, 90.0)
    assert abs(rx) < 1e-6 and abs(ry - 1.475) < 1e-6
    rx2, ry2 = rotate_local_xy(-1.475, 0.0, 270.0)
    assert abs(rx2) < 1e-6 and abs(ry2 + 1.475) < 1e-6
    bb = rotate_local_bbox([-2.0, -1.0, 2.0, 1.0], 90.0)
    assert [round(v, 3) for v in bb] == [-1.0, -2.0, 1.0, 2.0]

    # IPC-2152 current capacity sanity
    cap_2a = calc_current_capacity(2.0, temp_rise_c=10.0, copper_oz=1.0, is_internal=False)
    assert 0.40 <= cap_2a["recommended_width_mm"] <= 1.20
    assert cap_2a["recommended_parallel_vias"] >= 2

    # Stackup preset + DRC + netclasses on synthetic PCB in %TEMP%
    with tempfile.TemporaryDirectory(prefix="pcb_author_rules_") as td:
        tmp = Path(td)
        pcb = tmp / "board.kicad_pcb"
        pro = tmp / "board.kicad_pro"
        pcb.write_text(_SYNTH_PCB, encoding="utf-8")
        pro.write_text(json.dumps({"board": {}, "net_settings": {}}, indent=2), encoding="utf-8")

        res_st = apply_stackup_and_drc_preset(
            pcb,
            preset="JLCPCB_4L_JLC3313_1oz",
            hv_netclasses=[{"netclass": "IEPE_24V", "clearance_mm": 0.40}],
        )
        assert res_st["ok"] and res_st["pro_updated"]
        assert Path(res_st["dru_file"]).is_file()
        custom = Path(res_st["dru_file"]).read_text(encoding="utf-8")
        assert "hv_clearance_IEPE_24V" in custom
        assert "fab_min_clearance" not in custom and "fab_silk_clearance" not in custom
        native = json.loads(pro.read_text(encoding="utf-8"))["board"]["design_settings"]["rules"]
        assert native["min_clearance"] == 0.127 and native["min_hole_clearance"] == 0.25
        se50 = res_st["reference_impedances"]["se_50_ohm_mm"]
        assert se50 is not None and 0.14 <= se50 <= 0.28, f"Unexpected JLC3313 50R width: {se50}"

        hdr = parse_pcb_header(pcb)
        assert len(hdr["stackup"]["layers"]) >= 9

        res_nc = setup_pcb_netclasses(
            pro,
            pcb_path=pcb,
            power_rails=[{"name": "PWR_5V", "patterns": ["+5V"], "current_a": 2.0, "clearance_mm": 0.25}],
            controlled_impedances=[
                {"name": "USB_90", "patterns": ["USB_*"], "target_zdiff": 90.0, "gap_mm": 0.15},
                {"name": "RF_50", "patterns": ["CLK_*"], "target_z0": 50.0},
            ],
        )
        assert res_nc["ok"] and res_nc["class_count"] == 4
        pro_json = json.loads(pro.read_text(encoding="utf-8"))
        nc_names = {c["name"] for c in pro_json["net_settings"]["classes"]}
        assert {"Default", "PWR_5V", "USB_90", "RF_50"}.issubset(nc_names)

    print("[PASS] Rotation math, JLC3313 stackup/DRC preset, IPC-2152 & netclass setup")


def test_real_drifticks_pipeline() -> None:
    if not REV11_PCB.is_file() or not find_kicad_python():
        print(f"[SKIP] Real fixture or KiCad python unavailable: {REV11_PCB}")
        return

    before_locks = {p.name for p in REV11_PCB.parent.glob("*.lck")}
    cl = extract_clusters_and_blocks(REV11_PCB)
    assert cl["total_components"] >= 200
    assert cl["cluster_count"] >= 10
    cl_by_anc = {c["anchor_ref"]: c for c in cl["clusters"]}
    assert "U19" in cl_by_anc and len(cl_by_anc["U19"]["passives"]) >= 5

    with tempfile.TemporaryDirectory(prefix="pcb_author_real_") as td:
        tmp = Path(td)

        # 1. Local CP-SAT cluster placement on Ethernet PHY U19
        u19_out = tmp / "u19_solved.kicad_pcb"
        res_u19 = solve_local_cluster(
            REV11_PCB,
            anchor_ref="U19",
            passive_refs=cl_by_anc["U19"]["passives"],
            grid_mm=0.1,
            time_limit_s=5.0,
            output_pcb=u19_out,
        )
        assert res_u19["ok"], f"U19 CP-SAT solve failed: {res_u19}"
        assert res_u19["solved_metrics"]["courtyard_overlaps"] == 0
        assert res_u19["solved_metrics"]["external_board_overlaps"] == 0
        assert u19_out.is_file()

        # 2. Isomorphic replication test (if isomorphic clusters detected, replicate first pair)
        if cl["isomorphic_clusters"]:
            fam = cl["isomorphic_clusters"][0]
            rep0 = fam["replicates"][0]
            rep_res = replicate_cluster_layout(
                u19_out,
                source_anchor=fam["canonical_anchor"],
                target_anchor=rep0["target_anchor"],
                ref_map=rep0["ref_map"],
                output_pcb=tmp / "replicated.kicad_pcb",
            )
            assert rep_res["ok"] and rep_res["replicated_count"] >= 3

        # 3. Macro SA floorplanner smoke test on subset of clusters
        # Functional ownership is not a rigid transform. A connector may own
        # resistors at the opposite end of the board. Lock just its metalwork.
        # Exercise the legalizer with the actual USB pair, not a 45 mm-wide
        # rigid macro enclosing D3 and both MCU-side resistors.
        fp_clusters = [{"cluster_id": "CL_"+ref, "members":[ref]}
                       for ref in sorted(cl_by_anc) if ref.startswith("J") and ref[1:].isdigit()]
        locked = [c["cluster_id"] for c in fp_clusters]
        fp_clusters += [{"cluster_id":"ESD", "members":["D3"]},
                        {"cluster_id":"SERIES", "members":["R74","R75"]}]
        res_fp = solve_floorplan(
            u19_out,
            fp_clusters,
            locked_clusters=locked,
            iterations=250,
            restarts=1,
            corridor_mm=0.2,
            output_pcb=tmp / "floorplan.kicad_pcb",
        )
        assert res_fp["ok"] and (tmp / "floorplan.kicad_pcb").is_file(), res_fp
        assert res_fp["solved_metrics"]["overlap_pairs"] == 0
        assert res_fp["solved_metrics"]["out_of_bounds_score"] == 0

        # 4. Tier-1 decoupling fanout
        u19_caps = [r for r in cl_by_anc["U19"]["passives"] if r.startswith("C")]
        res_fan = add_decoupling_fanout_and_planes(
            u19_out,
            cap_refs=u19_caps,
            add_gnd_plane_layer=None,
            output_pcb=tmp / "u19_fanout.kicad_pcb",
        )
        assert res_fan["ok"] and res_fan["added_vias"] >= 1

        # 5. PDN rule-of-thumb extraction (and optional QSPICE sweep)
        res_pdn = sim_pdn_from_placement(
            u19_out,
            rail_net="+3V3",
            target_ic_ref="U19",
            out_cir=tmp / "u19_pdn.cir",
            run_qspice=False,
        )
        assert res_pdn["ok"] and Path(res_pdn["cir_path"]).is_file()
        assert res_pdn["decoupling_cap_count"] >= 1

        # 6. Specctra DSN export smoke check
        res_dsn = run_freerouting(
            tmp / "u19_fanout.kicad_pcb",
            dsn_path=tmp / "u19.dsn",
            output_pcb=tmp / "u19_routed.kicad_pcb",
            freerouting_jar="__skip_missing__",
            run_drc=False,
        )
        assert res_dsn["ok"] and Path(res_dsn["dsn_path"]).is_file()

        # 7. RefDes PFLP + callout arrows on U19 cluster
        res_rf = place_refdes_and_arrows(
            tmp / "u19_fanout.kicad_pcb",
            refs=cl_by_anc["U19"]["members"],
            output_pcb=tmp / "u19_refdes.kicad_pcb",
        )
        assert res_rf["ok"] and (res_rf["adjacent_placed_count"] + res_rf["callout_arrow_count"]) >= 1

    # Verify ZERO NEW lock files left in live hardware directory (tolerates user's open KiCad GUI)
    after_locks = {p.name for p in REV11_PCB.parent.glob("*.lck")}
    new_locks = after_locks - before_locks
    assert not new_locks, f"New lock files leaked into live hardware dir: {new_locks}"
    print(
        f"[PASS] Real DrifTicks-REV1.1 full 7-stage pipeline "
        f"(U19 CP-SAT {res_u19['status']} in {res_u19['runtime_s']}s, "
        f"L1={res_u19['solved_metrics']['local_wirelength_l1_mm']}mm, 0 overlaps, 0 lock files)"
    )


def test_unit_offline() -> None:
    test_rotation_math_and_rules_offline()
    test_real_drifticks_pipeline()


def main() -> None:
    test_unit_offline()
    print("\nALL KICAD_PCB_AUTHOR_MCP CHECKS PASSED.")


if __name__ == "__main__":
    main()
