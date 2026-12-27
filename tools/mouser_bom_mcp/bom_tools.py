"""BOM parsing (CSV / KiCad XML / KiCad .net), stock/lifecycle checking, and multi-BOM consolidation."""

from __future__ import annotations

import csv
from decimal import Decimal
import io
from pathlib import Path
import re
from typing import Any
import xml.etree.ElementTree as ET

from tools.kicad_common.sexp import parse_all_unquoted as _parse_sexp_tokens

from .core import (
    Workspace,
    atomic_write_text,
    clean,
    csv_text,
    integer,
    lifecycle_problem,
    load_cache,
    new_row,
    norm,
    order_quantities,
    read_csv_rows,
    required_quantity,
    totals_text,
    unit_price,
)
from .mouser_api import make_client

# Flexible CSV column aliases for KiCad / JLCPCB / generic BOM CSVs
_REF_COLS = ("reference", "references", "designator", "designators", "ref", "refdes", "part reference")
_QTY_COLS = ("qty", "quantity", "count")
_VAL_COLS = ("value", "val", "comment")
_FP_COLS = ("footprint", "package", "pcb footprint", "case")
_MPN_COLS = (
    "mpn",
    "mfr_pn",
    "manufacturer part number",
    "manufacturer_part_number",
    "mfr part number",
    "mfr part #",
    "part number",
    "partnumber",
    "manf#",
    "mouser_pn",
    "mouser pn",
)
_DNP_COLS = ("dnp", "exclude from bom", "do not populate", "nf", "no fit")


def _first_field(fields: dict[str, str], candidates: tuple[str, ...]) -> str:
    for col in candidates:
        if col in fields and clean(fields[col]):
            return clean(fields[col])
    return ""


def _read_flexible_csv(path: Path) -> list[dict[str, Any]]:
    """Fallback CSV parser supporting KiCad/generic BOM header variants."""
    try:
        content = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        content = path.read_text(encoding="cp1252")
    if not content.strip():
        raise ValueError(f"{path.name}: file is empty.")
    try:
        dialect = csv.Sniffer().sniff(content[:8192], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(content, newline=""), dialect)
    raw_headers = next(reader, None)
    if not raw_headers:
        raise ValueError(f"{path.name}: missing header row.")
    headers = [norm(h.lstrip("\ufeff")) for h in raw_headers]

    rows: list[dict[str, Any]] = []
    for cells in reader:
        if not any(c.strip() for c in cells):
            continue
        padded = list(cells) + [""] * max(0, len(headers) - len(cells))
        fields = {headers[i]: clean(padded[i]) for i in range(len(headers))}
        ref = _first_field(fields, _REF_COLS)
        val = _first_field(fields, _VAL_COLS)
        fp = _first_field(fields, _FP_COLS)
        mpn = _first_field(fields, _MPN_COLS)
        qty_raw = _first_field(fields, _QTY_COLS)
        if not qty_raw:
            # Infer qty from comma-separated designators if Qty column is omitted
            refs = [r for r in re.split(r"[,\s]+", ref) if r]
            qty_val = max(1, len(refs))
        else:
            qty_val = integer(qty_raw, "Qty", 1)
        dnp_val = _first_field(fields, _DNP_COLS).casefold()
        excluded = dnp_val not in ("", "0", "false", "no", "n")
        rows.append(
            new_row(
                reference=ref,
                qty=qty_val,
                value=val or mpn or ref,
                footprint=fp,
                mpn=mpn,
                included=not excluded,
                skip_reason="DNP / Exclude from BOM" if excluded else "",
            )
        )
    return rows


def _read_kicad_xml(path: Path) -> list[dict[str, Any]]:
    """Parse a KiCad XML BOM / netlist export (``<export><components><comp>...``)."""
    tree = ET.parse(path)
    root = tree.getroot()
    rows: list[dict[str, Any]] = []
    for comp in root.findall(".//components/comp"):
        ref = clean(comp.attrib.get("ref") or "")
        val = clean(comp.findtext("value") or "")
        fp = clean(comp.findtext("footprint") or "")
        mpn = ""
        excluded = False
        for prop in comp.findall(".//property") + comp.findall(".//fields/field"):
            name = norm(prop.attrib.get("name") or "")
            value = clean(prop.attrib.get("value") or prop.text or "")
            if name in _MPN_COLS and not mpn and value:
                mpn = value
            if name in _DNP_COLS and value.casefold() not in ("", "0", "false", "no", "n"):
                excluded = True
        if comp.find("property[@name='dnp']") is not None:
            dnp_el = comp.find("property[@name='dnp']")
            if dnp_el is not None and clean(dnp_el.attrib.get("value") or dnp_el.text or "").casefold() not in ("", "0", "false", "no"):
                excluded = True
        rows.append(
            new_row(
                reference=ref,
                qty=1,
                value=val or mpn or ref,
                footprint=fp,
                mpn=mpn,
                included=not excluded,
                skip_reason="DNP / Exclude from BOM" if excluded else "",
            )
        )
    if not rows:
        raise ValueError(f"{path.name}: no <comp> entries found in KiCad XML.")
    return rows


def _read_kicad_net(path: Path) -> list[dict[str, Any]]:
    """Parse a KiCad S-expression ``.net`` netlist for component BOM rows."""
    text = path.read_text(encoding="utf-8-sig")
    parsed = _parse_sexp_tokens(text)
    rows: list[dict[str, Any]] = []

    def walk_comps(node: Any) -> None:
        if not isinstance(node, list) or not node:
            return
        if node[0] == "comp":
            ref = val = fp = mpn = ""
            excluded = False
            for child in node[1:]:
                if not isinstance(child, list) or not child:
                    continue
                tag = child[0]
                if tag == "ref" and len(child) >= 2:
                    ref = clean(child[1])
                elif tag == "value" and len(child) >= 2:
                    val = clean(child[1])
                elif tag == "footprint" and len(child) >= 2:
                    fp = clean(child[1])
                elif tag == "property":
                    pname = pval = ""
                    for sub in child[1:]:
                        if isinstance(sub, list) and len(sub) >= 2:
                            if sub[0] == "name":
                                pname = norm(sub[1])
                            elif sub[0] == "value":
                                pval = clean(sub[1])
                    if pname in _MPN_COLS and not mpn and pval:
                        mpn = pval
                    if pname in _DNP_COLS and pval.casefold() not in ("", "0", "false", "no", "n"):
                        excluded = True
                elif tag == "fields":
                    for f in child[1:]:
                        if isinstance(f, list) and f and f[0] == "field":
                            fname = ""
                            fval = ""
                            for sub in f[1:]:
                                if isinstance(sub, list) and len(sub) >= 2 and sub[0] == "name":
                                    fname = norm(sub[1])
                                elif isinstance(sub, str):
                                    fval = clean(sub)
                            if fname in _MPN_COLS and not mpn and fval:
                                mpn = fval
                            if fname in _DNP_COLS and fval.casefold() not in ("", "0", "false", "no", "n"):
                                excluded = True
            rows.append(
                new_row(
                    reference=ref,
                    qty=1,
                    value=val or mpn or ref,
                    footprint=fp,
                    mpn=mpn,
                    included=not excluded,
                    skip_reason="DNP / Exclude from BOM" if excluded else "",
                )
            )
            return
        for child in node:
            if isinstance(child, list):
                walk_comps(child)

    for top in parsed:
        walk_comps(top)
    if not rows:
        raise ValueError(f"{path.name}: no (comp ...) entries found in KiCad netlist.")
    return rows


def load_bom_rows(path: str | Path) -> list[dict[str, Any]]:
    """Read a BOM from CSV, TSV, KiCad XML (`.xml`), or KiCad netlist (`.net`)."""
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"BOM file not found: {p}")
    ext = p.suffix.lower()
    if ext == ".xml":
        return _read_kicad_xml(p)
    if ext == ".net":
        return _read_kicad_net(p)
    try:
        return read_csv_rows(p)
    except ValueError:
        return _read_flexible_csv(p)


def _accumulate_currency_total(
    totals: dict[str, Decimal],
    priced_counts: dict[str, int],
    currency: str,
    amount: Decimal,
) -> None:
    if not currency:
        return
    totals[currency] = totals.get(currency, Decimal("0")) + amount
    priced_counts[currency] = priced_counts.get(currency, 0) + 1


def _format_currency_summary(
    totals: dict[str, Decimal],
    priced_counts: dict[str, int],
    qty_builds: int,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    builds = max(1, int(qty_builds))
    for cur in sorted(totals):
        total_amt = totals[cur]
        per_build = total_amt / Decimal(builds)
        out[cur] = {
            "total_order_cost": f"{total_amt:.2f}",
            "cost_per_build": f"{per_build:.4f}",
            "priced_lines": priced_counts.get(cur, 0),
        }
    return out


def check_bom_stock_impl(
    bom_path: str,
    qty_builds: int = 1,
    attrition: float = 0,
    rounding: bool = False,
    fresh: bool = False,
    cache=None,
) -> dict[str, Any]:
    """Check Mouser stock, lifecycle, MOQ/multiple, and missing MPNs for a BOM."""
    builds = max(1, int(qty_builds))
    p = Path(bom_path).expanduser().resolve()
    rows = load_bom_rows(p)

    included_rows = [r for r in rows if r.get("included", True)]
    excluded_rows = [r for r in rows if not r.get("included", True)]

    missing_mpns: list[dict[str, Any]] = []
    grouped: dict[str, dict[str, Any]] = {}

    for row in included_rows:
        mpn = clean(row.get("mpn") or "")
        if not mpn:
            missing_mpns.append(
                {
                    "reference": row.get("reference", ""),
                    "qty": row.get("qty", 1) * builds,
                    "value": row.get("value", ""),
                    "footprint": row.get("footprint", ""),
                }
            )
            continue
        grp = grouped.setdefault(
            mpn,
            {
                "mpn": mpn,
                "raw_qty_per_build": 0,
                "raw_qty_total": 0,
                "passive": False,
                "references": [],
                "values": [],
                "footprints": [],
            },
        )
        grp["raw_qty_per_build"] += int(row["qty"])
        grp["raw_qty_total"] += int(row["qty"]) * builds
        grp["passive"] = grp["passive"] or bool(row.get("passive"))
        if row.get("reference"):
            grp["references"].append(row["reference"])
        if row.get("value") and row["value"] not in grp["values"]:
            grp["values"].append(row["value"])
        if row.get("footprint") and row["footprint"] not in grp["footprints"]:
            grp["footprints"].append(row["footprint"])

    client, c = make_client(cache)
    requests_map = {mpn: grp["values"] for mpn, grp in grouped.items()}
    verify_stats = {"checked": 0, "calls": 0}
    if requests_map:
        verify_stats = client.verify(requests_map, force=fresh)

    flags: dict[str, list[dict[str, Any]]] = {
        "missing_mpn": missing_mpns,
        "not_found": [],
        "out_of_stock": [],
        "low_stock": [],
        "lifecycle_issue": [],
        "moq_or_multiple_issue": [],
    }
    lines: list[dict[str, Any]] = []
    totals_by_cur: dict[str, Decimal] = {}
    priced_counts: dict[str, int] = {}
    unpriced_mpns: list[str] = []

    for mpn in sorted(grouped, key=str.casefold):
        grp = grouped[mpn]
        entry = c.lookup(mpn)
        found = bool(entry and entry.get("found"))
        after_attr, order_qty = order_quantities(
            grp["raw_qty_total"],
            grp["passive"],
            attrition,
            rounding,
            entry if found else None,
        )

        line_flags: list[str] = []
        if not found:
            line_flags.append("not_found")
            flags["not_found"].append({"mpn": mpn, "required_qty": after_attr})
            unpriced_mpns.append(mpn)
            lines.append(
                {
                    "mpn": mpn,
                    "found": False,
                    "raw_qty": grp["raw_qty_total"],
                    "order_qty": order_qty,
                    "flags": line_flags,
                }
            )
            continue

        stock = int(entry.get("stock", 0))
        min_qty = int(entry.get("min_qty", 1))
        mult_qty = int(entry.get("mult_qty", 1))
        lc_bad = lifecycle_problem(entry)

        if stock <= 0:
            line_flags.append("out_of_stock")
            flags["out_of_stock"].append(
                {"mpn": mpn, "mouser_pn": entry.get("mouser_pn", ""), "order_qty": order_qty, "stock": stock}
            )
        elif stock < order_qty:
            line_flags.append("low_stock")
            flags["low_stock"].append(
                {"mpn": mpn, "mouser_pn": entry.get("mouser_pn", ""), "order_qty": order_qty, "stock": stock}
            )

        if lc_bad:
            line_flags.append("lifecycle_issue")
            flags["lifecycle_issue"].append(
                {
                    "mpn": mpn,
                    "mouser_pn": entry.get("mouser_pn", ""),
                    "lifecycle": entry.get("lifecycle") or ("Discontinued" if entry.get("discontinued") else ""),
                    "suggested_replacement": entry.get("suggested_replacement", ""),
                }
            )

        if min_qty > after_attr or (mult_qty > 1 and order_qty > after_attr):
            line_flags.append("moq_or_multiple_issue")
            flags["moq_or_multiple_issue"].append(
                {
                    "mpn": mpn,
                    "required_qty": after_attr,
                    "order_qty": order_qty,
                    "min_qty": min_qty,
                    "mult_qty": mult_qty,
                }
            )

        uprice, cur = unit_price(order_qty, entry)
        ext_price = (uprice * Decimal(order_qty)) if uprice is not None else None
        if ext_price is not None and cur:
            _accumulate_currency_total(totals_by_cur, priced_counts, cur, ext_price)
        else:
            unpriced_mpns.append(mpn)

        lines.append(
            {
                "mpn": mpn,
                "mouser_pn": entry.get("mouser_pn", ""),
                "found": True,
                "raw_qty": grp["raw_qty_total"],
                "after_attrition_qty": after_attr,
                "order_qty": order_qty,
                "stock": stock,
                "min_qty": min_qty,
                "mult_qty": mult_qty,
                "unit_price": f"{uprice:.4f}" if uprice is not None else None,
                "extended_price": f"{ext_price:.2f}" if ext_price is not None else None,
                "currency": cur or None,
                "lifecycle": entry.get("lifecycle") or ("Discontinued" if entry.get("discontinued") else "Active"),
                "flags": line_flags,
            }
        )

    issue_counts = {k: len(v) for k, v in flags.items()}
    return {
        "ok": True,
        "bom_path": str(p),
        "qty_builds": builds,
        "attrition_pct": attrition,
        "rounding": bool(rounding),
        "total_input_rows": len(rows),
        "included_rows": len(included_rows),
        "excluded_dnp_rows": len(excluded_rows),
        "unique_mpns": len(grouped),
        "api_calls": verify_stats.get("calls", 0),
        "issue_counts": issue_counts,
        "has_issues": any(issue_counts.values()),
        "flags": flags,
        "totals_by_currency": _format_currency_summary(totals_by_cur, priced_counts, builds),
        "totals_text": totals_text(totals_by_cur),
        "unpriced_mpns": unpriced_mpns,
        "lines": lines,
    }


def consolidate_bom_impl(
    input_paths: list[str | dict[str, Any]],
    output_csv: str | None = None,
    attrition: float = 0,
    rounding: bool | None = None,
    qty_builds: int = 1,
    fetch_pricing: bool = True,
    cache=None,
) -> dict[str, Any]:
    """Merge & deduplicate multiple BOMs using ``Workspace`` and summarize cost by currency."""
    if not input_paths:
        return {"ok": False, "error": "input_paths must contain at least one BOM file."}

    builds = max(1, int(qty_builds))
    c = cache if cache is not None else load_cache()
    ws = Workspace()
    ws.mouser_cache = c
    ws.attrition = float(attrition)
    ws.rounding = bool(rounding) if rounding is not None else False

    loaded_sources: list[dict[str, Any]] = []
    missing_mpn_rows: list[dict[str, Any]] = []

    for item in input_paths:
        if isinstance(item, dict):
            path_str = item.get("path", "")
            mult = max(1, int(item.get("multiplier", 1))) * builds
            label = clean(item.get("name") or "")
        else:
            path_str = str(item)
            mult = builds
            label = ""
        p = Path(path_str).expanduser().resolve()
        rows = load_bom_rows(p)
        src_name = label or p.stem
        source = ws.add_source(src_name, rows, path=str(p), manual=False)
        source["multiplier"] = mult
        loaded_sources.append({"name": src_name, "path": str(p), "rows": len(rows), "multiplier": mult})
        for r in rows:
            if r.get("included", True) and not clean(r.get("mpn") or ""):
                missing_mpn_rows.append(
                    {
                        "source": src_name,
                        "reference": r.get("reference", ""),
                        "qty": int(r["qty"]) * mult,
                        "value": r.get("value", ""),
                        "footprint": r.get("footprint", ""),
                    }
                )

    api_calls = 0
    if fetch_pricing:
        req_map: dict[str, list[str]] = {}
        for _src, row in ws.entries():
            mpn = clean(row.get("mpn") or "")
            if mpn:
                vals = req_map.setdefault(mpn, [])
                if row.get("value") and row["value"] not in vals:
                    vals.append(row["value"])
        if req_map:
            client, _ = make_client(c)
            if client.api_key:
                stats = client.verify(req_map, force=False)
                api_calls = stats.get("calls", 0)

    consolidated = ws.consolidate(require_resolved=False)

    totals_by_cur: dict[str, Decimal] = {}
    priced_counts: dict[str, int] = {}
    unpriced_mpns: list[str] = []
    compact_lines: list[dict[str, Any]] = []

    for item in consolidated:
        mpn = item["mpn"]
        entry = c.lookup(mpn)
        found = bool(entry and entry.get("found"))
        order_qty = int(item["final"])
        uprice, cur = unit_price(order_qty, entry) if found else (None, "")
        ext_price = (uprice * Decimal(order_qty)) if uprice is not None else None
        if ext_price is not None and cur:
            _accumulate_currency_total(totals_by_cur, priced_counts, cur, ext_price)
        else:
            unpriced_mpns.append(mpn)

        compact_lines.append(
            {
                "mpn": mpn,
                "mouser_pn": entry.get("mouser_pn", "") if found else "",
                "raw_qty": item["raw"],
                "after_attrition_qty": item["after"],
                "order_qty": order_qty,
                "passive": item["passive"],
                "unit_price": f"{uprice:.4f}" if uprice is not None else None,
                "extended_price": f"{ext_price:.2f}" if ext_price is not None else None,
                "currency": cur or None,
                "stock": entry.get("stock", 0) if found else None,
                "lifecycle_ok": (not lifecycle_problem(entry)) if found else None,
                "sources": item["reference"],
                "value": item["value"],
                "footprint": item["footprint"],
            }
        )

    written_path: str | None = None
    if output_csv:
        out_path = Path(output_csv).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # Standard Mouser-ready consolidated CSV via bom_consolidator's csv_text
        csv_items = [
            {
                "reference": line["sources"],
                "final": line["order_qty"],
                "value": line["value"],
                "footprint": line["footprint"],
                "mpn": line["mpn"],
            }
            for line in compact_lines
        ]
        atomic_write_text(out_path, csv_text(csv_items))
        written_path = str(out_path)

    return {
        "ok": True,
        "sources": loaded_sources,
        "qty_builds": builds,
        "attrition_pct": attrition,
        "rounding": ws.rounding,
        "unique_mpns": len(compact_lines),
        "missing_mpn_count": len(missing_mpn_rows),
        "missing_mpn_rows": missing_mpn_rows,
        "api_calls": api_calls,
        "totals_by_currency": _format_currency_summary(totals_by_cur, priced_counts, builds),
        "totals_text": totals_text(totals_by_cur),
        "unpriced_mpns": unpriced_mpns,
        "output_csv": written_path,
        "lines": compact_lines,
    }
