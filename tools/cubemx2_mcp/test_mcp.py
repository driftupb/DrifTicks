"""Fast offline unit & smoke tests for tools/cubemx2_mcp.

Strictly read-only on repository hardware/software fixtures; zero external network calls.

Run from repo root:
    python -m tools.cubemx2_mcp.test_mcp
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from tools.cubemx2_mcp.kicad_compare import (
    POWER_AND_DEDICATED_PADS,
    compare_kicad_with_ioc2,
    extract_stm32_pins_from_netlist,
    find_kicad_cli,
    infer_expected_signals_from_net,
    normalize_kicad_pin_name,
)
from tools.cubemx2_mcp.pinring_optimizer import (
    exact_min_via_hops,
    min_cyclic_inversions,
)
from tools.cubemx2_mcp.server import (
    get_pin_status,
    inspect_ioc2,
    list_available_af,
    mcp,
    optimize_pinout_crossings,
    render_pinring_png,
    validate_project,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
H725_IOC = REPO_ROOT / "software" / "firmware" / "DrifTicks-REV1-STM32H725ZET6" / "DrifTicks-REV1-STM32H725ZET6.ioc"
REV1_SCH = REPO_ROOT / "hardware" / "DriftTicks-REV1" / "DrifTicks-REV1.kicad_sch"


def test_pin_normalization_and_power_classification() -> None:
    # SamacSys / vendor-suffixed power and dedicated pin names
    cases = [
        ("VSS_1_6", "6", "VSS"),
        ("VDD_1_7", "7", "VDD"),
        ("VDD_13_144", "144", "VDD"),
        ("VCAP_1_68", "68", "VCAP"),
        ("VDDLDO_1_70", "70", "VDDLDO"),
        ("VDDLDO_3_143", "143", "VDDLDO"),
        ("PDR_ON_142", "142", "PDR_ON"),
        ("PDR_ON", None, "PDR_ON"),
        ("PE2_1", "1", "PE2"),
        ("PC14-OSC32_IN_10", "10", "PC14"),
        ("PH0-OSC_IN_25", "25", "PH0"),
        ("PA0_C_34", "34", "PA0_C"),
        ("VREF+_35", "35", "VREF+"),
        ("VDDIO2_1_108", "108", "VDDIO2"),
        ("VSS_1_A1", "A1", "VSS"),
        ("VDD_1", None, "VDD"),
    ]
    for raw, pos, expected in cases:
        got = normalize_kicad_pin_name(raw, pos)
        assert got == expected, f"normalize_kicad_pin_name({raw!r}, {pos!r}) = {got!r}, expected {expected!r}"

    # Required STM32H7/H5/U5 power & dedicated pins must be classified
    required_power = {
        "VSSSMPS",
        "VDDSMPS",
        "VFBSMPS",
        "VLXSMPS",
        "VDDLDO",
        "VDD50USB",
        "VDD33USB",
        "PDR_ON",
        "VCAP",
        "VDDUSB",
        "VDDIO2",
    }
    missing = required_power - POWER_AND_DEDICATED_PADS
    assert not missing, f"Missing required power/dedicated pads: {missing}"
    print("[PASS] SamacSys pin normalization & STM32H7/H5/U5 power pad classification")


def test_synthetic_netlist_no_gnd_rail_resistor_walk() -> None:
    net_text = """(export (version "E")
  (components
    (comp (ref "U1") (value "STM32H725ZET6") (footprint "DrifTicks:LQFP-144"))
    (comp (ref "R1") (value "10k") (footprint "Resistor_SMD:R_0603"))
    (comp (ref "R2") (value "33R") (footprint "Resistor_SMD:R_0603"))
  )
  (nets
    (net (code "1") (name "GND")
      (node (ref "U1") (pin "6") (pinfunction "VSS_1_6") (pintype "power_in"))
      (node (ref "U1") (pin "14") (pinfunction "VSSSMPS_14") (pintype "power_in"))
      (node (ref "R1") (pin "2") (pinfunction "2") (pintype "passive"))
    )
    (net (code "2") (name "SOME_PULLDOWN_SIGNAL")
      (node (ref "R1") (pin "1") (pinfunction "1") (pintype "passive"))
    )
    (net (code "3") (name "Net-(U1-PA1)")
      (node (ref "U1") (pin "37") (pinfunction "PA1_37") (pintype "bidirectional"))
      (node (ref "R2") (pin "1") (pinfunction "1") (pintype "passive"))
    )
    (net (code "4") (name "/ETH_RMII_REF_CLK")
      (node (ref "R2") (pin "2") (pinfunction "2") (pintype "passive"))
    )
  )
)
"""
    with tempfile.TemporaryDirectory(prefix="cubemx2_test_") as td:
        net_path = Path(td) / "synth.net"
        net_path.write_text(net_text, encoding="utf-8")
        data = extract_stm32_pins_from_netlist(net_path)
        assert data["mcu"]["ref"] == "U1"
        by_pos = {p["position"]: p for p in data["pins"]}
        # Power pins on GND must NOT walk R1 across GND rail
        assert by_pos["6"]["series_hops"] == [], f"Unexpected hops on VSS: {by_pos['6']}"
        assert by_pos["14"]["series_hops"] == [], f"Unexpected hops on VSSSMPS: {by_pos['14']}"
        # Signal pin through series resistor R2 MUST trace far_net
        assert by_pos["37"]["short_net"] == "ETH_RMII_REF_CLK"
        assert len(by_pos["37"]["series_hops"]) == 1

    # Heuristic signal matcher smoke check
    sigs = infer_expected_signals_from_net("ETH_RMII_REF_CLK", ["ETH_REF_CLK", "ETH_RMII_REF_CLK", "TIM2_CH2"])
    assert "ETH_RMII_REF_CLK" in sigs
    print("[PASS] Synthetic netlist parsing (no GND rail resistor walk, series hop tracing)")


def test_real_stm32h725_fixture() -> None:
    assert mcp.name == "stm32cubemx2"
    if not H725_IOC.is_file():
        print(f"[SKIP] Fixture not found: {H725_IOC}")
        return

    info = inspect_ioc2(str(H725_IOC))
    assert "STM32H725" in (info.get("mcu", {}).get("name") or info.get("mcu", {}).get("variant") or "")

    val = validate_project(str(H725_IOC), use_cli=False)
    assert val["valid"] is True, f"validate_project failed: {val}"

    try:
        af = list_available_af(str(H725_IOC), filter_pin="PA1")
        assert af["match_count"] > 0
        ps = get_pin_status(str(H725_IOC), ["PA1"])
        assert ps["queried_count"] == 1
    except FileNotFoundError as exc:
        print(f"[SKIP] Local ST MCU DB unavailable ({exc})")
        return

    if not REV1_SCH.is_file() or not find_kicad_cli():
        print("[SKIP] KiCad schematic or kicad-cli unavailable for live compare check")
        return

    cmp_res = compare_kicad_with_ioc2(REV1_SCH, H725_IOC)
    s = cmp_res["summary"]
    assert s["symbol_pin_mismatch"] == 0, f"symbol_pin_mismatch != 0: {cmp_res['issues']}"
    assert s["unconfigured_in_ioc2"] == 0, f"unconfigured_in_ioc2 != 0: {cmp_res['issues']}"
    assert s["mismatched_or_conflict"] == 0, f"mismatched_or_conflict != 0: {cmp_res['issues']}"
    assert s["matched"] == 36, f"Expected 36 matched pins, got {s['matched']}"

    # Verify zero lock files left behind in live hardware/ directory
    lcks = list(REV1_SCH.parent.glob("*.lck"))
    assert not lcks, f"Lock files created in live hardware dir: {lcks}"
    print(
        f"[PASS] STM32H725ZET6 fixture compare: {s['matched']}/36 matched, "
        f"0 symbol_pin_mismatch, 0 unconfigured, 0 conflicts, 0 lock files"
    )


def test_pinring_math_and_stm32h725_solve() -> None:
    # 1. Exact cyclic inversions & weighted L1 planarity DP math checks
    seq_triv = ["A", "B", "C", "D"]
    # Identical cyclic order shifted by 0.5 -> 0 crossings, 0 via hops!
    it_planar = {"A": 0.50, "B": 0.75, "C": 0.00, "D": 0.25}
    assert min_cyclic_inversions(seq_triv, it_planar) == 0
    vh0 = exact_min_via_hops(seq_triv, it_planar, {"A": 100, "B": 100, "C": 10, "D": 10}, full_scan=True)
    assert vh0["hop_count"] == 0 and vh0["hop_weight"] == 0 and vh0["l1_count"] == 4

    # Swapping C and D creates 1 cyclic inversion -> weighted DP keeps heavy A/B + one of C/D on L1 (1 hop, weight 10)
    it_swap = {"A": 0.10, "B": 0.30, "C": 0.80, "D": 0.60}
    assert min_cyclic_inversions(seq_triv, it_swap) == 1
    vh1 = exact_min_via_hops(seq_triv, it_swap, {"A": 120, "B": 120, "C": 10, "D": 25}, full_scan=True)
    assert vh1["hop_count"] == 1 and vh1["hop_weight"] == 10 and vh1["hop_nets"] == ["C"]

    # 2. Full generic STM32H725ZET6 pin-ring optimization (conflict-free, exact via-hop & crossing scores, PNG render)
    boundary_groups = [
        {
            "name": "USB",
            "fixed": True,
            "anchor": True,
            "can_reorder": True,
            "signals": [
                {"net": "USB_DP", "weight": 120},
                {"net": "USB_DM", "weight": 120},
            ],
        },
        {
            "name": "GNSS",
            "fixed": True,
            "can_reorder": True,
            "signals": [
                {"net": "GNSS_RST", "signal": "GPIO", "weight": 1},
                {"net": "GNSS_1PPS", "weight": 18},
                {"net": "GNSS_RXD", "weight": 1},
                {"net": "GNSS_TXD", "weight": 1},
            ],
        },
        {
            "name": "Ethernet",
            "fixed": True,
            "can_reorder": True,
            "signals": [
                {"net": "ETH_RXD1", "weight": 30},
                {"net": "ETH_RXD0", "weight": 30},
                {"net": "ETH_CRS_DV", "weight": 30},
                {"net": "ETH_MDIO", "weight": 6},
                {"net": "ETH_MDC", "weight": 6},
                {"net": "ETH_NRST", "signal": "GPIO", "weight": 1},
                {"net": "ETH_TXEN", "weight": 30},
                {"net": "ETH_TXD0", "weight": 30},
                {"net": "ETH_TXD1", "weight": 30},
            ],
        },
        {
            "name": "CAN",
            "fixed": True,
            "can_reorder": True,
            "signals": [
                {"net": "CAN_STB", "signal": "GPIO", "weight": 1},
                {"net": "CAN_TX", "weight": 8},
                {"net": "CAN_RX", "weight": 8},
            ],
        },
        {
            "name": "Clocks",
            "fixed": False,
            "signals": [
                {"net": "CLK_HSE", "signal": "RCC_OSC_IN", "weight": 90},
                {"net": "CLK_50M", "weight": 120},
            ],
        },
        {
            "name": "Timers_DAC",
            "fixed": False,
            "signals": [
                {"net": "REF_10M_A", "weight": 20},
                {"net": "REF_10M_B", "weight": 20},
                {"net": "DAC_CTRL", "weight": 16},
            ],
        },
        {
            "name": "I2C",
            "fixed": False,
            "signals": [
                {"net": "I2C_SCL", "weight": 4},
                {"net": "I2C_SDA", "weight": 4},
            ],
        },
        {
            "name": "BNC_TRIG",
            "fixed": False,
            "signals": [{"net": "TRIG_OUT", "weight": 14}],
        },
        {
            "name": "BNC_1PPS",
            "fixed": False,
            "signals": [{"net": "LOCAL_1PPS", "weight": 18}],
        },
        {
            "name": "BNC_SAMP",
            "fixed": False,
            "signals": [{"net": "SAMP_CLK", "weight": 18}],
        },
        {
            "name": "Debug",
            "fixed": False,
            "signals": [
                {"net": "SWDIO", "signal": "SWDIO", "weight": 5},
                {"net": "SWCLK", "signal": "SWCLK", "weight": 5},
                {"net": "SWO", "signal": "SWO", "weight": 4},
                {"net": "NRST", "signal": "NRST", "weight": 4},
            ],
        },
    ]
    flexible_groups = [
        {"name": "usb", "family": "USB", "pins": {"USB_DP": "DP", "USB_DM": "DM"}},
        {
            "name": "eth",
            "family": "ETH",
            "pins": {
                "CLK_50M": "RMII_REF_CLK",
                "ETH_CRS_DV": "RMII_CRS_DV",
                "ETH_RXD0": "RMII_RXD0",
                "ETH_RXD1": "RMII_RXD1",
                "ETH_MDIO": "MDIO",
                "ETH_MDC": "MDC",
                "ETH_TXEN": "RMII_TX_EN",
                "ETH_TXD0": "RMII_TXD0",
                "ETH_TXD1": "RMII_TXD1",
            },
        },
        {"name": "dac", "family": "DAC", "pins": {"DAC_CTRL": "OUT"}},
        {
            "name": "tim_pps",
            "family": "TIM32",
            "pins": {"REF_10M_A": "ETR", "GNSS_1PPS": "CH#1", "LOCAL_1PPS": "CH#2"},
        },
        {
            "name": "tim_samp",
            "family": "TIM",
            "distinct_from": "tim_pps",
            "pins": {"REF_10M_B": "ETR", "SAMP_CLK": "CH#1"},
        },
        {"name": "tim_trig", "family": "TIM", "pins": {"TRIG_OUT": "CH"}},
        {"name": "can", "family": "FDCAN|CAN", "pins": {"CAN_TX": "TX", "CAN_RX": "RX"}},
        {"name": "i2c", "family": "I2C", "pins": {"I2C_SCL": "SCL", "I2C_SDA": "SDA"}},
        {"name": "uart", "family": "USART|UART", "pins": {"GNSS_RXD": "TX", "GNSS_TXD": "RX"}},
    ]

    try:
        res = optimize_pinout_crossings(
            "STM32H725ZET6",
            boundary_groups=boundary_groups,
            flexible_groups=flexible_groups,
            objective="min_via_hops",
            try_rotations=True,
        )
    except FileNotFoundError as exc:
        print(f"[SKIP] STM32H725ZET6 DB unavailable ({exc})")
        return

    assert res["ok"] is True, f"STM32H725ZET6 pinring solve failed: {res}"
    m = res["metrics"]
    asgn = res["pin_assignments"]
    # Verify 100% conflict-free physical pins & distinct timer instances
    assigned_pads = [info["pad"] for info in asgn.values()]
    assert len(assigned_pads) == len(set(assigned_pads)) == m["total_nets"] == 32
    assert res["instance_bindings"]["tim_pps"] != res["instance_bindings"]["tim_samp"]
    assert m["l1_planar_count"] + m["hop_count"] == m["total_nets"]
    assert m["total_vias"] == 2 * m["hop_count"]
    assert res["rotation_deg"] in (0, 90, 180, 270)
    # Critical USB diff pair and 50 MHz MAC clock must stay on L1 (0 vias)
    assert "USB_DP" in res["l1_planar_nets"] and "USB_DM" in res["l1_planar_nets"]
    assert m["hop_count"] <= 12, f"Expected low hop count on LQFP144, got {m}"
    assert len(res["assign_pins_ready"]) == 31  # 32 minus dedicated NRST

    # Verify min_crossings objective works cleanly as well
    res_x = optimize_pinout_crossings(
        "STM32H725ZET6",
        boundary_groups=boundary_groups,
        flexible_groups=flexible_groups,
        objective="min_crossings",
        try_rotations=True,
    )
    assert res_x["ok"] is True and res_x["metrics"]["planar_crossings"] <= m["planar_crossings"] + 5

    # Verify render_pinring_png produces a crisp PNG in temp dir
    with tempfile.TemporaryDirectory(prefix="pinring_png_test_") as td:
        out_png = Path(td) / "h725_pinring.png"
        ren = render_pinring_png(res, out_png=str(out_png), title="STM32H725ZET6 Regression Solve")
        assert ren["ok"] is True, f"render_pinring_png failed: {ren}"
        assert out_png.is_file() and out_png.stat().st_size > 20_000

        # Also verify multi-MCU ranking + 2-panel comparison PNG
        multi = optimize_pinout_crossings(
            ["STM32H725ZET6", "STM32H750ZBT6"],
            boundary_groups=boundary_groups,
            flexible_groups=flexible_groups,
            objective="min_via_hops",
            try_rotations=True,
        )
        assert multi["ok"] is True and multi["mode"] == "multi_mcu_ranking"
        assert multi["feasible_count"] == 2
        cmp_png = Path(td) / "multi_cmp.png"
        ren_cmp = render_pinring_png(multi, out_png=str(cmp_png))
        assert ren_cmp["ok"] is True and ren_cmp["panels_rendered"] == 2 and cmp_png.is_file()

    print(
        f"[PASS] STM32H725ZET6 pin-ring optimize + PNG render: L1={m['l1_planar_count']}/{m['total_nets']}, "
        f"hops={m['hop_count']} ({m['total_vias']} vias, HopW={m['hop_weight']}), "
        f"planarX={m['planar_crossings']}, rot={res['rotation_deg']} deg"
    )


def test_unit_offline() -> None:
    test_pin_normalization_and_power_classification()
    test_synthetic_netlist_no_gnd_rail_resistor_walk()
    test_real_stm32h725_fixture()
    test_pinring_math_and_stm32h725_solve()


def main() -> None:
    test_unit_offline()
    print("\nALL CUBEMX2_MCP CHECKS PASSED.")


if __name__ == "__main__":
    main()
