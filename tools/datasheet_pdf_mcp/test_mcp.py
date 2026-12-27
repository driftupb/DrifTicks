"""Fast offline unit & smoke tests for tools/datasheet_pdf_mcp.

Generates a synthetic multi-page PDF in a temp directory via PyMuPDF (`fitz`) so
all checks run offline in <1 s without touching any repository files.

Run from repo root:
    python -m tools.datasheet_pdf_mcp.test_mcp
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import fitz  # PyMuPDF

from tools.datasheet_pdf_mcp.pdf_engine import parse_page_spec
from tools.datasheet_pdf_mcp.server import (
    list_datasheets,
    mcp,
    pdf_extract_pages,
    pdf_extract_tables,
    pdf_render_page,
    pdf_search,
    pdf_toc,
)


def _create_synthetic_datasheet(pdf_path: Path) -> None:
    doc = fitz.open()
    doc.set_metadata({"title": "Synthetic Voltage Regulator Datasheet"})

    # Page 1: Title + features with ligature text
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 80), "SYNTH-LDO33 Ultra-Low-Noise LDO Regulator", fontsize=16)
    p1.insert_text(
        (72, 120),
        "Features: 3.3V fixed output, 500 mA output current, efficient thermal shutdown.",
        fontsize=11,
    )
    p1.insert_text((72, 145), "Input supply range: 3.6 V to 12.0 V. Package: SOT-23-5.", fontsize=11)

    # Page 2: Pinout table with explicit grid lines
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 60), "2. Pin Configuration and Functions", fontsize=14)
    x0, y0, col_ws, row_h = 72, 90, [60, 100, 260], 24
    rows = [
        ["Pin", "Name", "Function"],
        ["1", "VIN", "Unregulated input supply voltage"],
        ["2", "GND", "Ground reference"],
        ["3", "EN", "Active-high enable input"],
        ["4", "VOUT", "Regulated 3.3V output"],
    ]
    shape = p2.new_shape()
    total_w = sum(col_ws)
    total_h = row_h * len(rows)
    for r_idx in range(len(rows) + 1):
        y = y0 + r_idx * row_h
        shape.draw_line((x0, y), (x0 + total_w, y))
    cx = x0
    for w in [0, *col_ws]:
        cx += w
        shape.draw_line((cx, y0), (cx, y0 + total_h))
    shape.finish(color=(0, 0, 0), width=0.8)
    shape.commit()

    for r_idx, row in enumerate(rows):
        cx = x0
        for c_idx, cell in enumerate(row):
            p2.insert_text((cx + 6, y0 + r_idx * row_h + 16), cell, fontsize=10)
            cx += col_ws[c_idx]

    # Page 3: Electrical characteristics
    p3 = doc.new_page(width=595, height=842)
    p3.insert_text((72, 80), "3. Electrical Characteristics", fontsize=14)
    p3.insert_text((72, 115), "Dropout voltage: 120 mV typical at 500 mA load.", fontsize=11)
    p3.insert_text((72, 140), "PSRR: 72 dB at 1 kHz; output noise 15 uVrms.", fontsize=11)

    doc.set_toc(
        [
            [1, "1. Overview", 1],
            [1, "2. Pin Configuration", 2],
            [1, "3. Electrical Characteristics", 3],
        ]
    )
    doc.save(str(pdf_path))
    doc.close()


def test_unit_offline() -> None:
    assert mcp.name == "datasheet_pdf"

    # 1. parse_page_spec edge cases
    assert parse_page_spec("1,3-4,2", 5) == [1, 3, 4, 2]
    assert parse_page_spec([2, 2, 1], 5) == [2, 1]
    assert parse_page_spec(3, 5) == [3]
    for bad in ("0", "6", "4-2", "", "abc"):
        try:
            parse_page_spec(bad, 5)
            raise AssertionError(f"Expected ValueError for page spec {bad!r}")
        except ValueError:
            pass

    with tempfile.TemporaryDirectory(prefix="datasheet_mcp_test_") as td:
        tmp_dir = Path(td)
        pdf_path = tmp_dir / "synth_ldo.pdf"
        _create_synthetic_datasheet(pdf_path)

        # 2. list_datasheets
        listed = list_datasheets(directory=str(tmp_dir))
        assert listed["count"] == 1
        assert listed["files"][0]["filename"] == "synth_ldo.pdf"
        assert listed["files"][0]["page_count"] == 3

        # 3. pdf_toc
        toc = pdf_toc(str(pdf_path))
        assert toc["page_count"] == 3
        assert toc["toc_count"] == 3
        assert toc["toc"][1]["title"] == "2. Pin Configuration"
        assert toc["toc"][1]["page"] == 2

        # 4. pdf_search (keyword + regex + max_hits)
        sr_kw = pdf_search(str(pdf_path), "3.3V")
        assert sr_kw["hit_count"] >= 2
        sr_rx = pdf_search(str(pdf_path), r"\d+\s*mV", regex=True, max_hits=1)
        assert sr_rx["hit_count"] == 1
        assert sr_rx["hits"][0]["page"] == 3

        # 5. pdf_extract_pages (multi-page + truncation notice)
        ext = pdf_extract_pages(str(pdf_path), "1,3", max_chars=5000)
        assert ext["requested_pages"] == [1, 3]
        assert len(ext["pages"]) == 2
        assert "SYNTH-LDO33" in ext["pages"][0]["text"]
        assert "PSRR" in ext["pages"][1]["text"]

        ext_trunc = pdf_extract_pages(str(pdf_path), "1-3", max_chars=120)
        assert ext_trunc["truncated"] is True
        assert "truncation_notice" in ext_trunc

        # 6. pdf_extract_tables
        tbl = pdf_extract_tables(str(pdf_path), page=2)
        assert tbl["table_count"] >= 1, f"Expected table on page 2: {tbl}"
        headers = tbl["tables"][0]["headers"]
        assert "Pin" in headers and "Name" in headers

        # 7. pdf_render_page (full page + normalized crop)
        out_full = tmp_dir / "page1.png"
        r1 = pdf_render_page(str(pdf_path), page=1, dpi=96, out_png=str(out_full))
        assert out_full.is_file() and r1["width_px"] > 100 and r1["height_px"] > 100

        out_crop = tmp_dir / "page2_crop.png"
        r2 = pdf_render_page(
            str(pdf_path),
            page=2,
            dpi=96,
            crop_bbox=[0.0, 0.0, 0.5, 0.5],
            out_png=str(out_crop),
        )
        assert out_crop.is_file()
        assert r2["width_px"] < r1["width_px"] and r2["height_px"] < r1["height_px"]

    print("[PASS] datasheet_pdf_mcp offline unit & synthetic PDF checks (list, toc, search, extract, tables, render)")


def main() -> None:
    test_unit_offline()
    print("\nALL DATASHEET_PDF_MCP CHECKS PASSED.")


if __name__ == "__main__":
    main()
