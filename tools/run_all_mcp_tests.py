"""Unified fast offline test runner across tools/kicad_common and all 6 MCP servers.

Strictly read-only on repository hardware/software/docs fixtures; makes zero external
network calls and never reads, prints, or logs MOUSER_API_KEY.

Run from repo root:
    python tools/run_all_mcp_tests.py
"""

from __future__ import annotations

import sys
import tempfile
import time
import traceback
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _test_kicad_common() -> None:
    from tools.kicad_common.kicad_env import find_kicad_cli, stage_kicad_project
    from tools.kicad_common.sexp import (
        children,
        dump,
        extract_top_level_blocks,
        find_child,
        get_val,
        parse,
        parse_all_unquoted,
        parse_unquoted,
        quoted,
        value,
        walk,
    )

    sample = '(kicad_symbol_lib (version 20231120) (symbol "R_1" (property "Value" "10k \\"hi\\"")))'
    tree_q = parse(sample)
    assert tree_q[0] == "kicad_symbol_lib"
    sym = children(tree_q, "symbol")[0]
    assert value(sym[1]) == "R_1"
    prop = children(sym, "property")[0]
    assert value(prop[2]) == '10k "hi"'
    assert quoted("10k") == '"10k"'
    assert parse(dump(tree_q)) == tree_q
    assert sum(1 for _ in walk(tree_q)) >= 4

    tree_u = parse_unquoted(sample)
    assert get_val(tree_u, "version") == "20231120"
    assert find_child(tree_u, "symbol")[1] == "R_1"

    multi = parse_all_unquoted('(a "1") (b "2")')
    assert multi == [["a", "1"], ["b", "2"]]

    blocks = extract_top_level_blocks(
        '(kicad_pcb (version 1) (general (thickness 1.6)) (footprint "U1") (net 1 "GND"))',
        "kicad_pcb",
        {"version", "general", "net"},
        stop_tags={"footprint"},
    )
    assert [b[0] for b in blocks] == ["version", "general"]

    # Verify stage_kicad_project rewrites ${KIPRJMOD} and cleans up on exit
    with tempfile.TemporaryDirectory(prefix="kc_stage_test_") as td:
        src_dir = Path(td) / "proj"
        src_dir.mkdir()
        sch = src_dir / "main.kicad_sch"
        sch.write_text("(kicad_sch)", encoding="utf-8")
        (src_dir / "main.kicad_pro").write_text("{}", encoding="utf-8")
        (src_dir / "sym-lib-table").write_text(
            '(sym_lib_table (lib (name "P")(uri "${KIPRJMOD}/../lib.kicad_sym")))',
            encoding="utf-8",
        )
        with stage_kicad_project(sch) as (staged_sch, stage_dir):
            assert staged_sch.is_file()
            assert (stage_dir / "main.kicad_pro").is_file()
            tbl = (stage_dir / "sym-lib-table").read_text(encoding="utf-8")
            assert "${KIPRJMOD}" not in tbl
            assert src_dir.resolve().as_posix() in tbl
            saved_stage_dir = stage_dir
        assert not saved_stage_dir.exists(), "stage_dir was not cleaned up!"

    _ = find_kicad_cli()
    print("[PASS] kicad_common (sexp round-trip, unquoted, block extract, TEMP staging)")


def _test_mouser_bom_offline() -> None:
    from tools.mouser_bom_mcp.bom_tools import load_bom_rows
    from tools.mouser_bom_mcp.server import mcp
    from tools.mouser_bom_mcp.test_mcp import test_unit_offline

    assert mcp.name == "mouser_bom"
    test_unit_offline()

    # Also verify shared S-expression `.net` BOM parsing offline
    with tempfile.TemporaryDirectory(prefix="mouser_net_test_") as td:
        net = Path(td) / "sample.net"
        net.write_text(
            '(export (version "E") (components '
            '(comp (ref "R1") (value "10k") (footprint "R_0603") (property (name "MPN") (value "RC0603FR-0710KL")))'
            '(comp (ref "R2") (value "DNP") (footprint "R_0603") (property (name "DNP") (value "1")))'
            "))",
            encoding="utf-8",
        )
        rows = load_bom_rows(net)
        assert len(rows) == 2
        assert rows[0]["mpn"] == "RC0603FR-0710KL" and rows[0]["included"] is True
        assert rows[1]["included"] is False
    print("[PASS] mouser_bom_mcp offline `.net` BOM parsing")


def _test_cubemx2() -> None:
    from tools.cubemx2_mcp.test_mcp import test_unit_offline

    test_unit_offline()


def _test_datasheet_pdf() -> None:
    from tools.datasheet_pdf_mcp.test_mcp import test_unit_offline

    test_unit_offline()


def _test_kicad_pcb() -> None:
    from tools.kicad_pcb_mcp.test_mcp import test_unit_offline

    test_unit_offline()


def _test_kicad_pcb_author() -> None:
    from tools.kicad_pcb_author_mcp.test_mcp import test_unit_offline

    test_unit_offline()


def _test_kicad_sch_lib() -> None:
    from tools.kicad_sch_lib_mcp.test_mcp import test_unit_offline

    test_unit_offline()


def _test_kicad_sch_author() -> None:
    from tools.kicad_sch_author_mcp.test_mcp import test_unit_offline

    test_unit_offline()


def _test_kicad_sch_edit() -> None:
    from tools.kicad_sch_edit_mcp.test_mcp import test_unit_offline

    test_unit_offline()


def _test_qspice() -> None:
    from tools.qspice_mcp.test_mcp import test_unit_offline

    test_unit_offline()


SUITES = [
    ("kicad_common", _test_kicad_common),
    ("cubemx2_mcp", _test_cubemx2),
    ("datasheet_pdf_mcp", _test_datasheet_pdf),
    ("kicad_pcb_mcp", _test_kicad_pcb),
    ("kicad_pcb_author_mcp", _test_kicad_pcb_author),
    ("kicad_sch_lib_mcp", _test_kicad_sch_lib),
    ("kicad_sch_author_mcp", _test_kicad_sch_author),
    ("kicad_sch_edit_mcp", _test_kicad_sch_edit),
    ("mouser_bom_mcp (offline)", _test_mouser_bom_offline),
    ("qspice_mcp", _test_qspice),
]


def main() -> int:
    results: list[tuple[str, bool, float, str]] = []
    t_all = time.perf_counter()

    for name, fn in SUITES:
        print(f"\n=== Running {name} ===")
        t0 = time.perf_counter()
        try:
            fn()
            dt = time.perf_counter() - t0
            results.append((name, True, dt, ""))
        except Exception as exc:
            dt = time.perf_counter() - t0
            traceback.print_exc()
            results.append((name, False, dt, str(exc)))

    # Post-run safety check: zero KiCad lock files anywhere under hardware/
    hw_dir = REPO_ROOT / "hardware"
    lck_files = list(hw_dir.rglob("*.lck")) if hw_dir.is_dir() else []

    total_dt = time.perf_counter() - t_all
    print("\n" + "=" * 68)
    print(f"{'SUITE':<28} {'STATUS':<10} {'TIME':>8}")
    print("-" * 68)
    failed = 0
    for name, ok, dt, err in results:
        status = "PASS" if ok else "FAIL"
        if not ok:
            failed += 1
        print(f"{name:<28} {status:<10} {dt:>7.2f}s")
        if err:
            print(f"    Error: {err}")
    print("-" * 68)
    print(f"Total: {len(results) - failed}/{len(results)} suites passed in {total_dt:.2f}s")
    print(f"Hardware lock-file check: {len(lck_files)} .lck files under hardware/")
    if lck_files:
        for lf in lck_files:
            print(f"  LOCK FILE FOUND: {lf}")
        failed += 1
    print("=" * 68)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
