"""Minimal, runnable KiCad 10 schematic template using CompactSchBuilder.

Demonstrates the full programmatic workflow on a small 5V -> 3.3V LDO block:
  1. Register built-in KiCad 10 symbols + project library symbol (DrifTicks:LDL212DR)
  2. Write a matching .kicad_pro (with net_settings colors/widths) and sym-lib-table
  3. Place components relatively with place() / place_by_pin() / pack_decoupling_bank()
  4. Wire directly with wire() / poly() / gnd_on_pin() / route_channel()
  5. Verify via audit_schematic() (KiCad ERC + netlist export + collision & BOM checks)
  6. Export PDF and render PNG via kicad-cli + PyMuPDF (fitz)

Usage:
    python tools/kicad/example_minimal_block.py --out-dir <scratch_dir>
"""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.kicad.compact_sch import CompactSchBuilder, audit_schematic, KICAD_CLI_DEFAULT

PROJ_SYM = ROOT / "hardware" / "libraries" / "kicad" / "DrifTicks.kicad_sym"
PROJ_FP = ROOT / "hardware" / "libraries" / "kicad" / "DrifTicks.pretty"


def write_project_files(out_dir: Path, stem: str) -> None:
    """Create a matching .kicad_pro (with net classes) and sym-lib-table."""
    out_dir.mkdir(parents=True, exist_ok=True)

    # Project-local sym-lib-table & fp-lib-table pointing to DrifTicks libraries
    sym_uri = PROJ_SYM.as_posix()
    fp_uri = PROJ_FP.as_posix()
    (out_dir / "sym-lib-table").write_text(
        '(sym_lib_table\n  (version 7)\n'
        f'  (lib (name "DrifTicks")(type "KiCad")(uri "{sym_uri}")(options "")(descr "DrifTicks symbols"))\n'
        ')\n',
        encoding="utf-8",
    )
    (out_dir / "fp-lib-table").write_text(
        '(fp_lib_table\n  (version 7)\n'
        f'  (lib (name "DrifTicks")(type "KiCad")(uri "{fp_uri}")(options "")(descr "DrifTicks footprints"))\n'
        ')\n',
        encoding="utf-8",
    )

    # Matching .kicad_pro so kicad-cli applies net_settings colors & widths
    pro = {
        "meta": {"filename": f"{stem}.kicad_pro", "version": 3},
        "net_settings": {
            "classes": [
                {"name": "Default", "wire_width": 8, "schematic_color": "rgba(0, 0, 0, 0.0)"},
                {"name": "GND", "wire_width": 24, "schematic_color": "rgb(0, 0, 0)"},
                {"name": "PWR_5V", "wire_width": 24, "schematic_color": "rgb(190, 20, 60)"},
                {"name": "PWR_3V3", "wire_width": 24, "schematic_color": "rgb(210, 35, 35)"},
                {"name": "CTRL", "wire_width": 12, "schematic_color": "rgb(0, 130, 130)"},
            ],
            "netclass_patterns": [
                # Global power symbols have NO leading slash; root-sheet local labels DO have '/'
                {"pattern": "GND", "netclass": "GND"},
                {"pattern": "+5V", "netclass": "PWR_5V"},
                {"pattern": "+3V3", "netclass": "PWR_3V3"},
                {"pattern": "/LDO_*", "netclass": "CTRL"},
            ],
        },
    }
    (out_dir / f"{stem}.kicad_pro").write_text(json.dumps(pro, indent=2), encoding="utf-8")


def build_example(out_dir: Path) -> Path:
    stem = "Example_LDO_Block"
    write_project_files(out_dir, stem)
    sch_path = out_dir / f"{stem}.kicad_sch"

    sch = CompactSchBuilder(
        project_name=stem,
        root_uuid="11111111-2222-4333-8444-555555555555",
        paper="A4",
        title="Minimal 5V -> 3.3V LDO Reference Block",
        rev="1.0",
        company="DRIFT / DrifTicks",
        date="2026-12-24",
    )

    # 1. Register symbols (KiCad 10 built-ins + project library)
    for lib_name, sym_name in [
        ("Device", "R"),
        ("Device", "C"),
        ("Connector", "TestPoint"),
        ("Connector_Generic", "Conn_01x02"),
        ("power", "+5V"),
        ("power", "+3V3"),
        ("power", "GND"),
        ("power", "PWR_FLAG"),
    ]:
        sch.register(lib_name, sym_name)
    sch.register("DrifTicks", "LDL212DR", lib_path=PROJ_SYM)

    # Reusable Mouser-verified BOM metadata (all passives >= 0603)
    CAP_2U2 = dict(
        footprint="Capacitor_SMD:C_0603_1608Metric",
        mpn="GRM188R6YA225KA12D",
        datasheet="https://search.murata.co.jp/Ceramy/image/img/A01X/G101/ENG/GRM188R6YA225KA12-01.pdf",
        desc="2.2uF 35V X5R 0603 MLCC",
    )
    R_10K = dict(
        footprint="Resistor_SMD:R_0603_1608Metric",
        mpn="RC0603FR-0710KL",
        datasheet="https://www.yageo.com/upload/media/product/productsearch/datasheet/rchip/PYu-RC_Group_51_RoHS_L_12.pdf",
        desc="10k 1% 0603 resistor",
    )
    R_18K = dict(
        footprint="Resistor_SMD:R_0603_1608Metric",
        mpn="RC0603FR-0718KL",
        datasheet="https://www.yageo.com/upload/media/product/productsearch/datasheet/rchip/PYu-RC_Group_51_RoHS_L_12.pdf",
        desc="18k 1% 0603 resistor",
    )
    TP_META = dict(
        footprint="TestPoint:TestPoint_Pad_D2.0mm",
        mpn="TESTPOINT_PAD_2MM",
        datasheet="https://www.kicad.org/",
        desc="2.0mm circular copper test pad",
    )

    # 2. Section heading
    sch.heading("1. MINIMAL 5V -> 3.3V LDO BLOCK (COMPACTSCHBUILDER TEMPLATE)", 40.64, 53.34, (190, 20, 60))

    # 3. Power input connector (J1) + route_channel() example feeding +5V & GND
    P5_Y = 76.20
    j1 = sch.place(
        "Connector_Generic:Conn_01x02", "J1", "PWR_IN_5V", 48.26, P5_Y,
        footprint="Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical",
        mpn="61300211121",
        datasheet="https://www.we-online.com/components/products/datasheet/61300211121.pdf",
        desc="2-pin 2.54mm power input header",
        ref_offset=(-2.54, -5.08, ""), val_offset=(-2.54, -3.175, ""),
    )
    sch.gnd_on_pin(j1["2"], drop=2.54)
    sch.pwr_flag(round(j1["2"][0] + 5.08, 4), j1["2"][1], rot=0)
    sch.wire(j1["2"][0], j1["2"][1], round(j1["2"][0] + 5.08, 4), j1["2"][1])
    sch.junction(j1["2"][0], j1["2"][1])

    # +5V input rail + hidden PWR_FLAG + 2x 2.2uF decoupling bank
    sch.wire(j1["1"][0], j1["1"][1], 104.14, j1["1"][1])
    sch.power("+5V", 63.50, round(j1["1"][1] - 5.08, 4))
    sch.wire(63.50, round(j1["1"][1] - 5.08, 4), 63.50, j1["1"][1])
    sch.junction(63.50, j1["1"][1])
    sch.pwr_flag(71.12, round(j1["1"][1] - 5.08, 4))
    sch.wire(71.12, round(j1["1"][1] - 5.08, 4), 71.12, j1["1"][1])
    sch.junction(71.12, j1["1"][1])
    sch.pack_decoupling_bank(
        [("C1", "2u2", CAP_2U2), ("C2", "2u2", CAP_2U2)],
        rail_y=j1["1"][1], start_x=78.74, pitch=7.62,
    )
    sch.junction(78.74, j1["1"][1])
    sch.junction(86.36, j1["1"][1])

    # 4. Anchor LDO U1 directly on the +5V rail using place_by_pin()
    u1 = sch.place_by_pin(
        "DrifTicks:LDL212DR", "U1", "LDL212DR", "4", (104.14, j1["1"][1]),
        footprint="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
        mpn="LDL212DR",
        datasheet="https://www.st.com/resource/en/datasheet/ldl212.pdf",
        desc="1.2A low-dropout adjustable LDO, SOIC-8",
        ref_offset=(0, -10.16, ""), val_offset=(0, -8.255, ""),
    )
    # Horizontal 10k EN pull-up (rot=90 keeps text horizontal in KiCad 10)
    r1 = sch.place_by_pin(
        "Device:R", "R1", "10k", "2", u1["5"], rot=90,
        ref_offset=(0, 3.175, ""), val_offset=(0, 5.08, ""), **R_10K,
    )
    sch.poly([r1["1"], (r1["1"][0], j1["1"][1])])
    sch.junction(r1["1"][0], j1["1"][1])
    sch.gnd_on_pin(u1["2"], drop=0.0)  # Single collapsed GND pin (pins 3, 6, 7 hidden stacked!)

    # 5. +3V3 output rail: aligned ADJ divider, output cap + power arrow, and TestPoint
    V33_Y = u1["1"][1]
    sch.wire(u1["1"][0], V33_Y, 175.26, V33_Y)

    # R2/R3 feedback divider (Vout = 0.8V * (1 + 18k/10k) = 2.24V? Wait: LDL212 Vref = 1.18V -> 3.30V!)
    r2 = sch.place_by_pin(
        "Device:R", "R2", "18k", "1", (152.40, round(V33_Y + 2.54, 4)),
        ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_18K,
    )
    sch.wire(152.40, V33_Y, r2["1"][0], r2["1"][1])
    sch.junction(152.40, V33_Y)
    r3 = sch.place_by_pin(
        "Device:R", "R3", "10k", "1", r2["2"],
        ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_10K,
    )
    sch.gnd_on_pin(r3["2"], drop=0.0)
    # Route ADJ via route_channel(): list of (src_xy, dst_xy, label_or_None, label_side)
    sch.route_channel([(u1["8"], r2["2"], "LDO_3V3_ADJ", "src")], channel_x_start=147.32, pitch=2.54, direction=-1)
    sch.junction(152.40, r2["2"][1])

    # Aligned +3V3 arrow directly above C3 (4-way junction is auto-split on write!)
    c3 = sch.place_by_pin(
        "Device:C", "C3", "2u2", "1", (165.10, round(V33_Y + 2.54, 4)),
        ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2,
    )
    sch.wire(165.10, round(V33_Y - 5.08, 4), c3["1"][0], c3["1"][1])
    sch.power("+3V3", 165.10, round(V33_Y - 5.08, 4))
    sch.junction(165.10, V33_Y)
    sch.gnd_on_pin(c3["2"], drop=0.0)

    # 2.0 mm Signal TestPoint + matched GND TestPoint
    tp1 = sch.place(
        "Connector:TestPoint", "TP1", "+3V3", 175.26, round(V33_Y - 5.08, 4), rot=0,
        ref_offset=(0, -4.445, ""), val_offset=(0, -6.35, ""), **TP_META,
    )
    sch.wire(175.26, V33_Y, tp1["1"][0], tp1["1"][1])

    tp2 = sch.place(
        "Connector:TestPoint", "TP2", "GND", 175.26, round(V33_Y + 15.24, 4), rot=0,
        ref_offset=(0, -4.445, ""), val_offset=(0, -6.35, ""), **TP_META,
    )
    sch.gnd_on_pin(tp2["1"], drop=2.54)

    sch.note(
        "TEMPLATE NOTE: Vout = 1.18V * (1 + 18k/10k) = 3.30V. All passives >= 0603.\n"
        "Demonstrates relative pin placement, 4-way junction auto-splitting, and full ERC + netlist verification.",
        40.64, 106.68,
    )

    sch.write(sch_path)
    return sch_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and verify minimal KiCad 10 schematic example.")
    parser.add_argument("--out-dir", type=Path, default=Path(tempfile.gettempdir()) / "kicad_example_block")
    args = parser.parse_args()

    sch_path = build_example(args.out_dir)
    erc_json = args.out_dir / "erc.json"
    netlist_out = args.out_dir / "example.net"
    m = audit_schematic(sch_path, proj_fp_dir=PROJ_FP, erc_json_out=erc_json, netlist_out=netlist_out)

    print("=== MINIMAL EXAMPLE AUDIT SCORECARD ===")
    print(f"  Output: {sch_path}")
    print(f"  BOM={m['bom_parts']} parts | Wires={m['wires']} ({m['wire_len_mm']} mm) | Crossings={m['crossings']}")
    print(f"  GND-wire={m['gnd_wire_collisions']} | Sym-wire={len(m['symbol_wire_collisions'])} | Sym-sym={len(m['symbol_symbol_collisions'])}")
    print(f"  ERC={m['erc_errors']}E / {m['erc_warnings']}W | Constraints={len(m['constraint_violations'])}")
    for n in ("+5V", "+3V3", "/LDO_3V3_ADJ", "GND"):
        nodes = m["nets"].get(n, [])
        print(f"  NET {n:<14} ({len(nodes):>2} pins): " + ", ".join(f"{r}.{p}" for r, p in nodes))

    # Export PDF and render PNG if PyMuPDF (fitz) is available
    pdf_out = args.out_dir / f"{sch_path.stem}.pdf"
    subprocess.run([str(KICAD_CLI_DEFAULT), "sch", "export", "pdf", "--output", str(pdf_out), str(sch_path)], check=True)
    try:
        import fitz
        doc = fitz.open(pdf_out)
        png_out = args.out_dir / f"{sch_path.stem}.png"
        doc[0].get_pixmap(dpi=150).save(png_out)
        print(f"  Rendered PNG: {png_out}")
    except ImportError:
        print("  (PyMuPDF not installed; skipped PNG render)")

    assert m["erc_errors"] == 0 and m["erc_warnings"] == 0, f"ERC failed: {m['erc_errors']}E/{m['erc_warnings']}W"
    assert m["gnd_wire_collisions"] == 0
    assert len(m["symbol_wire_collisions"]) == 0
    assert len(m["symbol_symbol_collisions"]) == 0
    assert len(m["constraint_violations"]) == 0
    print("ALL CHECKS PASSED!")


if __name__ == "__main__":
    main()
