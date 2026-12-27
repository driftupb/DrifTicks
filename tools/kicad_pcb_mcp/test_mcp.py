"""Fast offline unit & smoke tests for tools/kicad_pcb_mcp.

Strictly read-only on repository hardware fixtures; verifies stackup parsing,
impedance calculations, netclass extraction, and lock-file-free TEMP staging for `kicad-cli`.

Run from repo root:
    python -m tools.kicad_pcb_mcp.test_mcp
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from tools.kicad import export_viewport_shots as _vp
from tools.kicad_pcb_mcp.kicad_env import find_kicad_cli, find_kicad_python
from tools.kicad_pcb_mcp.server import (
    calc_impedance_from_stackup,
    export_layer_png,
    list_groups,
    list_netclasses,
    mcp,
    render_group_boundaries_png,
    render_pcb_3d,
    render_viewport_shot,
    run_drc_summary,
    summarize_board,
)
from tools.kicad_pcb_mcp.sexp_parser import parse_pcb_header

REPO_ROOT = Path(__file__).resolve().parents[2]
REV1_PCB = REPO_ROOT / "hardware" / "DriftTicks-REV1" / "DrifTicks-REV1.kicad_pcb"
VP_PRESET_JSON = REPO_ROOT / "tools" / "kicad" / "presets" / "drifticks_rev1_viewport.json"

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
  (setup
    (stackup
      (layer "F.Mask" (type "Top Solder Mask") (color "Green") (thickness 0.015) (epsilon_r 3.8))
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "prepreg") (material "FR4")
        (addsublayer (thickness 0.1) (material "7628") (epsilon_r 4.4) (loss_tangent 0.02))
        (addsublayer (thickness 0.1104) (material "7628") (epsilon_r 4.4) (loss_tangent 0.02))
      )
      (layer "In1.Cu" (type "copper") (thickness 0.0152))
      (layer "dielectric 2" (type "core") (thickness 1.065) (material "FR4") (epsilon_r 4.5))
      (layer "In2.Cu" (type "copper") (thickness 0.0152))
      (layer "dielectric 3" (type "prepreg") (thickness 0.2104) (material "FR4") (epsilon_r 4.4))
      (layer "B.Cu" (type "copper") (thickness 0.035))
      (layer "B.Mask" (type "Bottom Solder Mask") (color "Green") (thickness 0.015) (epsilon_r 3.8))
      (copper_finish "ENIG")
    )
  )
  (net 0 "")
  (net 1 "GND")
  (net 2 "+3V3")
  (net 3 "USB_DP")
  (net 4 "USB_DM")
  (gr_rect (start 100 100) (end 140 130) (stroke (width 0.15) (type solid)) (layer "Edge.Cuts"))
)
"""

_SYNTH_PRO = {
    "net_settings": {
        "classes": [
            {
                "name": "Default",
                "clearance": 0.2,
                "track_width": 0.25,
                "via_diameter": 0.6,
                "via_drill": 0.3,
                "diff_pair_width": 0.2,
                "diff_pair_gap": 0.2,
            },
            {
                "name": "USB_90",
                "clearance": 0.15,
                "track_width": 0.2,
                "via_diameter": 0.5,
                "via_drill": 0.25,
                "diff_pair_width": 0.24,
                "diff_pair_gap": 0.18,
            },
        ],
        "netclass_patterns": [
            {"pattern": "USB_*", "netclass": "USB_90"},
        ],
    }
}


def test_synthetic_pcb_and_impedance() -> None:
    assert mcp.name == "kicad_pcb"
    with tempfile.TemporaryDirectory(prefix="kicad_pcb_test_") as td:
        tmp_dir = Path(td)
        pcb_path = tmp_dir / "synth.kicad_pcb"
        pro_path = tmp_dir / "synth.kicad_pro"
        pcb_path.write_text(_SYNTH_PCB, encoding="utf-8")
        pro_path.write_text(json.dumps(_SYNTH_PRO, indent=2), encoding="utf-8")

        # 1. Pure-Python header & stackup parse (using shared kicad_common.sexp)
        hdr = parse_pcb_header(pcb_path)
        assert hdr["copper_layers"] == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
        assert hdr["board_thickness_mm"] == 1.6
        assert hdr["stackup"]["copper_finish"] == "ENIG"
        d1 = next(l for l in hdr["stackup"]["layers"] if l["name"] == "dielectric 1")
        assert abs(d1["thickness_mm"] - 0.2104) < 1e-4
        assert "USB_DP" in hdr["nets"].values()

        # 2. Impedance solver on JLCPCB-like 4L stackup (h~0.21mm, Er=4.4 -> ~0.35-0.42mm for 50R)
        imp = calc_impedance_from_stackup(str(pcb_path), target_z0=50.0, target_zdiff=90.0)
        se_w = imp["single_ended_microstrip_coated"]["width_mm"]
        assert 0.20 <= se_w <= 0.60, f"Unexpected 50R trace width: {se_w}"
        diff_opts = imp["differential_microstrip_options"]
        assert diff_opts and all(0.08 <= opt["width_mm"] <= 0.60 for opt in diff_opts)

        # 3. Netclasses
        nc = list_netclasses(str(pro_path))
        names = {c["name"] for c in nc["netclasses"]}
        assert {"Default", "USB_90"}.issubset(names)

        # 4. Staged kicad-cli DRC & layer PNG render (verify ZERO .lck files created in tmp_dir!)
        if find_kicad_cli():
            drc = run_drc_summary(str(pcb_path))
            assert "summary" in drc and drc["file"] == str(pcb_path.resolve())
            assert not list(tmp_dir.glob("*.lck")), f"DRC left lock files in source dir: {list(tmp_dir.glob('*.lck'))}"

            out_png = tmp_dir / "render_out.png"
            png = export_layer_png(str(pcb_path), layers="F.Cu,Edge.Cuts", bbox=[98, 98, 142, 132], dpi=96, out_png=str(out_png))
            assert out_png.is_file() and png["width_px"] > 50 and png["height_px"] > 50
            assert not list(tmp_dir.glob("*.lck")), f"PDF export left lock files in source dir: {list(tmp_dir.glob('*.lck'))}"
            print("[PASS] Synthetic PCB header, impedance, netclasses, staged DRC & PNG render (0 lock files)")
        else:
            print("[PASS] Synthetic PCB header, impedance & netclasses (kicad-cli not installed; CLI tests skipped)")


def test_real_pcb_fixture() -> None:
    if VP_PRESET_JSON.is_file():
        preset_shots = _vp.load_preset_shots(VP_PRESET_JSON, "TestBoard", width_px=2048)
        assert len(preset_shots) >= 10
        assert any(s.bbox_mm is not None for s in preset_shots)

    if not REV1_PCB.is_file():
        print(f"[SKIP] Real PCB fixture not found: {REV1_PCB}")
        return

    hdr = parse_pcb_header(REV1_PCB)
    assert len(hdr["copper_layers"]) >= 4
    imp = calc_impedance_from_stackup(str(REV1_PCB))
    assert imp["single_ended_microstrip_coated"]["width_mm"] > 0

    with tempfile.TemporaryDirectory(prefix="kicad_pcb_visual_test_") as td:
        tmp = Path(td)
        if find_kicad_python():
            summary = summarize_board(str(REV1_PCB))
            assert summary["counts"]["footprints"] > 0
            groups = list_groups(str(REV1_PCB))
            assert "group_count" in groups

            # 1. render_group_boundaries_png on STM32 anchor U5
            bnd_png = tmp / "boundaries_u5.png"
            bnd_res = render_group_boundaries_png(str(REV1_PCB), anchor_ref="U5", out_png=str(bnd_png))
            assert bnd_png.is_file() and bnd_res["width_px"] > 200 and bnd_res["connected_group_count"] >= 1

        if find_kicad_cli() and find_kicad_python():
            # 2. render_viewport_shot (zoomed STM32 crop)
            vp_png = tmp / "vp_crop.png"
            vp_res = render_viewport_shot(
                str(REV1_PCB),
                layers="F.Cu,B.Cu,F.SilkS,Edge.Cuts",
                bbox=[127.0, 67.0, 174.0, 105.0],
                width_px=800,
                annotate_nets=True,
                show_vias=True,
                out_png=str(vp_png),
            )
            assert vp_png.is_file() and vp_res["width_px"] == 800 and vp_res["height_px"] > 300

        if find_kicad_cli():
            # 3. render_pcb_3d (fast ortho smoke check)
            r3d_png = tmp / "render_3d.png"
            r3d_res = render_pcb_3d(
                str(REV1_PCB),
                preset="ortho",
                side="top",
                zoom=0.8,
                width=640,
                height=360,
                out_png=str(r3d_png),
            )
            assert (
                r3d_png.is_file()
                and r3d_res["width_px"] > 400
                and r3d_res["height_px"] > 200
                and r3d_res["size_bytes"] > 5000
            )

    assert not list(REV1_PCB.parent.glob("*.lck")), "Lock files found in live hardware/ dir!"
    print(
        f"[PASS] Real DrifTicks-REV1 PCB read-only checks + viewport/3D/boundaries renders "
        f"({len(hdr['copper_layers'])} copper layers, 0 lock files)"
    )


def test_unit_offline() -> None:
    test_synthetic_pcb_and_impedance()
    test_real_pcb_fixture()


def main() -> None:
    test_unit_offline()
    print("\nALL KICAD_PCB_MCP CHECKS PASSED.")


if __name__ == "__main__":
    main()
