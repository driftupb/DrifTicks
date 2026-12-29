"""Fast offline unit & smoke tests for tools/kicad_sch_lib_mcp.

Verifies import-order independence, symbol/footprint/3D-link inspection, auto-inferred
`library_name` in vendor ZIP dry-run planning, netlist diffing, and lock-file-free
TEMP staging for `kicad-cli`.

Run from repo root:
    python -m tools.kicad_sch_lib_mcp.test_mcp
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

from tools.kicad_common.kicad_env import find_kicad_cli
from tools.kicad_sch_lib_mcp.server import (
    audit_land_pattern_spec,
    build_3d_validation_board,
    check_3d_links,
    clone_kicad_stock_part,
    diff_netlists,
    export_netlist_summary,
    inspect_footprint_pads,
    inspect_step_3d,
    inspect_symbol_pins,
    lint_symbol_library,
    mcp,
    plan_vendor_zip_import,
    plot_footprint_overlay,
    render_sch_page,
    repair_step_materials,
    run_erc_summary,
    search_footprints,
    search_symbols,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PROJ_SYM = REPO_ROOT / "hardware" / "libraries" / "kicad" / "DrifTicks.kicad_sym"
PROJ_PRETTY = REPO_ROOT / "hardware" / "libraries" / "kicad" / "DrifTicks.pretty"

_SYNTH_SYM_LIB = """(kicad_symbol_lib (version 20231120) (generator "test")
  (symbol "BASE_REG"
    (property "Reference" "U" (at 0 0 0) (effects (font (size 1.27 1.27))))
    (property "Value" "BASE_REG" (at 0 -2.54 0) (effects (font (size 1.27 1.27))))
    (property "Footprint" "TestLib:SOT-23-3" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))
    (symbol "BASE_REG_1_1"
      (pin power_in line (at -5.08 2.54 0) (length 2.54) (name "VIN") (number "1"))
      (pin power_in line (at 0 -5.08 90) (length 2.54) (name "GND") (number "2"))
      (pin power_out line (at 5.08 2.54 180) (length 2.54) (name "VOUT") (number "3"))
    )
  )
  (symbol "DERIVED_REG"
    (extends "BASE_REG")
    (property "Value" "DERIVED_REG" (at 0 -2.54 0) (effects (font (size 1.27 1.27))))
    (property "MPN" "REG33-TEST" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))
  )
)
"""

_SYNTH_MOD = """(footprint "SOT-23-3"
  (layer "F.Cu")
  (fp_line (start -1.5 -1.0) (end 1.5 1.0) (layer "F.Fab"))
  (fp_rect (start -2.0 -1.5) (end 2.0 1.5) (layer "F.CrtYd"))
  (pad "1" smd rect (at -0.95 1.1) (size 0.6 0.7) (layers "F.Cu" "F.Paste" "F.Mask"))
  (pad "2" smd rect (at 0.95 1.1) (size 0.6 0.7) (layers "F.Cu" "F.Paste" "F.Mask"))
  (pad "3" smd rect (at 0.0 -1.1) (size 0.6 0.7) (layers "F.Cu" "F.Paste" "F.Mask"))
  (model "${KIPRJMOD}/3dmodels/SOT23.step" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))
)
"""

_SYNTH_SCH = """(kicad_sch
  (version 20250114)
  (generator "eeschema")
  (generator_version "10.0")
  (uuid "11111111-2222-3333-4444-555555555555")
  (paper "A4")
  (lib_symbols)
  (text "Synthetic Schematic Fixture" (exclude_from_sim no) (at 50 50 0)
    (effects (font (size 2 2)))
    (uuid "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
  )
  (sheet_instances (path "/" (page "1")))
)
"""


def test_import_order_independence() -> None:
    """Verify every module imports cleanly in a fresh Python process regardless of import order."""
    modules = [
        "tools.kicad_sch_lib_mcp.sch_verify",
        "tools.kicad_sch_lib_mcp.lib_inspect",
        "tools.kicad_sch_lib_mcp.librarian_tools",
        "tools.kicad_sch_lib_mcp.zip_import",
        "tools.kicad_sch_lib_mcp.config",
        "tools.kicad_sch_lib_mcp.server",
        "tools.kicad.compact_sch",
        "tools.kicad.organize_kicad_libs",
    ]
    for mod in modules:
        proc = subprocess.run(
            [sys.executable, "-c", f"import {mod}"],
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, f"Fresh import failed for {mod}: {proc.stderr}"
    print(f"[PASS] Import-order independence verified across {len(modules)} modules")


def test_synthetic_library_zip_and_cli() -> None:
    assert mcp.name == "kicad_sch_lib"
    with tempfile.TemporaryDirectory(prefix="kicad_sch_lib_test_") as td:
        tmp = Path(td)
        # Create project-like directory layout
        sym_file = tmp / "MyBoard.kicad_sym"
        pretty_dir = tmp / "MyBoard.pretty"
        models_dir = tmp / "3dmodels"
        pretty_dir.mkdir()
        models_dir.mkdir()
        sym_file.write_text(_SYNTH_SYM_LIB, encoding="utf-8")
        (pretty_dir / "SOT-23-3.kicad_mod").write_text(_SYNTH_MOD, encoding="utf-8")
        (models_dir / "SOT23.step").write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")
        (tmp / "MyBoard.kicad_pro").write_text("{}", encoding="utf-8")

        # 1. search_symbols + inspect_symbol_pins (including `extends` inheritance)
        sr = search_symbols("DERIVED", lib_dir=str(tmp))
        assert sr["returned"] == 1 and sr["results"][0]["symbol_name"] == "DERIVED_REG"
        pins = inspect_symbol_pins(str(sym_file), "DERIVED_REG")
        assert pins["extends"] == ["BASE_REG"]
        assert pins["pin_count"] == 3
        assert pins["properties"]["MPN"] == "REG33-TEST"

        # 2. search_footprints + inspect_footprint_pads + check_3d_links
        fp_sr = search_footprints("SOT-23", lib_dir=str(pretty_dir))
        assert fp_sr["returned"] == 1
        fp_info = inspect_footprint_pads(str(pretty_dir / "SOT-23-3.kicad_mod"), kiprjmod_dir=str(tmp))
        assert fp_info["pad_count"] == 3
        assert fp_info["models"][0]["exists"] is True
        links = check_3d_links(str(pretty_dir), kiprjmod_dir=str(tmp))
        assert links["valid_count"] == 1 and links["broken_count"] == 0

        # 3. plan_vendor_zip_import: auto-infers library_name ("MyBoard", NOT hardcoded "DrifTicks")
        zip_path = tmp / "LIB_TESTIC.zip"
        with ZipFile(zip_path, "w") as zf:
            zf.writestr(
                "TESTIC/KiCad/TESTIC.kicad_sym",
                '(kicad_symbol_lib (version 20211014) (generator "test")'
                ' (symbol "TESTIC"'
                '  (property "Reference" "IC" (at 0 0 0) (effects (font (size 1.27 1.27))))'
                '  (property "Value" "TESTIC" (at 0 0 0) (effects (font (size 1.27 1.27))))'
                '  (property "Footprint" "TESTFP" (at 0 0 0) (effects (font (size 1.27 1.27))))'
                '  (property "Manufacturer_Part_Number" "TESTIC-1" (at 0 0 0) (effects (font (size 1.27 1.27))))'
                '  (pin passive line (at 0 0 0) (length 2.54) (name "P1") (number "1"))))',
            )
            zf.writestr(
                "TESTIC/KiCad/TESTFP.kicad_mod",
                '(footprint "TESTFP" (layer "F.Cu") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))',
            )
            zf.writestr("TESTIC/3D/TESTFP.step", b"ISO-10303-21;\n")

        plan = plan_vendor_zip_import(str(zip_path), str(tmp))
        assert plan["dry_run"] is True
        assert plan["library_name"] == "MyBoard", f"Expected inferred 'MyBoard', got {plan['library_name']!r}"
        assert plan["archives"][0]["symbols"][0]["footprint"] == "MyBoard:TESTFP"
        assert not (pretty_dir / "TESTFP.kicad_mod").exists(), "Dry-run must not write files!"

        # Fallback when target dir & ancestors have no .kicad_sym/.pretty/.kicad_pro -> generic "project"
        with tempfile.TemporaryDirectory(prefix="kicad_sch_lib_empty_") as empty_td:
            plan_empty = plan_vendor_zip_import(str(zip_path), empty_td)
            assert plan_empty["library_name"] == "project", f"Expected 'project', got {plan_empty['library_name']!r}"

        # 4. diff_netlists
        net_a = tmp / "a.net"
        net_b = tmp / "b.net"
        net_a.write_text(
            '(export (version "E") (components (comp (ref "R1") (value "10k") (footprint "R_0603"))) '
            '(nets (net (code "1") (name "N1") (node (ref "R1") (pin "1")))))',
            encoding="utf-8",
        )
        net_b.write_text(
            '(export (version "E") (components (comp (ref "R1") (value "4.7k") (footprint "R_0603"))) '
            '(nets (net (code "1") (name "N1") (node (ref "R1") (pin "1")))))',
            encoding="utf-8",
        )
        diff = diff_netlists(str(net_a), str(net_b))
        assert diff["zero_electrical_drift"] is True
        assert diff["property_change_count"] == 1

        # 5. Staged kicad-cli netlist, ERC, and PDF->PNG render (verify ZERO .lck files created in tmp!)
        sch_path = tmp / "MyBoard.kicad_sch"
        sch_path.write_text(_SYNTH_SCH, encoding="utf-8")
        if find_kicad_cli():
            net_sum = export_netlist_summary(str(sch_path))
            assert net_sum["schematic"] == str(sch_path.resolve())
            erc_sum = run_erc_summary(str(sch_path))
            assert erc_sum["errors"] == 0
            out_png = tmp / "sch_p1.png"
            ren = render_sch_page(str(sch_path), page=1, dpi=96, out_png=str(out_png))
            assert out_png.is_file() and ren["width_px"] > 100
            lcks = list(tmp.glob("*.lck"))
            assert not lcks, f"kicad-cli created lock files in source dir: {lcks}"
            print("[PASS] Synthetic lib/ZIP/diff + staged kicad-cli netlist/ERC/render (0 lock files)")
        else:
            print("[PASS] Synthetic lib/ZIP/diff checks (kicad-cli not installed; CLI tests skipped)")


def test_real_project_libraries_readonly() -> None:
    if PROJ_SYM.is_file():
        sr = search_symbols("STM32", lib_dir=str(PROJ_SYM))
        assert sr["returned"] >= 1
    if PROJ_PRETTY.is_dir():
        links = check_3d_links(str(PROJ_PRETTY))
        assert links["footprint_count"] > 0

        # Smoke-test audit_land_pattern_spec & plot_footprint_overlay on real DrifTicks footprints
        qfn_mod = PROJ_PRETTY / "QFN50P400X400X100-25N-D.kicad_mod"
        if qfn_mod.is_file():
            qfn_spec = {
                "pitch": 0.50,
                "pad_w": 0.30,
                "pad_h": 0.85,
                "span_x": 3.90,
                "span_y": 3.90,
                "ep_w": 2.60,
                "ep_h": 2.60,
            }
            audit_ok = audit_land_pattern_spec(str(qfn_mod), qfn_spec)
            assert audit_ok["counts"]["fail"] == 0, f"Unexpected QFN audit failure: {audit_ok}"
            assert audit_ok["measured"]["ep_paste_coverage_pct"] is not None

            # Deliberate spec mismatch must flag fail
            audit_bad = audit_land_pattern_spec(str(qfn_mod), {"pitch": 1.27})
            assert audit_bad["overall_status"] == "fail"

            with tempfile.TemporaryDirectory(prefix="fp_overlay_test_") as td:
                out_png = Path(td) / "qfn_overlay.png"
                ov = plot_footprint_overlay(str(qfn_mod), expected_spec=qfn_spec, out_png=str(out_png))
                assert out_png.is_file() and ov["width_px"] > 400 and ov["height_px"] > 400
                assert ov["audit"]["counts"]["fail"] == 0

    print("[PASS] Real project library read-only inspection + land-pattern spec audit & overlay plot")


def test_librarian_tools() -> None:
    """Test inspect_step_3d, repair_step_materials, lint_symbol_library, build_3d_validation_board, clone_kicad_stock_part."""
    with tempfile.TemporaryDirectory(prefix="kc_librarian_test_") as td:
        tmp = Path(td)
        # 1. Synthetic uncolored STEP -> inspect_step_3d warns, repair_step_materials injects AP214, re-inspect passes
        step_file = tmp / "part.step"
        step_file.write_text(
            "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
            "#1=CARTESIAN_POINT('',(-1.0,0.0,0.0));\n"
            "#2=CARTESIAN_POINT('',(1.0,2.5,1.2));\n"
            "#3=VERTEX_POINT('',#1);\n"
            "#4=VERTEX_POINT('',#2);\n"
            "#5=ADVANCED_FACE('',(#3,#4),#6,.T.);\n"
            "#10=GEOMETRIC_REPRESENTATION_CONTEXT(3);\n"
            "#11=MANIFOLD_SOLID_BREP('body',#12);\n"
            "#13=COLOUR_RGB('beige',0.89,0.89,0.81);\n"
            "ENDSEC;\nEND-ISO-10303-21;\n",
            encoding="latin1",
        )
        info0 = inspect_step_3d(str(step_file))
        assert info0["ok"] and info0["bbox_mm"]["x"] == [-1.0, 1.0, 2.0]
        assert any("uncolored_step" in w for w in info0["warnings"])

        rep = repair_step_materials(
            str(step_file),
            recolor_map={"0.89,0.89,0.81": [0.7, 0.1, 0.05]},
            inject_ap214_rules=[{"name": "body", "rgb": [0.15, 0.15, 0.15], "default": True}],
        )
        assert rep["ok"] and rep["changes"]["recolored_count"] == 1
        assert rep["changes"]["injected_faces"]["body"] == 1
        info1 = inspect_step_3d(str(step_file))
        assert info1["counts"]["styled_items"] == 1 and info1["counts"]["mdgpr"] == 1
        assert not any("uncolored_step" in w for w in info1["warnings"])

        # 2. lint_symbol_library on synthetic IC with UP/DOWN power + stacked GND + BOM CSV
        sym_lib = tmp / "proj.kicad_sym"
        pretty = tmp / "proj.pretty"
        pretty.mkdir()
        (pretty / "IC_4.kicad_mod").write_text(
            '(footprint "IC_4" (layer "F.Cu")\n'
            '  (pad "1" smd rect (at -1 0) (size 0.5 0.5) (layers "F.Cu"))\n'
            '  (pad "2" smd rect (at 1 0) (size 0.5 0.5) (layers "F.Cu"))\n'
            '  (pad "3" smd rect (at 1 1) (size 0.5 0.5) (layers "F.Cu"))\n'
            '  (pad "4" smd rect (at -1 1) (size 0.5 0.5) (layers "F.Cu"))\n'
            f'  (model "${{KIPRJMOD}}/part.step" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))\n'
            ')\n',
            encoding="utf-8",
        )
        sym_lib.write_text(
            '(kicad_symbol_lib (version 20251024) (generator "test")\n'
            '  (symbol "TEST_IC"\n'
            '    (property "Reference" "U" (at 0 0 0) (effects (font (size 1.27 1.27))))\n'
            '    (property "Value" "TEST_IC" (at 0 0 0) (effects (font (size 1.27 1.27))))\n'
            '    (property "Footprint" "proj:IC_4" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))\n'
            '    (property "Datasheet" "" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))\n'
            '    (property "Description" "test" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))\n'
            '    (property "ki_keywords" "ic" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))\n'
            '    (property "ki_fp_filters" "IC*" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))\n'
            '    (property "MPN" "TEST-IC-1" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))\n'
            '    (symbol "TEST_IC_1_1"\n'
            '      (pin power_in line (at 0 5.08 270) (length 2.54) (name "VCC") (number "1"))\n'
            '      (pin power_in line (at 0 -5.08 90) (length 2.54) (name "GND") (number "2"))\n'
            '      (pin passive line (at 0 -5.08 90) (length 2.54) (hide yes) (name "GND") (number "3"))\n'
            '      (pin output line (at 5.08 0 180) (length 2.54) (name "OUT") (number "4") (alternate "ALT_OUT" output line))\n'
            '    )\n'
            '  )\n'
            ')\n',
            encoding="utf-8",
        )
        bom = tmp / "bom.csv"
        bom.write_text("functional_block,mpn\nPower,TEST-IC-1\nTOTAL_FULL,ignored\n", encoding="utf-8")
        lint = lint_symbol_library(str(sym_lib), pretty_dir=str(pretty), bom_csv=str(bom), kiprjmod_dir=str(tmp), check_kicad_cli=False)
        assert lint["ok"], f"Unexpected lint errors: {lint}"
        assert lint["ic_audit"][0]["stacks"] == ["GND(2x)"]
        assert lint["ic_audit"][0]["pins_with_alternates"] == 1

        # 3. build_3d_validation_board
        out_pcb = tmp / "val" / "check.kicad_pcb"
        vb = build_3d_validation_board(str(pretty), str(out_pcb), kiprjmod_dir=str(tmp))
        assert vb["ok"] and out_pcb.is_file() and vb["footprint_count"] == 1 and not vb["unresolved_models"]

        # 4. clone_kicad_stock_part (dry-run + real clone of Device:R + Resistor_SMD:R_0603_1608Metric)
        cl = clone_kicad_stock_part(
            str(tmp / "cloned"),
            symbol_ref="Device:R",
            footprint_ref="Resistor_SMD:R_0603_1608Metric",
            new_symbol_name="R_TEST_0603",
            sym_lib_name="testlib",
        )
        assert cl["ok"] and Path(cl["cloned"]["footprint"]).is_file() and Path(cl["cloned"]["sym_lib_path"]).is_file()
        assert len(cl["cloned"]["steps"]) == 1 and Path(cl["cloned"]["steps"][0]).is_file()

        # Verify stock missing STEP warning on KiCad 10 SOT-723
        cl_723 = clone_kicad_stock_part(
            str(tmp / "cloned"),
            footprint_ref="Package_TO_SOT_SMD:SOT-723",
            sym_lib_name="testlib",
            dry_run=True,
        )
        assert cl_723["ok"] and any("stock_step_missing_on_disk" in w for w in cl_723["warnings"])

    print("[PASS] Librarian tools (inspect_step_3d, repair_step_materials, lint_symbol_library, build_3d_validation_board, clone_kicad_stock_part)")


def test_unit_offline() -> None:
    test_import_order_independence()
    test_synthetic_library_zip_and_cli()
    test_librarian_tools()
    test_real_project_libraries_readonly()


def main() -> None:
    test_unit_offline()
    print("\nALL KICAD_SCH_LIB_MCP CHECKS PASSED.")


if __name__ == "__main__":
    main()
