"""Read-only KiCad 10 schematic netlist, ERC, constraint audit, and PDF/PNG rendering."""

from __future__ import annotations

import json
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from tools.kicad import compact_sch as _compact_sch

from .config import (
    children,
    find_kicad_cli,
    get_mcp_temp_dir,
    parse,
    run_kicad_cli,
    stage_kicad_project,
    value,
)


def _extract_netlist_data(net_path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, list[tuple[str, str]]]]:
    """Parse a KiCad S-expression `.net` file into (components_by_ref, nets_by_name)."""
    tree = parse(net_path.read_text(encoding="utf-8-sig"))
    comps: dict[str, dict[str, Any]] = {}
    comp_nodes = children(tree, "components")
    if comp_nodes:
        for comp in children(comp_nodes[0], "comp"):
            ref = value(children(comp, "ref")[0][1])
            val = value(children(comp, "value")[0][1]) if children(comp, "value") else ""
            fp = value(children(comp, "footprint")[0][1]) if children(comp, "footprint") else ""
            ds = value(children(comp, "datasheet")[0][1]) if children(comp, "datasheet") else ""
            ls_nodes = children(comp, "libsource")
            lib_id = ""
            if ls_nodes:
                lib = value(children(ls_nodes[0], "lib")[0][1])
                part = value(children(ls_nodes[0], "part")[0][1])
                lib_id = f"{lib}:{part}"
            fields: dict[str, str] = {}
            for fn in children(comp, "fields"):
                for f in children(fn, "field"):
                    fname = value(children(f, "name")[0][1])
                    fval = value(f[2]) if len(f) > 2 else ""
                    fields[fname] = fval
            for pn in children(comp, "property"):
                pname = value(children(pn, "name")[0][1])
                pval = value(children(pn, "value")[0][1]) if children(pn, "value") else ""
                fields[pname] = pval
            mpn = (
                fields.get("MPN")
                or fields.get("Manufacturer_Part_Number")
                or fields.get("PartNumber")
                or fields.get("MFR_PN")
                or ""
            )
            sheet = ""
            sp = children(comp, "sheetpath")
            if sp and children(sp[0], "names"):
                sheet = value(children(sp[0], "names")[0][1])
            comps[ref] = {
                "ref": ref,
                "value": val,
                "footprint": fp,
                "mpn": mpn,
                "datasheet": ds,
                "lib_id": lib_id,
                "sheet": sheet,
            }

    nets: dict[str, list[tuple[str, str]]] = {}
    net_nodes = children(tree, "nets")
    if net_nodes:
        for net in children(net_nodes[0], "net"):
            nname = value(children(net, "name")[0][1])
            pins = sorted(
                (
                    value(children(nd, "ref")[0][1]),
                    value(children(nd, "pin")[0][1]),
                )
                for nd in children(net, "node")
            )
            nets[nname] = pins

    return comps, nets


def export_netlist_summary(
    sch_path: str,
    out_net: str | None = None,
    ref_prefix: str | None = None,
    net_prefix: str | None = None,
) -> dict[str, Any]:
    """Export live netlist via `kicad-cli` and return compact BOM + net-to-pin summary."""
    sch = Path(sch_path)
    if not sch.is_file():
        raise FileNotFoundError(f"Schematic not found: {sch_path}")

    cli = find_kicad_cli()
    tmp_dir: tempfile.TemporaryDirectory[str] | None = None
    if out_net:
        net_file = Path(out_net)
        net_file.parent.mkdir(parents=True, exist_ok=True)
    else:
        tmp_dir = tempfile.TemporaryDirectory(dir=get_mcp_temp_dir(), prefix="net_")
        net_file = Path(tmp_dir.name) / f"{sch.stem}.net"

    try:
        with stage_kicad_project(sch, temp_parent=get_mcp_temp_dir(), prefix="stage_net_") as (staged_sch, stage_dir):
            proc = run_kicad_cli(
                ["sch", "export", "netlist", "--output", str(net_file), str(staged_sch)],
                kicad_cli=cli,
                timeout=120,
                cwd=stage_dir,
            )
            if proc.returncode != 0 or not net_file.is_file():
                raise RuntimeError(f"kicad-cli netlist export failed ({proc.returncode}): {proc.stderr.strip()}")
            comps, nets = _extract_netlist_data(net_file)
    finally:
        if tmp_dir is not None:
            tmp_dir.cleanup()

    # Filter components / nets if requested
    filtered_comps = {
        r: c for r, c in comps.items()
        if not ref_prefix or r.upper().startswith(ref_prefix.upper())
    }
    filtered_nets = {
        n: pins for n, pins in nets.items()
        if not net_prefix or net_prefix.lower() in n.lower()
    }

    # Build compact BOM grouped by (lib_id, footprint, mpn, value)
    bom_groups: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    for r, c in sorted(filtered_comps.items()):
        bom_groups[(c["lib_id"], c["footprint"], c["mpn"], c["value"])].append(r)

    bom = [
        {
            "lib_id": lib_id,
            "footprint": fp,
            "mpn": mpn,
            "value": val,
            "qty": len(refs),
            "refs": sorted(refs),
        }
        for (lib_id, fp, mpn, val), refs in sorted(bom_groups.items())
    ]

    result: dict[str, Any] = {
        "schematic": str(sch.resolve()),
        "netlist_saved": str(net_file.resolve()) if out_net else None,
        "total_components": len(comps),
        "total_nets": len(nets),
        "filtered_component_count": len(filtered_comps),
        "filtered_net_count": len(filtered_nets),
        "bom_group_count": len(bom),
        "bom": bom,
    }
    if net_prefix is not None or len(filtered_nets) <= 40:
        result["nets"] = {
            n: [f"{r}:{p}" for r, p in pins]
            for n, pins in sorted(filtered_nets.items())
        }
    else:
        # Compact summary of top nets by fanout so JSON stays small
        top_nets = sorted(filtered_nets.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:25]
        result["top_nets_by_pin_count"] = [
            {"net": n, "pin_count": len(pins)} for n, pins in top_nets
        ]
    return result


def diff_netlists(baseline_net: str, current_net: str) -> dict[str, Any]:
    """Exact component/property (`Value`, `Footprint`, `MPN`, `Datasheet`, `lib_id`) and net-to-pin diff."""
    b_path, c_path = Path(baseline_net), Path(current_net)
    if not b_path.is_file():
        raise FileNotFoundError(f"Baseline netlist not found: {baseline_net}")
    if not c_path.is_file():
        raise FileNotFoundError(f"Current netlist not found: {current_net}")

    b_comps, b_nets = _extract_netlist_data(b_path)
    c_comps, c_nets = _extract_netlist_data(c_path)

    added_refs = sorted(set(c_comps) - set(b_comps))
    removed_refs = sorted(set(b_comps) - set(c_comps))
    prop_changes: list[dict[str, Any]] = []
    for ref in sorted(set(b_comps) & set(c_comps)):
        diffs: dict[str, dict[str, str]] = {}
        for field in ("value", "footprint", "mpn", "datasheet", "lib_id"):
            if b_comps[ref][field] != c_comps[ref][field]:
                diffs[field] = {"before": b_comps[ref][field], "after": c_comps[ref][field]}
        if diffs:
            prop_changes.append({"ref": ref, "changes": diffs})

    added_nets = sorted(set(c_nets) - set(b_nets))
    removed_nets = sorted(set(b_nets) - set(c_nets))
    changed_nets: list[dict[str, Any]] = []
    for n in sorted(set(b_nets) & set(c_nets)):
        b_set, c_set = set(b_nets[n]), set(c_nets[n])
        if b_set != c_set:
            changed_nets.append(
                {
                    "net": n,
                    "added_pins": [f"{r}:{p}" for r, p in sorted(c_set - b_set)],
                    "removed_pins": [f"{r}:{p}" for r, p in sorted(b_set - c_set)],
                }
            )

    zero_drift = not (added_refs or removed_refs or added_nets or removed_nets or changed_nets)
    return {
        "baseline": str(b_path.resolve()),
        "current": str(c_path.resolve()),
        "zero_electrical_drift": zero_drift,
        "component_counts": {"baseline": len(b_comps), "current": len(c_comps)},
        "net_counts": {"baseline": len(b_nets), "current": len(c_nets)},
        "components_added": added_refs,
        "components_removed": removed_refs,
        "property_change_count": len(prop_changes),
        "property_changes": prop_changes,
        "nets_added": added_nets,
        "nets_removed": removed_nets,
        "nets_changed": changed_nets,
    }


def run_erc_summary(sch_path: str, severity: str = "all") -> dict[str, Any]:
    """Run `kicad-cli sch erc --format json` in a temp dir and return rule counts + concise violations."""
    sch = Path(sch_path)
    if not sch.is_file():
        raise FileNotFoundError(f"Schematic not found: {sch_path}")
    sev = severity.lower().strip()
    sev_flag = {
        "all": "--severity-all",
        "error": "--severity-error",
        "warning": "--severity-warning",
    }.get(sev, "--severity-all")

    cli = find_kicad_cli()
    with stage_kicad_project(sch, temp_parent=get_mcp_temp_dir(), prefix="stage_erc_") as (staged_sch, stage_dir):
        out_json = stage_dir / "erc.json"
        proc = run_kicad_cli(
            ["sch", "erc", "--format", "json", sev_flag, "--output", str(out_json), str(staged_sch)],
            kicad_cli=cli,
            timeout=120,
            cwd=stage_dir,
        )
        if not out_json.is_file():
            raise RuntimeError(f"kicad-cli ERC failed ({proc.returncode}): {proc.stderr.strip()}")
        data = json.loads(out_json.read_text(encoding="utf-8"))

    by_rule: Counter[str] = Counter()
    errors = 0
    warnings = 0
    violations: list[dict[str, Any]] = []
    for sheet in data.get("sheets", []):
        spath = sheet.get("path", "/")
        for v in sheet.get("violations", []):
            vsev = v.get("severity", "unknown")
            vtype = v.get("type", "unknown")
            by_rule[vtype] += 1
            if vsev == "error":
                errors += 1
            elif vsev == "warning":
                warnings += 1
            items = [it.get("description", "") for it in v.get("items", []) if it.get("description")]
            violations.append(
                {
                    "sheet": spath,
                    "severity": vsev,
                    "type": vtype,
                    "description": v.get("description", ""),
                    "items": items[:4],
                }
            )

    return {
        "schematic": str(sch.resolve()),
        "severity_filter": sev,
        "total_violations": len(violations),
        "errors": errors,
        "warnings": warnings,
        "by_rule": dict(sorted(by_rule.items())),
        "violations": violations,
    }


_PASSIVE_ORDER = {"01005": 0, "0201": 1, "0402": 2, "0603": 3, "0805": 4, "1206": 5, "1210": 6}
_PASSIVE_RE = re.compile(r"\b(01005|0201|0402|0603|0805|1206|1210)\b")


def audit_schematic_constraints(
    sch_path: str,
    netlist_path: str | None = None,
    min_passive: str = "0603",
    forbid_packages: list[str] | tuple[str, ...] = ("BGA", "LGA"),
    proj_fp_dir: str | None = None,
    allowed_package_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Wrap `compact_sch.audit_schematic` with configurable passive size & package checks."""
    sch = Path(sch_path)
    if not sch.is_file():
        raise FileNotFoundError(f"Schematic not found: {sch_path}")

    fp_dir = Path(proj_fp_dir) if proj_fp_dir else None
    if fp_dir is None:
        # Auto-discover project .pretty dir if fp-lib-table exists alongside schematic
        fplt = sch.parent / "fp-lib-table"
        if fplt.is_file():
            m = re.search(r'\(uri\s+"([^"]+)"\)', fplt.read_text(encoding="utf-8"))
            if m:
                cand = Path(m.group(1).replace("${KIPRJMOD}", str(sch.parent.resolve())))
                if cand.is_dir():
                    fp_dir = cand

    with tempfile.TemporaryDirectory(dir=get_mcp_temp_dir(), prefix="audit_") as td:
        erc_out = Path(td) / "erc.json"
        net_out = Path(netlist_path) if netlist_path else (Path(td) / f"{sch.stem}.net")
        raw = _compact_sch.audit_schematic(
            sch_path=sch,
            proj_fp_dir=fp_dir,
            erc_json_out=erc_out,
            allowed_lga_refs=set(allowed_package_refs or []),
            netlist_out=net_out,
        )

        # Also evaluate configurable min_passive + forbid_packages across the full netlist
        custom_violations: list[str] = []
        min_rank = _PASSIVE_ORDER.get(min_passive, 3)
        forbid_re = (
            re.compile("(" + "|".join(re.escape(p) for p in forbid_packages) + ")", re.IGNORECASE)
            if forbid_packages
            else None
        )
        allowed_set = set(allowed_package_refs or [])
        if net_out.is_file():
            comps, _ = _extract_netlist_data(net_out)
            for ref, c in sorted(comps.items()):
                fp = c["footprint"]
                val = c["value"].strip()
                is_zero_r = bool(re.match(r"^0R(\b|\s|$)", val, re.IGNORECASE))
                pm = _PASSIVE_RE.search(fp)
                if pm and not is_zero_r:
                    sz = pm.group(1)
                    if _PASSIVE_ORDER.get(sz, 99) < min_rank:
                        custom_violations.append(f"{ref}: passive {sz} < min_passive {min_passive} ({fp})")
                if forbid_re and ref not in allowed_set and forbid_re.search(fp):
                    custom_violations.append(f"{ref}: forbidden package matches {list(forbid_packages)} ({fp})")

    return {
        "schematic": str(sch.resolve()),
        "proj_fp_dir": str(fp_dir) if fp_dir else None,
        "min_passive": min_passive,
        "forbid_packages": list(forbid_packages),
        "compact_sch_audit": raw,
        "netlist_policy_violations": custom_violations,
    }


def render_sch_page(
    sch_path: str,
    page: int = 1,
    dpi: int = 150,
    crop_bbox: list[float] | None = None,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Export schematic PDF via `kicad-cli` and render a page (or crop) to PNG via PyMuPDF."""
    import fitz  # PyMuPDF

    sch = Path(sch_path)
    if not sch.is_file():
        raise FileNotFoundError(f"Schematic not found: {sch_path}")

    cli = find_kicad_cli()
    with stage_kicad_project(sch, temp_parent=get_mcp_temp_dir(), prefix="stage_pdf_") as (staged_sch, stage_dir):
        pdf_path = stage_dir / f"{sch.stem}.pdf"
        proc = run_kicad_cli(
            ["sch", "export", "pdf", "--output", str(pdf_path), str(staged_sch)],
            kicad_cli=cli,
            timeout=120,
            cwd=stage_dir,
        )
        if proc.returncode != 0 or not pdf_path.is_file():
            raise RuntimeError(f"kicad-cli PDF export failed ({proc.returncode}): {proc.stderr.strip()}")

        doc = fitz.open(pdf_path)
        total_pages = len(doc)
        if page < 1 or page > total_pages:
            doc.close()
            raise ValueError(f"Requested page {page} out of range 1..{total_pages}")

        pg = doc[page - 1]
        clip = None
        if crop_bbox is not None:
            if len(crop_bbox) != 4:
                doc.close()
                raise ValueError("crop_bbox must be [x0, y0, x1, y1]")
            x0, y0, x1, y1 = [float(v) for v in crop_bbox]
            # Treat values in [0, 1] as normalized page fractions; otherwise PDF points
            if max(abs(x0), abs(y0), abs(x1), abs(y1)) <= 1.0:
                r = pg.rect
                clip = fitz.Rect(x0 * r.width, y0 * r.height, x1 * r.width, y1 * r.height)
            else:
                clip = fitz.Rect(x0, y0, x1, y1)

        pix = pg.get_pixmap(dpi=dpi, clip=clip)
        if out_png:
            dst = Path(out_png)
            dst.parent.mkdir(parents=True, exist_ok=True)
        else:
            dst = get_mcp_temp_dir() / f"{sch.stem}_p{page}_{dpi}dpi.png"
        pix.save(str(dst))
        w_px, h_px = pix.width, pix.height
        doc.close()

    return {
        "schematic": str(sch.resolve()),
        "png_path": str(dst.resolve()),
        "page": page,
        "total_pages": total_pages,
        "dpi": dpi,
        "crop_bbox": crop_bbox,
        "width_px": w_px,
        "height_px": h_px,
    }
