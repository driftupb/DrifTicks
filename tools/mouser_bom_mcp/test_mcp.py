"""End-to-end and unit verification for tools/mouser_bom_mcp.

Run from repo root:
    python -m tools.mouser_bom_mcp.test_mcp
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

from .alternatives import check_constraints, is_same_device_category
from .core import REPO_ROOT, default_cache_path, discover_api_key, redact_secrets
from .mouser_api import to_compact_part
from .server import (
    cache_status,
    check_bom_stock,
    consolidate_bom,
    find_alternatives,
    get_part,
    key_status,
    search_parts,
)

SAMPLE_MPNS = (
    "MAX-M10M-20B",
    "STM32F407VGT6",
    "GRM188R6YA225KA12D",
)


def _assert_no_key_leak(payload: object, secret: str, label: str) -> None:
    dumped = json.dumps(payload, default=str)
    if secret and secret in dumped:
        raise AssertionError(f"SECURITY FAILURE: API key leaked in {label}!")


def test_unit_offline() -> None:
    # 1. Cache path must be outside git repo
    cpath = default_cache_path().resolve()
    try:
        cpath.relative_to(REPO_ROOT.resolve())
        raise AssertionError(f"Cache path {cpath} must be outside git repo {REPO_ROOT}!")
    except ValueError:
        pass  # Good: outside repo

    # 2. Secret redaction
    fake_secret = "FAKE-MOUSER-KEY-987654321"
    redacted = redact_secrets(f"Error calling ?apiKey={fake_secret}", api_key=fake_secret)
    assert fake_secret not in redacted and "[REDACTED]" in redacted

    # 3. Package constraints (min_smd_package + exclude_packages)
    small_cap = {"package": "0402", "description": "MLCC 2.2uF 0402 X5R", "rohs": "RoHS Compliant"}
    ok_cap = {"package": "0603", "description": "MLCC 2.2uF 0603 X5R", "rohs": "RoHS Compliant"}
    bga_mcu = {"package": "UFBGA-100", "description": "MCU UFBGA-100", "rohs": "RoHS Compliant"}
    lqfp_mcu = {"package": "LQFP-100", "description": "MCU LQFP-100", "rohs": "RoHS Compliant"}

    assert check_constraints(small_cap, {"min_smd_package": "0603"})[0] is False
    assert check_constraints(ok_cap, {"min_smd_package": "0603"})[0] is True
    assert check_constraints(bga_mcu, {"exclude_packages": ["BGA", "LGA"]})[0] is False
    assert check_constraints(lqfp_mcu, {"exclude_packages": ["BGA", "LGA"]})[0] is True

    # 4. Category / device-family filter (ESD diode must NEVER match digital transistors in SOT-723)
    esd_diode = {"category": "ESD Protection Diodes / TVS Diodes", "description": "SOT-723 ZENER ESD"}
    digital_bjt = {"category": "Bipolar Transistors - Pre-Biased", "description": "Digital Transistors SOT-723"}
    other_esd = {"category": "ESD Suppressors / TVS Diodes", "description": "SOT-723 5V ESD"}
    assert is_same_device_category(esd_diode, digital_bjt) is False
    assert is_same_device_category(esd_diode, other_esd) is True

    # 5. Flattened unit_price / currency from price_breaks[0]
    compact = to_compact_part(
        {
            "found": True,
            "mfr_pn": "ESD7L5.0DT5G",
            "mouser_pn": "863-ESD7L5.0DT5G",
            "price_breaks": [{"qty": 1, "unit_price": "8.24", "currency": "RON"}],
        }
    )
    assert compact["unit_price"] == "8.24"
    assert compact["currency"] == "RON"
    assert compact["unit_price_qty"] == 1
    print("[PASS] Offline unit checks (cache outside git, redaction, package & category filters, unit_price)")


def test_live_end_to_end() -> None:
    secret, _ = discover_api_key()

    ks = key_status()
    _assert_no_key_leak(ks, secret, "key_status")
    assert ks["ok"] is True
    assert ks["status"] in ("configured", "missing")
    print(f"[PASS] key_status(): status={ks['status']}, source={ks['source']}")

    if ks["status"] != "configured":
        print("[SKIP] Live Mouser API tests skipped because MOUSER_API_KEY is not configured.")
        return

    # 1. get_part for all 3 real sample MPNs
    for mpn in SAMPLE_MPNS:
        res = get_part(mpn, fresh=False)
        _assert_no_key_leak(res, secret, f"get_part({mpn})")
        assert res["ok"] is True and res["found"] is True, f"get_part failed for {mpn}: {res}"
        assert "ProductAttributes" not in res, "Raw API payload leaked!"
        print(
            f"[PASS] get_part({mpn}): mouser_pn={res['mouser_pn']}, "
            f"stock={res['stock']}, pkg={res['package']}, breaks={len(res['price_breaks'])}, "
            f"cached={res.get('cached', False)}"
        )

    # Confirm second call hits cache
    res_cached = get_part(SAMPLE_MPNS[0], fresh=False)
    assert res_cached.get("cached") is True, "Expected cache hit on second get_part call!"
    print(f"[PASS] get_part({SAMPLE_MPNS[0]}) warm cache hit verified")

    # 2. search_parts (keyword search with in_stock_only)
    sr = search_parts("2.2uF 0603 X5R MLCC", max_results=5, in_stock_only=True)
    _assert_no_key_leak(sr, secret, "search_parts")
    assert sr["ok"] is True and sr["returned"] >= 1, f"search_parts failed: {sr}"
    assert all(p["stock"] > 0 for p in sr["parts"]), "in_stock_only returned 0-stock part"
    print(f"[PASS] search_parts('2.2uF 0603 X5R MLCC'): returned={sr['returned']} (mode={sr['search_mode']})")

    # 3. find_alternatives on 0603 2.2uF MLCC with >=0603 and no BGA/LGA constraints
    alt = find_alternatives(
        "GRM188R6YA225KA12D",
        min_stock=100,
        max_results=5,
        constraints={"min_smd_package": "0603", "exclude_packages": ["BGA", "LGA"]},
    )
    _assert_no_key_leak(alt, secret, "find_alternatives")
    assert alt["ok"] is True and alt["returned"] >= 1, f"find_alternatives failed: {alt}"
    for cand in alt["alternatives"]:
        assert cand["stock"] >= 100
        assert not cand["lifecycle_problem"]
        assert "0402" not in cand.get("package", "")
    print(
        f"[PASS] find_alternatives(GRM188R6YA225KA12D): query='{alt['search_query']}', "
        f"returned={alt['returned']}, top={alt['alternatives'][0]['mpn']} (stock={alt['alternatives'][0]['stock']}, "
        f"unit_price={alt['alternatives'][0]['unit_price']} {alt['alternatives'][0]['currency']})"
    )

    # 3b. Regression test: ESD7L5.0DT5G must only match ESD/TVS diodes (never SOT-723 transistors) and flatten unit_price
    esd_alt = find_alternatives("ESD7L5.0DT5G", min_stock=100, max_results=5)
    _assert_no_key_leak(esd_alt, secret, "find_alternatives(ESD7L5.0DT5G)")
    assert esd_alt["ok"] is True and esd_alt["returned"] >= 1, f"ESD alternatives failed: {esd_alt}"
    for cand in esd_alt["alternatives"]:
        cat_l = (cand.get("category") or "").casefold()
        assert "transistor" not in cat_l, f"Transistor leaked into ESD alternatives: {cand}"
        assert any(tok in cat_l for tok in ("esd", "tvs", "transient", "varistor")), f"Unexpected ESD category: {cand}"
        if cand.get("price_breaks"):
            assert cand.get("unit_price") is not None, f"unit_price not flattened: {cand}"
            assert cand.get("currency") is not None, f"currency not flattened: {cand}"
    print(
        f"[PASS] find_alternatives(ESD7L5.0DT5G): query='{esd_alt['search_query']}', "
        f"returned={esd_alt['returned']}, top={esd_alt['alternatives'][0]['mpn']} "
        f"({esd_alt['alternatives'][0]['category']}, unit_price={esd_alt['alternatives'][0]['unit_price']} "
        f"{esd_alt['alternatives'][0]['currency']})"
    )

    # 4. check_bom_stock & consolidate_bom on temp CSV + KiCad XML BOMs
    with tempfile.TemporaryDirectory(prefix="mouser_mcp_test_") as tmp:
        tmp_dir = Path(tmp)
        csv_bom = tmp_dir / "board_a.csv"
        csv_bom.write_text(
            "Reference,Qty,Value,Footprint,MPN\n"
            "U1,1,MAX-M10M-20B,u-blox:MAX-M10M,MAX-M10M-20B\n"
            "U2,1,STM32F407VGT6,Package_QFP:LQFP-100,STM32F407VGT6\n"
            "C1 C2 C3 C4,4,2.2uF,Capacitor_SMD:C_0603_1608Metric,GRM188R6YA225KA12D\n"
            "J1,1,USB-C,,\n",
            encoding="utf-8",
        )
        xml_bom = tmp_dir / "board_b.xml"
        xml_bom.write_text(
            """<?xml version="1.0" encoding="UTF-8"?>
<export version="E">
  <components>
    <comp ref="C10">
      <value>2.2uF</value>
      <footprint>Capacitor_SMD:C_0603_1608Metric</footprint>
      <property name="MPN" value="GRM188R6YA225KA12D"/>
    </comp>
    <comp ref="U5">
      <value>STM32F407VGT6</value>
      <footprint>Package_QFP:LQFP-100</footprint>
      <property name="MPN" value="STM32F407VGT6"/>
    </comp>
  </components>
</export>
""",
            encoding="utf-8",
        )

        chk = check_bom_stock(str(csv_bom), qty_builds=5, attrition=10)
        _assert_no_key_leak(chk, secret, "check_bom_stock")
        assert chk["ok"] is True
        assert chk["unique_mpns"] == 3
        assert chk["issue_counts"]["missing_mpn"] == 1
        print(
            f"[PASS] check_bom_stock(qty_builds=5, attrition=10%): unique_mpns={chk['unique_mpns']}, "
            f"issues={chk['issue_counts']}, totals={chk['totals_text']}"
        )

        out_csv = tmp_dir / "consolidated.csv"
        cons = consolidate_bom([str(csv_bom), str(xml_bom)], output_csv=str(out_csv), attrition=10, rounding=True)
        _assert_no_key_leak(cons, secret, "consolidate_bom")
        assert cons["ok"] is True
        assert cons["unique_mpns"] == 3
        assert out_csv.exists() and out_csv.stat().st_size > 0
        # C1..C4 (4) + C10 (1) = raw 5
        cap_line = next(l for l in cons["lines"] if l["mpn"] == "GRM188R6YA225KA12D")
        assert cap_line["raw_qty"] == 5
        print(
            f"[PASS] consolidate_bom(CSV + KiCad XML): unique_mpns={cons['unique_mpns']}, "
            f"totals_by_currency={cons['totals_by_currency']}, csv_bytes={out_csv.stat().st_size}"
        )

    # 5. cache_status()
    cs = cache_status()
    _assert_no_key_leak(cs, secret, "cache_status")
    assert cs["ok"] is True and cs["exists"] is True and cs["total_records"] >= 3
    print(
        f"[PASS] cache_status(): records={cs['total_records']} (fresh={cs['fresh_records']}), "
        f"path={cs['cache_path']}, calls_today={cs['rate_limit']['calls_today_utc']}/{cs['rate_limit']['daily_utc_limit']}"
    )


def main() -> None:
    test_unit_offline()
    test_live_end_to_end()
    print("\nALL CHECKS PASSED.")


if __name__ == "__main__":
    main()
