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
    check_3d_links,
    diff_netlists,
    export_netlist_summary,
    inspect_footprint_pads,
    inspect_symbol_pins,
    mcp,
    plan_vendor_zip_import,
    plot_footprint_overlay,
    render_sch_page,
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


def test_unit_offline() -> None:
    test_import_order_independence()
    test_synthetic_library_zip_and_cli()
    test_real_project_libraries_readonly()


def main() -> None:
    test_unit_offline()
    print("\nALL KICAD_SCH_LIB_MCP CHECKS PASSED.")


if __name__ == "__main__":
    main()
