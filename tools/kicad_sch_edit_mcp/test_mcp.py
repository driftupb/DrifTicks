"""Aggressive offline & KiCad-CLI test suite for `tools/kicad_sch_edit_mcp`.

Tests all 10 MCP tools end-to-end:
  1. FastMCP server registration (10 tools)
  2. Surgical in-place AST editing (`patch_component_properties`, `nudge_elements` with
     wire rubber-banding, `sync_symbol_from_lib`, atomic `apply_patch_batch` commit & abort)
  3. Semantic circuit analysis (`trace_signal_path`, `extract_power_tree`, `detect_subcircuits`
     math verification, `map_sheet_interfaces` orphan detection)
  4. EE-level rule audits (`audit_electrical_rules`) & revision changelog (`diff_schematic_revisions`)
  5. Live read-only validation against modern `hardware/DriftTicks-REV1/DrifTicks-REV1.kicad_sch`

Run directly:
    python -m tools.kicad_sch_edit_mcp.test_mcp
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.kicad_common.kicad_env import find_kicad_cli, find_kicad_share_dir
from tools.kicad_sch_author_mcp import server as author_srv
from tools.kicad_sch_edit_mcp import server as srv

R_0603 = {
    "footprint": "Resistor_SMD:R_0603_1608Metric",
    "mpn": "RC0603FR-0710KL",
    "datasheet": "https://example.com/r.pdf",
}


def _test_registration() -> None:
    assert srv.mcp.name == "kicad_sch_edit"
    tools = set(srv.mcp._tool_manager._tools.keys())
    expected = {
        "patch_component_properties",
        "nudge_elements",
        "sync_symbol_from_lib",
        "apply_patch_batch",
        "trace_signal_path",
        "extract_power_tree",
        "detect_subcircuits",
        "map_sheet_interfaces",
        "audit_electrical_rules",
        "diff_schematic_revisions",
    }
    missing = expected - tools
    assert not missing, f"Missing registered MCP tools: {missing}"
    print(f"[PASS] FastMCP registration ({len(tools)} tools verified)")


def _test_surgical_editing(tmp_dir: Path) -> None:
    """Build a small 2-sheet schematic, then test surgical property patches, rubber-band nudges, sync, and atomic batch."""
    proj = tmp_dir / "EditProj"
    sid = "edit_proj_test"
    author_srv.create_project_session(sid, str(proj), "EditProj", root_paper="A4")
    author_srv.create_sheet(sid, "sub", "01_Sub.kicad_sch", "Sub Sheet", paper="A4", page=2, parent_sheet_id="root")
    author_srv.add_subsheet(sid, "root", "sub", x=177.8, y=50.8, w=50.8, h=25.4)

    author_srv.apply_block_ops(sid, "root", "main", [
        {"op": "place", "lib_id": "Device:R", "ref": "R1", "value": "10k", "x": 76.2, "y": 63.5, **R_0603},
        {"op": "power", "net": "+3V3", "target": "R1.1", "dy": -5.08, "connect": True},
        {"op": "pwr_flag", "target": "R1.1", "dx": 5.08, "dy": -5.08, "connect": False},
        {"op": "wire", "from": [76.2, 54.61], "to": [81.28, 54.61]},
        {"op": "gnd_on_pin", "target": "R1.2", "drop": 2.54},
        {"op": "label", "name": "SIG_A", "at": "R1.2"},
        {"op": "glabel", "name": "ORPHAN_NET", "at": [101.6, 63.5], "shape": "output"},
        {"op": "text", "text": "DESIGN NOTE: Keep tidy", "x": 30.48, "y": 114.3},
    ])
    author_srv.apply_block_ops(sid, "sub", "sub_blk", [
        {"op": "place", "lib_id": "Device:R", "ref": "R2", "value": "4.7k", "x": 76.2, "y": 63.5, **R_0603},
        {"op": "power", "net": "+3V3", "target": "R2.1"},
        {"op": "gnd_on_pin", "target": "R2.2"},
    ])
    wr = author_srv.write_project(sid)
    root_sch = Path(wr["root_sch"])

    # 1. Dry-run + real patch_component_properties across hierarchy (R1 on root, R2 on sub)
    dry = srv.patch_component_properties(
        str(root_sch),
        [
            {"ref": "R1", "properties": {"Value": "20k", "Tolerance": "0.1%"}, "dnp": True, "in_bom": False},
            {"ref": "R2", "properties": {"Value": "2.2k"}},
        ],
        dry_run=True,
    )
    assert dry["change_count"] >= 4 and "20k" not in root_sch.read_text(encoding="utf-8")

    real = srv.patch_component_properties(
        str(root_sch),
        [
            {"ref": "R1", "properties": {"Value": "20k", "Tolerance": "0.1%"}, "dnp": True, "in_bom": False},
            {"ref": "R2", "properties": {"Value": "2.2k"}},
        ],
        dry_run=False,
    )
    assert real["unmatched_refs"] == [] and len(real["modified_files"]) == 2
    assert '"20k"' in root_sch.read_text(encoding="utf-8")
    assert '"2.2k"' in (proj / "01_Sub.kicad_sch").read_text(encoding="utf-8")

    # 2. Nudge field, label, text, and symbol WITH rubber-banding
    nd = srv.nudge_elements(
        str(root_sch),
        [
            {"kind": "field", "ref": "R1", "field": "Reference", "dx": 1.27, "dy": -1.27},
            {"kind": "label", "name": "SIG_A", "dx": 2.54, "dy": 0.0},
            {"kind": "text", "contains": "DESIGN NOTE", "dx": 5.08, "dy": 0.0},
            {"kind": "symbol", "ref": "R1", "dx": 0.0, "dy": 2.54, "rubber_band": True},
        ],
    )
    assert nd["applied_count"] == 4 and not nd["errors"]
    assert nd["applied"][3]["wires_stretched"] >= 1, "Rubber-band should stretch attached wires"

    # 3. Sync embedded symbol from KiCad built-in Device.kicad_sym
    dev_lib = find_kicad_share_dir("symbols", "KICAD10_SYMBOL_DIR") / "Device.kicad_sym"
    if dev_lib.is_file():
        sy = srv.sync_symbol_from_lib(str(root_sch), "Device:R", str(dev_lib))
        assert sy["replaced"] is True

    # 4. Atomic apply_patch_batch: valid batch commits; wire-breaking batch aborts with zero live mutation
    ok_batch = srv.apply_patch_batch(
        str(root_sch),
        property_patches=[{"ref": "R1", "properties": {"Value": "22k"}}],
        nudges_by_sheet={"EditProj.kicad_sch": [{"kind": "field", "ref": "R1", "field": "Value", "dx": 0.0, "dy": 1.27}]},
        allow_netlist_change=False,
    )
    assert ok_batch["committed"] is True
    assert '"22k"' in root_sch.read_text(encoding="utf-8")

    if find_kicad_cli():
        bad_batch = srv.apply_patch_batch(
            str(root_sch),
            nudges_by_sheet={"EditProj.kicad_sch": [{"kind": "symbol", "ref": "R1", "dx": 12.7, "dy": 0.0, "rubber_band": False}]},
            allow_netlist_change=False,
        )
        assert bad_batch["committed"] is False and "drift" in bad_batch.get("aborted_reason", "").lower()

    # 5. map_sheet_interfaces catches ORPHAN_NET
    iface = srv.map_sheet_interfaces(str(root_sch))
    assert "ORPHAN_NET" in iface["orphaned_global_labels"]
    print("[PASS] Surgical editing (patch_component_properties, rubber-band nudge, sync_symbol, atomic rollback, map_sheet_interfaces)")


def _test_semantics_and_review(tmp_dir: Path) -> None:
    """Verify signal tracing, power tree, subcircuit math (divider/RC/LED), EE rules, and revision diffing."""
    net_v1 = tmp_dir / "rev1.net"
    net_v1.write_text(
        '(export (version "E")\n'
        '  (components\n'
        '    (comp (ref "J1") (value "SMA_ANT") (footprint "SMA") (libsource (lib "Connector") (part "Conn_Coaxial")))\n'
        '    (comp (ref "U1") (value "LDL212") (footprint "SOIC-8") (libsource (lib "Reg") (part "LDL212")) (property (name "MPN") (value "LDL212DR")))\n'
        '    (comp (ref "U2") (value "MCU") (footprint "LQFP-64") (libsource (lib "MCU") (part "STM32")) (property (name "MPN") (value "STM32C5")))\n'
        '    (comp (ref "C1") (value "2u2") (footprint "C_0603") (libsource (lib "Device") (part "C")))\n'
        '    (comp (ref "C2") (value "2u2") (footprint "C_0603") (libsource (lib "Device") (part "C")))\n'
        '    (comp (ref "R1") (value "18k") (footprint "R_0603") (libsource (lib "Device") (part "R")))\n'
        '    (comp (ref "R2") (value "10k") (footprint "R_0603") (libsource (lib "Device") (part "R")))\n'
        '    (comp (ref "R3") (value "1k") (footprint "R_0603") (libsource (lib "Device") (part "R")))\n'
        '    (comp (ref "C3") (value "2u2") (footprint "C_0603") (libsource (lib "Device") (part "C")))\n'
        '    (comp (ref "R4") (value "1k") (footprint "R_0603") (libsource (lib "Device") (part "R")))\n'
        '    (comp (ref "D1") (value "PWR_3V3") (footprint "LED_0603") (libsource (lib "Device") (part "LED")))\n'
        '    (comp (ref "R5") (value "33R") (footprint "R_0603") (libsource (lib "Device") (part "R")))\n'
        '    (comp (ref "C4") (value "47p") (footprint "C_0603") (libsource (lib "Device") (part "C")))\n'
        '    (comp (ref "R6") (value "4k7") (footprint "R_0603") (libsource (lib "Device") (part "R")))\n'
        '    (comp (ref "R7") (value "50R") (footprint "R_0603") (libsource (lib "Device") (part "R")))\n'
        '    (comp (ref "D2") (value "LED_HOT") (footprint "LED_0603") (libsource (lib "Device") (part "LED")))\n'
        '  )\n'
        '  (nets\n'
        '    (net (code "1") (name "+5V") (node (ref "U1") (pin "4") (pinfunction "VIN") (pintype "power_in")))\n'
        '    (net (code "2") (name "+3V3")\n'
        '      (node (ref "U1") (pin "1") (pinfunction "VOUT") (pintype "power_out"))\n'
        '      (node (ref "U2") (pin "1") (pinfunction "VDD") (pintype "power_in"))\n'
        '      (node (ref "C1") (pin "1")) (node (ref "C2") (pin "1"))\n'
        '      (node (ref "R1") (pin "1")) (node (ref "R4") (pin "1"))\n'
        '      (node (ref "R6") (pin "1")) (node (ref "R7") (pin "1")))\n'
        '    (net (code "3") (name "GND")\n'
        '      (node (ref "U1") (pin "2")) (node (ref "U2") (pin "2"))\n'
        '      (node (ref "C1") (pin "2")) (node (ref "C2") (pin "2"))\n'
        '      (node (ref "R2") (pin "2")) (node (ref "C3") (pin "2"))\n'
        '      (node (ref "D1") (pin "1")) (node (ref "C4") (pin "2"))\n'
        '      (node (ref "D2") (pin "1")))\n'
        '    (net (code "4") (name "/DIV_MID") (node (ref "R1") (pin "2")) (node (ref "R2") (pin "1")) (node (ref "U1") (pin "8")))\n'
        '    (net (code "5") (name "/DAC_OUT") (node (ref "U2") (pin "3")) (node (ref "R3") (pin "1")))\n'
        '    (net (code "6") (name "/VCXO_VC") (node (ref "R3") (pin "2")) (node (ref "C3") (pin "1")) (node (ref "U2") (pin "4")))\n'
        '    (net (code "7") (name "/LED1_K") (node (ref "R4") (pin "2")) (node (ref "D1") (pin "2")))\n'
        '    (net (code "8") (name "/LED2_K") (node (ref "R7") (pin "2")) (node (ref "D2") (pin "2")))\n'
        '    (net (code "9") (name "/RF_A") (node (ref "J1") (pin "1")) (node (ref "R5") (pin "1")) (node (ref "C4") (pin "1")))\n'
        '    (net (code "10") (name "/RF_B") (node (ref "R5") (pin "2")) (node (ref "U2") (pin "5")))\n'
        '    (net (code "11") (name "/I2C_1V8_SCL") (node (ref "R6") (pin "2")) (node (ref "U2") (pin "6")))\n'
        '    (net (code "12") (name "/I2C_3V3_SDA") (node (ref "U2") (pin "7")) (node (ref "U1") (pin "5")))\n'
        '  )\n'
        ')\n',
        encoding="utf-8",
    )

    # 1. trace_signal_path from J1.1 -> R5 (33R) -> U2.5 with shunt C4 (47p)
    tr = srv.trace_signal_path(str(net_v1), "J1.1")
    assert len(tr["series_hops"]) == 1 and "R5" in tr["series_hops"][0]["via"]
    assert any(s["ref"] == "C4" for s in tr["shunt_branches"])
    assert any(e["ref"] == "U2" and e["pin"] == "5" for e in tr["endpoints"])

    # 2. extract_power_tree -> +3V3 has 4.4 uF decoupling and U1 bridges +5V <-> +3V3
    pt = srv.extract_power_tree(str(net_v1))
    assert pt["rails"]["+3V3"]["total_decoupling_uF"] == 4.4
    assert any(l["ref"] == "U1" for l in pt["inter_rail_links"])

    # 3. detect_subcircuits math verification
    sc = srv.detect_subcircuits(str(net_v1))
    assert len(sc["dividers"]) == 1 and abs(sc["dividers"][0]["v_out_est_V"] - 1.1786) < 0.01
    assert any(abs(f["fc_Hz"] - 72.34) < 0.2 for f in sc["rc_filters"])
    assert any(l["led"].startswith("D1") and abs(l["i_led_est_mA"] - 1.3) < 0.05 for l in sc["led_chains"])

    # 4. audit_electrical_rules catches all 4 injected EE issues
    ee = srv.audit_electrical_rules(str(net_v1))
    rules_hit = {f["rule"] for f in ee["findings"]}
    assert "i2c_missing_pullup" in rules_hit, f"Missed missing I2C pullup: {ee}"
    assert "rail_missing_decoupling" in rules_hit, f"Missed +5V missing decoupling: {ee}"
    assert "voltage_domain_pullup_mismatch" in rules_hit, f"Missed 1V8-to-3V3 pullup mismatch: {ee}"
    assert "led_current_out_of_range" in rules_hit, f"Missed 26mA hot LED: {ee}"

    # 5. diff_schematic_revisions
    net_v2 = tmp_dir / "rev2.net"
    net_v2.write_text(net_v1.read_text(encoding="utf-8").replace('(value "18k")', '(value "20k")'), encoding="utf-8")
    rev = srv.diff_schematic_revisions(str(net_v1), str(net_v2))
    assert rev["zero_electrical_drift"] is True
    assert len(rev["modified_parts"]) == 1 and rev["modified_parts"][0]["ref"] == "R1"
    print("[PASS] Semantics, EE rules & revision diff (signal trace, power tree, divider/RC/LED math, 4 EE rules, rev diff)")


def _test_live_drifticks_readonly() -> None:
    """Validate read-only semantic & EE tools against modern DrifTicks Rev 1.1."""
    root_sch = REPO_ROOT / "hardware" / "DriftTicks-REV1" / "DrifTicks-REV1.kicad_sch"
    if not root_sch.is_file():
        return
    iface = srv.map_sheet_interfaces(str(root_sch))
    assert iface["sheet_count"] >= 8
    if find_kicad_cli():
        pt = srv.extract_power_tree(str(root_sch))
        assert "+3V3" in pt["rails"] and pt["rails"]["+3V3"]["decoupling_count"] >= 10
        tr = srv.trace_signal_path(str(root_sch), "J1.1")
        assert len(tr["series_hops"]) >= 1
        sc = srv.detect_subcircuits(str(root_sch))
        assert len(sc["dividers"]) >= 1 and len(sc["rc_filters"]) >= 1
        print(
            f"[PASS] Live DrifTicks Rev 1.1 read-only semantics "
            f"({iface['sheet_count']} sheets, +3V3={pt['rails']['+3V3']['total_decoupling_uF']} uF, "
            f"{len(sc['dividers'])} dividers, {len(sc['rc_filters'])} RC filters)"
        )


def test_unit_offline() -> None:
    _test_registration()
    with tempfile.TemporaryDirectory(prefix="kicad_sch_edit_test_") as td:
        tmp = Path(td)
        _test_surgical_editing(tmp)
        _test_semantics_and_review(tmp)
    _test_live_drifticks_readonly()


if __name__ == "__main__":
    test_unit_offline()
    print("\nALL kicad_sch_edit_mcp TESTS PASSED!")
