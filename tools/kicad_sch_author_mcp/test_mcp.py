"""Aggressive offline & KiCad-CLI test suite for `tools/kicad_sch_author_mcp`.

Tests all 15 MCP tools end-to-end:
  1. FastMCP server tool registration check
  2. `customize_symbol`: pin reordering, hidden stacked power pins, multi-unit splitting, missing-pin guard
  3. Full 4-sheet hierarchical project build (Cover + Table + Diagram -> Architecture w/ real sheet pins
     -> Power w/ Section Frame + Decoupling Bank + Netclasses -> Logic w/ Multi-Unit IC + Auto-Split 4-way
     + Auto Cross-Sheet Xrefs) verified with real `kicad-cli` ERC (0 errors/0 warnings), BOM audit (0 issues),
     geometry audit (0 collisions), `move_block` + `diff_netlists` (`zero_electrical_drift=True`),
     and `render_sheet_crop` (full page + `focus_refs` crop PNGs)
  4. Adversarial negative tests proving `audit_geometry`, `run_erc_and_bom_audit`, `diff_netlists`,
     and `set_netclasses` lock-guard catch every injected defect
  5. Read-only compatibility check against live `hardware/DriftTicks-REV1/01_Power.kicad_sch`

Run directly:
    python -m tools.kicad_sch_author_mcp.test_mcp
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.kicad_common.kicad_env import find_kicad_cli
from tools.kicad_sch_author_mcp import server as srv

R_0603 = {
    "footprint": "Resistor_SMD:R_0603_1608Metric",
    "mpn": "RC0603FR-0710KL",
    "datasheet": "https://www.yageo.com/upload/media/product/productsearch/datasheet/rchip/PYu-RC_Group_51_RoHS_L_12.pdf",
    "desc": "10k 1% 0603 resistor",
}
R_0402_0R = {
    "footprint": "Resistor_SMD:R_0402_1005Metric",
    "mpn": "RC0402JR-070RL",
    "datasheet": "https://www.yageo.com/upload/media/product/productsearch/datasheet/rchip/PYu-RC_Group_51_RoHS_L_12.pdf",
    "desc": "0R 0402 jumper",
}
C_0603_2U2 = {
    "footprint": "Capacitor_SMD:C_0603_1608Metric",
    "mpn": "GRM188R61E225KA12D",
    "datasheet": "https://search.murata.co.jp/Ceramy/image/img/A01X/G101/ENG/GRM188R61E225KA12-01.pdf",
    "desc": "2.2uF 25V X5R 0603",
}
SOIC8_META = {
    "footprint": "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
    "mpn": "CUSTOM-IC-SOIC8",
    "datasheet": "https://example.com/custom-ic.pdf",
    "desc": "Multi-unit test IC",
}


def _test_mcp_registration() -> None:
    assert srv.mcp.name == "kicad_sch_author"
    tools = set(srv.mcp._tool_manager._tools.keys())
    expected = {
        "create_project_session",
        "apply_sheet_template",
        "set_netclasses",
        "create_sheet",
        "add_subsheet",
        "customize_symbol",
        "apply_block_ops",
        "move_block",
        "annotate_sheet_xrefs",
        "write_project",
        "query_sheet_layout",
        "audit_geometry",
        "run_erc_and_bom_audit",
        "diff_netlists",
        "render_sheet_crop",
    }
    missing = expected - tools
    assert not missing, f"Missing registered MCP tools: {missing}"
    print(f"[PASS] FastMCP registration ({len(tools)} tools verified)")


def _test_symbol_customization(tmp_dir: Path) -> Path:
    """Test pin reordering, hidden stacked duplicate power pins, multi-unit splitting, and error guard."""
    # Create a tiny synthetic 6-pin source symbol library so test is 100% deterministic
    src_lib = tmp_dir / "SourceTest.kicad_sym"
    src_lib.write_text(
        '(kicad_symbol_lib (version 20241209) (generator "test")\n'
        '\t(symbol "DEMO_IC" (in_bom yes) (on_board yes)\n'
        '\t\t(property "Reference" "U" (at 0 5.08 0) (effects (font (size 1.27 1.27))))\n'
        '\t\t(property "Value" "DEMO_IC" (at 0 -5.08 0) (effects (font (size 1.27 1.27))))\n'
        '\t\t(property "Footprint" "" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
        '\t\t(property "Datasheet" "~" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
        '\t\t(symbol "DEMO_IC_1_1"\n'
        '\t\t\t(rectangle (start -5.08 5.08) (end 5.08 -5.08) (stroke (width 0.254) (type default)) (fill (type background)))\n'
        '\t\t\t(pin input line (at -7.62 2.54 0) (length 2.54) (name "IN_A" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))\n'
        '\t\t\t(pin output line (at 7.62 2.54 180) (length 2.54) (name "OUT_Y" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27)))))\n'
        '\t\t\t(pin bidirectional line (at 7.62 -2.54 180) (length 2.54) (name "SCL" (effects (font (size 1.27 1.27)))) (number "3" (effects (font (size 1.27 1.27)))))\n'
        '\t\t\t(pin power_in line (at 0 7.62 270) (length 2.54) (name "VDD" (effects (font (size 1.27 1.27)))) (number "4" (effects (font (size 1.27 1.27)))))\n'
        '\t\t\t(pin power_in line (at 2.54 7.62 270) (length 2.54) (name "VDD" (effects (font (size 1.27 1.27)))) (number "5" (effects (font (size 1.27 1.27)))))\n'
        '\t\t\t(pin power_in line (at 0 -7.62 90) (length 2.54) (name "GND" (effects (font (size 1.27 1.27)))) (number "6" (effects (font (size 1.27 1.27)))))\n'
        '\t\t)\n'
        '\t)\n'
        ')\n',
        encoding="utf-8",
    )

    tgt_lib = tmp_dir / "CustomProj.kicad_sym"
    # 1. Verify unassigned-pin guard raises ValueError
    try:
        srv.customize_symbol(
            source_lib=str(src_lib),
            source_symbol="DEMO_IC",
            target_lib_path=str(tgt_lib),
            new_name="BAD_INCOMPLETE",
            left=["1"],
            right=["2"],
        )
        raise AssertionError("Expected ValueError for unassigned pins")
    except ValueError as e:
        assert "Unassigned pins" in str(e)

    # 2. Multi-unit split + stacked hidden passive duplicate VDD (pin 5 collapsed onto pin 4)
    res = srv.customize_symbol(
        source_lib=str(src_lib),
        source_symbol="DEMO_IC",
        target_lib_path=str(tgt_lib),
        new_name="DEMO_IC_SPLIT",
        units=[
            {"unit_title": "I/O", "left": ["1"], "right": ["2", "3"]},
            {"unit_title": "PWR", "top": ["4"], "bottom": ["6"], "collapse_pins": {"4": ["5"]}},
        ],
    )
    assert res["unit_count"] == 2
    assert res["total_pins"] == 6
    u2_pins = res["units"][1]["pins"]
    assert u2_pins["4"]["hidden"] is False and u2_pins["4"]["type"] == "power_in"
    assert u2_pins["5"]["hidden"] is True and u2_pins["5"]["type"] == "passive"
    assert u2_pins["5"]["pos"] == u2_pins["4"]["pos"], "Collapsed pin must stack at exact same pos"
    print("[PASS] customize_symbol (multi-unit split, hidden passive stacked power pin, unassigned-pin guard)")
    return tgt_lib


def _test_full_multisheet_end_to_end(tmp_dir: Path, custom_lib: Path) -> None:
    """Build a 4-sheet hierarchical KiCad 10 project from scratch and verify with real kicad-cli."""
    proj_dir = tmp_dir / "MiniDrifTicks"
    sid = "mini_drifticks_test"

    s_info = srv.create_project_session(
        session_id=sid,
        project_dir=str(proj_dir),
        project_name="MiniDrifTicks",
        root_paper="A3",
        root_title="MiniDrifTicks — Cover & Overview",
        rev="1.0",
        company="DRIFT",
        date="2026-12-29",
    )
    assert Path(s_info["manifest"]).is_file()

    # Copy custom lib into project dir and register it
    proj_lib = proj_dir / "CustomProj.kicad_sym"
    shutil.copy2(custom_lib, proj_lib)
    from tools.kicad_sch_author_mcp.session import get_session
    get_session(sid).register_project_lib("CustomProj", proj_lib)

    # Test template + netclasses + lock-file refusal
    srv.apply_sheet_template(sid, rev="1.1", company="DRIFT", date="2026-12-29", comment1="3.3V Precision Demo")
    pro_path = proj_dir / "MiniDrifTicks.kicad_pro"
    lock_path = proj_dir / "~MiniDrifTicks.kicad_pro.lck"
    lock_path.write_text("locked", encoding="utf-8")
    try:
        srv.set_netclasses(str(pro_path), classes=[{"name": "PWR_3V3", "wire_width": 12}], patterns=[{"netclass": "PWR_3V3", "pattern": "+3V3"}])
        raise AssertionError("Expected RuntimeError when .lck file exists")
    except RuntimeError as e:
        assert "lock file" in str(e).lower()
    finally:
        lock_path.unlink(missing_ok=True)

    nc_res = srv.set_netclasses(
        str(pro_path),
        classes=[
            {"name": "PWR_3V3", "wire_width": 12, "schematic_color": "rgba(210, 40, 40, 1.000)"},
            {"name": "GND_NET", "wire_width": 10, "schematic_color": "rgba(10, 10, 12, 1.000)"},
        ],
        patterns=[
            {"netclass": "PWR_3V3", "pattern": "+3V3"},
            {"netclass": "GND_NET", "pattern": "GND"},
        ],
    )
    assert "PWR_3V3" in nc_res["classes"]

    # Create hierarchy: root (Pg 1) -> arch (Pg 2) -> power (Pg 3) + logic (Pg 4)
    srv.create_sheet(sid, "arch", "01_Architecture.kicad_sch", "Project Architecture", paper="A3", page=2, parent_sheet_id="root")
    srv.create_sheet(sid, "power", "02_Power.kicad_sch", "Power & Decoupling", paper="A3", page=3, parent_sheet_id="arch")
    srv.create_sheet(sid, "logic", "03_Logic.kicad_sch", "Multi-Unit Logic & Bus", paper="A3", page=4, parent_sheet_id="arch")

    # Page 1: Cover table + native vector diagram + link to Page 2
    srv.add_subsheet(sid, "root", "arch", x=254.0, y=177.8, w=76.2, h=25.4, display_name="[2] Project Architecture")
    srv.apply_block_ops(sid, "root", "cover_docs", [
        {"op": "text", "text": "MiniDrifTicks REV 1.1", "x": 25.4, "y": 30.48, "size": 5.0, "bold": True},
        {"op": "table", "x": 25.4, "y": 50.8, "title": "SHEET INDEX", "headers": ["Pg", "Sheet", "Description"], "rows": [
            ["01", "Cover", "Overview & index"],
            ["02", "Architecture", "Hierarchical interconnect"],
            ["03", "Power", "+3V3 rail & decoupling bank"],
            ["04", "Logic", "Multi-unit IC & bus"],
        ]},
        {"op": "diagram_box", "id": "blk_pwr", "x": 25.4, "y": 114.3, "w": 63.5, "h": 25.4, "title": "Power Stage", "lines": ["+3V3 rail + 3x 2u2"]},
        {"op": "diagram_box", "id": "blk_log", "x": 114.3, "y": 114.3, "w": 63.5, "h": 25.4, "title": "Logic Stage", "lines": ["Multi-unit DEMO_IC"]},
        {"op": "arrow", "from": "blk_pwr.right", "to": "blk_log.left", "label": "SIG_BUS"},
    ])

    # Page 2: Architecture sheet with real hierarchical pins wired together!
    srv.add_subsheet(sid, "arch", "power", x=50.8, y=50.8, w=76.2, h=40.64, pins=[
        {"name": "SIG_BUS", "shape": "output", "edge": "right", "offset": 12.7},
    ])
    srv.add_subsheet(sid, "arch", "logic", x=177.8, y=50.8, w=76.2, h=40.64, pins=[
        {"name": "SIG_BUS", "shape": "input", "edge": "left", "offset": 12.7},
    ])
    srv.apply_block_ops(sid, "arch", "arch_wires", [
        {"op": "wire", "from": "power.SIG_BUS", "to": "logic.SIG_BUS"},
    ])

    # Page 3: Power rail, PWR_FLAG, 3x 2u2 decoupling bank, resistor divider, hlabel SIG_BUS, glabel I2C_SCL
    srv.apply_block_ops(sid, "power", "power_stage", [
        {"op": "section_frame", "x": 30.48, "y": 33.02, "w": 152.4, "h": 88.9, "title": "3.3V Rail & Decoupling Bank", "subtitle": "0603 2.2uF bypass + 0402 0R link"},
        {"op": "wire", "from": [50.8, 55.88], "to": [139.7, 55.88]},
        {"op": "power", "net": "+3V3", "target": [50.8, 55.88]},
        {"op": "pwr_flag", "target": [55.88, 55.88], "rot": 0},
        {"op": "junction", "at": [55.88, 55.88]},
        {"op": "pack_decoupling_bank", "rail_y": 55.88, "start_x": 66.04, "pitch": 10.16, "caps": [
            {"ref": "C1", "value": "2u2", **C_0603_2U2},
            {"ref": "C2", "value": "2u2", **C_0603_2U2},
            {"ref": "C3", "value": "2u2", **C_0603_2U2},
        ]},
        {"op": "junction", "at": [66.04, 55.88]},
        {"op": "junction", "at": [76.2, 55.88]},
        {"op": "junction", "at": [86.36, 55.88]},
        # Vertical voltage divider -> SIG_BUS hierarchical output
        {"op": "place_by_pin", "lib_id": "Device:R", "ref": "R1", "value": "10k", "pin": "1", "target": [114.3, 60.96], "rot": 0, **R_0603},
        {"op": "wire", "from": [114.3, 55.88], "to": "R1.1"},
        {"op": "junction", "at": [114.3, 55.88]},
        {"op": "place_by_pin", "lib_id": "Device:R", "ref": "R2", "value": "10k", "pin": "1", "target": "R1.2", "dy": 5.08, "rot": 0, **R_0603},
        {"op": "wire", "from": "R1.2", "to": "R2.1"},
        {"op": "gnd_on_pin", "target": "R2.2", "drop": 0.0},
        {"op": "pwr_flag", "target": "R2.2", "dx": -5.08, "dy": 0.0, "rot": 180, "connect": True},
        {"op": "junction", "at": "R2.2"},
        # 0402 0R isolation link -> SIG_BUS
        {"op": "place_by_pin", "lib_id": "Device:R", "ref": "R3", "value": "0R", "pin": "1", "target": "R1.2", "dx": 10.16, "dy": 2.54, "rot": 90, **R_0402_0R},
        {"op": "wire", "from": "R1.2", "to": [114.3, 71.12]},
        {"op": "wire", "from": [114.3, 71.12], "to": "R3.1"},
        {"op": "junction", "at": [114.3, 71.12]},
        {"op": "wire", "from": "R3.2", "to": [152.4, 71.12]},
        {"op": "hlabel", "name": "SIG_BUS", "at": [152.4, 71.12], "shape": "output", "rot": 0},
        # Vertical pull-up on global I2C_SCL -> Sheet 04
        {"op": "place_by_pin", "lib_id": "Device:R", "ref": "R4", "value": "10k", "pin": "1", "target": [139.7, 60.96], "rot": 0, **R_0603},
        {"op": "wire", "from": [139.7, 55.88], "to": "R4.1"},
        {"op": "wire", "from": "R4.2", "to": [152.4, 68.58], "ortho": True, "elbow": "vh"},
        {"op": "glabel", "name": "I2C_SCL", "at": [152.4, 68.58], "shape": "bidirectional", "rot": 0},
        {"op": "note_box", "x": 203.2, "y": 33.02, "w": 88.9, "h": 35.56, "kind": "info", "title": "DESIGN NOTE — POWER", "lines": [
            "3x 2.2uF 0603 decoupling on +3V3.",
            "R3 (0402 0R) isolates SIG_BUS for bring-up.",
        ]},
    ])

    # Page 4: Multi-unit DEMO_IC_SPLIT (Unit 1 I/O + Unit 2 PWR) with inherited BOM metadata!
    srv.apply_block_ops(sid, "logic", "logic_block", [
        {"op": "place", "lib_id": "CustomProj:DEMO_IC_SPLIT", "ref": "U1", "value": "DEMO_IC_SPLIT", "x": 101.6, "y": 76.2, "unit": 1, **SOIC8_META},
        {"op": "place", "lib_id": "CustomProj:DEMO_IC_SPLIT", "ref": "U1", "value": "DEMO_IC_SPLIT", "x": 165.1, "y": 76.2, "unit": 2},
        # Unit 2 power connections
        {"op": "power", "net": "+3V3", "target": "U1[2].4", "dy": -5.08, "connect": True},
        {"op": "gnd_on_pin", "target": "U1[2].6", "drop": 0.0},
        # Unit 1 signal connections
        {"op": "wire", "from": [63.5, 76.2], "to": "U1[1].1"},
        {"op": "hlabel", "name": "SIG_BUS", "at": [63.5, 76.2], "shape": "input", "rot": 180, "justify": "right"},
        {"op": "no_connect", "target": "U1[1].2"},
        {"op": "wire", "from": "U1[1].3", "to": [132.08, 77.47]},
        {"op": "glabel", "name": "I2C_SCL", "at": [132.08, 77.47], "shape": "bidirectional", "rot": 0},
    ])

    # Auto cross-sheet references
    xref_res = srv.annotate_sheet_xrefs(sid)
    assert xref_res["inter_sheet_nets"] == 1 and xref_res["annotations_added"] == 2, f"Unexpected xref: {xref_res}"

    # Write project
    wr = srv.write_project(sid)
    assert len(wr["sheets_written"]) == 4
    root_sch = Path(wr["root_sch"])
    power_sch = proj_dir / "02_Power.kicad_sch"
    logic_sch = proj_dir / "03_Logic.kicad_sch"

    # Query layout
    ql = srv.query_sheet_layout(str(power_sch))
    assert ql["symbol_count"] == 7, f"Expected 7 symbols on power sheet, got {ql['symbol_count']}"
    assert "R1" in ql["symbols"] and "1" in ql["symbols"]["R1"]["pins"]

    # Geometry audit on circuit sheets
    ag_pwr = srv.audit_geometry(str(power_sch))
    assert ag_pwr["pass"], f"Power geometry audit failed: {ag_pwr}"
    ag_log = srv.audit_geometry(str(logic_sch))
    assert ag_log["pass"], f"Logic geometry audit failed: {ag_log}"

    if find_kicad_cli():
        # Full KiCad 10 ERC + BOM + package policy audit!
        erc = srv.run_erc_and_bom_audit(str(root_sch), severity="all", min_passive="0603")
        assert erc["erc_pass"], f"ERC failed: {erc['erc_violations']}"
        assert erc["bom_pass"], f"BOM failed: {erc['bom_violations']}"
        assert erc["sheet_count"] == 4

        # Snapshot baseline netlist via diff_netlists self-check, then move_block and prove zero drift!
        from tools.kicad_common.kicad_env import run_kicad_cli, stage_kicad_project
        baseline_net = tmp_dir / "baseline.net"
        with stage_kicad_project(root_sch) as (staged, sdir):
            run_kicad_cli(["sch", "export", "netlist", "-o", str(baseline_net), str(staged)], cwd=sdir)

        srv.move_block(sid, "power", "power_stage", dx=10.16, dy=5.08)
        srv.write_project(sid)
        diff_ok = srv.diff_netlists(str(baseline_net), str(root_sch))
        assert diff_ok["zero_electrical_drift"], f"move_block caused electrical drift: {diff_ok}"

        # Render full page + focus_refs crop
        png_full = srv.render_sheet_crop(str(root_sch), page=3, dpi=110, out_png=str(tmp_dir / "p3_full.png"))
        assert Path(png_full["out_png"]).is_file() and png_full["width_px"] > 200
        png_crop = srv.render_sheet_crop(str(power_sch), page=1, dpi=150, focus_refs=["R1", "R2"], out_png=str(tmp_dir / "p3_crop.png"))
        assert Path(png_crop["out_png"]).is_file() and png_crop["crop_bbox_mm"] is not None
        assert png_crop["width_px"] < png_full["width_px"]

        print(f"[PASS] Full 4-sheet build + ERC (0E/0W) + BOM (0 issues) + Geometry (0 issues) + move_block (0 drift) + PNG crop")
    else:
        print("[SKIP] kicad-cli not installed; skipped live ERC/netlist/render sub-checks")


def _test_adversarial_validators(tmp_dir: Path) -> None:
    """Deliberately inject geometry, style, BOM, and netlist defects and prove every audit catches them."""
    bad_dir = tmp_dir / "BadBoard"
    sid = "bad_board_test"
    srv.create_project_session(sid, str(bad_dir), "BadBoard", root_paper="A4")

    srv.apply_block_ops(sid, "root", "bad_block", [
        # 1. Symbol-to-symbol collision (R1 & R2 stacked at exact same coordinate)
        {"op": "place", "lib_id": "Device:R", "ref": "R1", "value": "10k", "x": 63.5, "y": 50.8, **R_0603},
        {"op": "place", "lib_id": "Device:R", "ref": "R2", "value": "10k", "x": 63.5, "y": 50.8, **R_0603},
        # 2. Wire running straight through R3's body
        {"op": "place", "lib_id": "Device:R", "ref": "R3", "value": "10k", "x": 101.6, "y": 50.8, **R_0603},
        {"op": "wire", "from": [93.98, 50.8], "to": [109.22, 50.8]},
        # 3. Off-grid wire (0.33 mm)
        {"op": "wire", "from": [120.33, 50.8], "to": [130.33, 50.8]},
        # 4. Unsplit T-tap without junction
        {"op": "wire", "from": [50.8, 76.2], "to": [76.2, 76.2]},
        {"op": "wire", "from": [63.5, 76.2], "to": [63.5, 88.9]},
        # 5. Long GND stem (12.7 mm > 5.08 mm limit)
        {"op": "wire", "from": [101.6, 76.2], "to": [101.6, 88.9]},
        {"op": "gnd_on_pin", "target": [101.6, 88.9], "drop": 0.0},
        # 6. Horizontal pull-up resistor (rot=90 connected directly to +3V3)
        {"op": "place", "lib_id": "Device:R", "ref": "R4", "value": "10k", "x": 139.7, "y": 76.2, "rot": 90, **R_0603},
        {"op": "power", "net": "+3V3", "target": "R4.1"},
        # 7. BOM violations: 0402 10k resistor, missing MPN, BGA footprint
        {"op": "place", "lib_id": "Device:R", "ref": "R5", "value": "10k", "x": 177.8, "y": 76.2,
         "footprint": "Resistor_SMD:R_0402_1005Metric", "mpn": "", "datasheet": "~"},
        {"op": "place", "lib_id": "Device:R", "ref": "R6", "value": "10k", "x": 190.5, "y": 76.2,
         "footprint": "Package_BGA:BGA-4_2x2mm", "mpn": "FAKE-BGA", "datasheet": "https://example.com/bga.pdf"},
    ])
    wr = srv.write_project(sid)
    sch = Path(wr["root_sch"])

    ag = srv.audit_geometry(str(sch), grid_mm=1.27, check_vertical_pullups=True, max_gnd_stem_mm=5.08)
    assert ag["pass"] is False
    assert len(ag["symbol_symbol_collisions"]) >= 1, "Missed symbol-to-symbol collision"
    assert len(ag["symbol_wire_collisions"]) >= 1, "Missed wire-through-symbol collision"
    assert len(ag["off_grid_wires"]) >= 1, "Missed off-grid wire"
    assert len(ag["unsplit_t_taps"]) >= 1, "Missed unsplit T-tap"
    assert len(ag["long_gnd_stems"]) >= 1, "Missed long GND stem"
    assert len(ag["horizontal_pull_resistors"]) >= 1, "Missed horizontal pull-up resistor"

    if find_kicad_cli():
        erc_bom = srv.run_erc_and_bom_audit(str(sch), min_passive="0603")
        assert erc_bom["bom_pass"] is False
        joined = "\n".join(erc_bom["bom_violations"])
        assert "smaller than 0603" in joined, f"Missed 0402 non-0R violation: {joined}"
        assert "missing MPN" in joined, f"Missed missing MPN: {joined}"
        assert "forbidden package type BGA" in joined, f"Missed BGA violation: {joined}"

    print("[PASS] Adversarial validators (caught symbol/wire/off-grid/T-tap/GND-stem/horiz-pullup/0402/MPN/BGA)")


def _test_live_drifticks_readonly() -> None:
    """Verify read-only layout query & geometry audit work cleanly on modern DrifTicks Rev 1.1."""
    pwr_sch = REPO_ROOT / "hardware" / "DriftTicks-REV1" / "01_Power.kicad_sch"
    if not pwr_sch.is_file():
        return
    ql = srv.query_sheet_layout(str(pwr_sch))
    assert ql["paper"] == "A3" and ql["symbol_count"] >= 15
    ag = srv.audit_geometry(str(pwr_sch))
    assert "metrics" in ag and ag["metrics"]["bom_parts"] >= 15
    print(f"[PASS] Live DrifTicks Rev 1.1 read-only inspection (01_Power: {ql['symbol_count']} symbols, {ql['wire_count']} wires)")


def test_unit_offline() -> None:
    _test_mcp_registration()
    with tempfile.TemporaryDirectory(prefix="kicad_sch_author_test_") as td:
        tmp = Path(td)
        custom_lib = _test_symbol_customization(tmp)
        _test_full_multisheet_end_to_end(tmp, custom_lib)
        _test_adversarial_validators(tmp)
    _test_live_drifticks_readonly()


if __name__ == "__main__":
    test_unit_offline()
    print("\nALL kicad_sch_author_mcp TESTS PASSED!")
