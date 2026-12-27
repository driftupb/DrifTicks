"""Read-only KiCad 10 symbol, footprint, and 3D-model library inspection."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .config import (
    children,
    get_builtin_footprints_dir,
    get_builtin_symbols_dir,
    infer_kiprjmod,
    parse,
    resolve_model_path,
    value,
    walk,
)

_SYM_HEADER_RE = re.compile(r'^\s*\(symbol\s+"([^"]+)"', re.MULTILINE)


def _score_match(name: str, query_lower: str) -> int | None:
    nl = name.lower()
    if nl == query_lower:
        return 0
    if nl.startswith(query_lower):
        return 1
    if query_lower in nl:
        return 2
    # Support multi-token space-separated queries
    tokens = [t for t in query_lower.split() if t]
    if len(tokens) > 1 and all(t in nl for t in tokens):
        return 3
    return None


def search_symbols(
    query: str,
    lib_dir: str | None = None,
    max_results: int = 20,
) -> dict[str, Any]:
    """Search KiCad `.kicad_sym` libraries for symbols matching `query`."""
    q = query.strip().lower()
    if not q:
        return {"query": query, "count": 0, "results": []}

    if lib_dir:
        root = Path(lib_dir)
        sym_files = [root] if root.is_file() else sorted(root.rglob("*.kicad_sym"))
    else:
        root = get_builtin_symbols_dir()
        sym_files = sorted(root.glob("*.kicad_sym"))

    hits: list[tuple[int, str, str, str]] = []
    for sf in sym_files:
        try:
            text = sf.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        lib_name = sf.stem
        for m in _SYM_HEADER_RE.finditer(text):
            sym_name = m.group(1)
            # Skip sub-unit symbols like Name_0_1, Name_1_1
            if re.search(r"_\d+_\d+$", sym_name):
                continue
            score = _score_match(sym_name, q)
            if score is None:
                score = _score_match(f"{lib_name}:{sym_name}", q)
                if score is not None:
                    score += 1
            if score is not None:
                hits.append((score, lib_name, sym_name, str(sf)))

    hits.sort(key=lambda item: (item[0], len(item[2]), item[1], item[2]))
    trimmed = hits[: max(1, max_results)]
    return {
        "query": query,
        "searched_files": len(sym_files),
        "total_matches": len(hits),
        "returned": len(trimmed),
        "results": [
            {
                "lib_id": f"{lib}:{sym}",
                "lib_name": lib,
                "symbol_name": sym,
                "lib_path": path,
            }
            for _, lib, sym, path in trimmed
        ],
    }


def inspect_symbol_pins(lib_path: str, symbol_name: str) -> dict[str, Any]:
    """Extract exact pin table, extends chain, and properties for a symbol."""
    p = Path(lib_path)
    if not p.is_file():
        raise FileNotFoundError(f"Symbol library not found: {lib_path}")

    tree = parse(p.read_text(encoding="utf-8-sig"))
    sym_map = {value(s[1]): s for s in children(tree, "symbol")}
    if symbol_name not in sym_map:
        raise KeyError(f"Symbol {symbol_name!r} not found in {p.name}")

    # Follow extends chain
    extends_chain: list[str] = []
    target = sym_map[symbol_name]
    props: dict[str, str] = {}
    # Collect properties from child first, then fill missing from ancestors
    chain_nodes = [target]
    cur = target
    while True:
        ext = children(cur, "extends")
        if not ext:
            break
        parent_name = value(ext[0][1])
        extends_chain.append(parent_name)
        if parent_name not in sym_map:
            break
        cur = sym_map[parent_name]
        chain_nodes.append(cur)

    for node in reversed(chain_nodes):
        for prop in children(node, "property"):
            props[value(prop[1])] = value(prop[2])

    # Pins come from the base symbol in the extends chain
    base_node = chain_nodes[-1]
    pins: list[dict[str, Any]] = []
    for sub in children(base_node, "symbol"):
        sub_name = value(sub[1])
        unit_match = re.search(r"_(\d+)_(\d+)$", sub_name)
        unit = int(unit_match.group(1)) if unit_match else 0
        for pin in children(sub, "pin"):
            etype = value(pin[1])
            style = value(pin[2])
            at = children(pin, "at")[0]
            pos = [float(at[1]), float(at[2]), float(at[3]) if len(at) > 3 else 0.0]
            len_node = children(pin, "length")
            length = float(len_node[0][1]) if len_node else None
            name_node = children(pin, "name")
            num_node = children(pin, "number")
            pname = value(name_node[0][1]) if name_node else ""
            pnum = value(num_node[0][1]) if num_node else ""
            hidden = any(
                (isinstance(x, str) and x == "hide")
                or (isinstance(x, list) and x and x[0] == "hide" and len(x) > 1 and value(x[1]) == "yes")
                for x in pin
            )
            pins.append(
                {
                    "number": pnum,
                    "name": pname,
                    "type": etype,
                    "style": style,
                    "pos": pos,
                    "length": length,
                    "hidden": hidden,
                    "unit": unit,
                }
            )

    def _pin_sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
        n = item["number"]
        return (0, int(n), "") if n.isdigit() else (1, 0, n)

    pins.sort(key=_pin_sort_key)
    return {
        "lib_path": str(p),
        "lib_name": p.stem,
        "symbol_name": symbol_name,
        "extends": extends_chain or None,
        "properties": props,
        "pin_count": len(pins),
        "pins": pins,
    }


def search_footprints(
    query: str,
    lib_dir: str | None = None,
    max_results: int = 20,
) -> dict[str, Any]:
    """Search KiCad `.pretty` footprint directories for `.kicad_mod` files."""
    q = query.strip().lower()
    if not q:
        return {"query": query, "count": 0, "results": []}

    root = Path(lib_dir) if lib_dir else get_builtin_footprints_dir()
    if root.suffix == ".pretty":
        mod_files = sorted(root.glob("*.kicad_mod"))
    else:
        mod_files = sorted(root.rglob("*.kicad_mod"))

    hits: list[tuple[int, str, str, str]] = []
    for mf in mod_files:
        fp_name = mf.stem
        lib_name = mf.parent.stem if mf.parent.suffix == ".pretty" else mf.parent.name
        score = _score_match(fp_name, q)
        if score is None:
            score = _score_match(f"{lib_name}:{fp_name}", q)
            if score is not None:
                score += 1
        if score is not None:
            hits.append((score, lib_name, fp_name, str(mf)))

    hits.sort(key=lambda item: (item[0], len(item[2]), item[1], item[2]))
    trimmed = hits[: max(1, max_results)]
    return {
        "query": query,
        "searched_files": len(mod_files),
        "total_matches": len(hits),
        "returned": len(trimmed),
        "results": [
            {
                "lib_id": f"{lib}:{fp}",
                "lib_name": lib,
                "footprint_name": fp,
                "path": path,
            }
            for _, lib, fp, path in trimmed
        ],
    }


def _bbox_for_layer(tree: list, layer_name: str) -> dict[str, float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for tag in ("fp_line", "fp_rect", "fp_poly", "fp_circle", "fp_arc"):
        for n in children(tree, tag):
            ln = children(n, "layer")
            if not ln or value(ln[0][1]) != layer_name:
                continue
            for sub in ("start", "end", "center", "mid"):
                for sn in children(n, sub):
                    xs.append(float(sn[1]))
                    ys.append(float(sn[2]))
            for pts in children(n, "pts"):
                for xy in children(pts, "xy"):
                    xs.append(float(xy[1]))
                    ys.append(float(xy[2]))
    if not xs:
        return None
    return {
        "xmin": round(min(xs), 4),
        "xmax": round(max(xs), 4),
        "ymin": round(min(ys), 4),
        "ymax": round(max(ys), 4),
        "w": round(max(xs) - min(xs), 4),
        "h": round(max(ys) - min(ys), 4),
    }


def inspect_footprint_pads(
    kicad_mod_path: str,
    kiprjmod_dir: str | None = None,
) -> dict[str, Any]:
    """Inspect exact pad geometry, courtyard/fab bbox, and 3D model links of a `.kicad_mod`."""
    p = Path(kicad_mod_path)
    if not p.is_file():
        raise FileNotFoundError(f"Footprint file not found: {kicad_mod_path}")

    kpj = Path(kiprjmod_dir).resolve() if kiprjmod_dir else infer_kiprjmod(p.parent)
    tree = parse(p.read_text(encoding="utf-8-sig"))
    fp_name = value(tree[1]) if len(tree) > 1 else p.stem
    layer_nodes = children(tree, "layer")
    fp_layer = value(layer_nodes[0][1]) if layer_nodes else "F.Cu"

    pads: list[dict[str, Any]] = []
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for pad in children(tree, "pad"):
        pnum = value(pad[1])
        ptype = value(pad[2])
        pshape = value(pad[3])
        at = children(pad, "at")[0]
        x, y = float(at[1]), float(at[2])
        rot = float(at[3]) if len(at) > 3 else 0.0
        sz = children(pad, "size")[0]
        w, h = float(sz[1]), float(sz[2])
        drill_nodes = children(pad, "drill")
        drill: Any = None
        if drill_nodes:
            dn = drill_nodes[0]
            drill = float(dn[1]) if len(dn) == 2 else [value(a) for a in dn[1:]]
        layers = [value(a) for a in children(pad, "layers")[0][1:]] if children(pad, "layers") else []
        sm = children(pad, "solder_mask_margin")
        sp = children(pad, "solder_paste_margin")
        spr = children(pad, "solder_paste_ratio")
        rec = {
            "number": pnum,
            "type": ptype,
            "shape": pshape,
            "x": round(x, 4),
            "y": round(y, 4),
            "rot": round(rot, 2),
            "w": round(w, 4),
            "h": round(h, 4),
            "drill": drill,
            "layers": layers,
        }
        if sm:
            rec["solder_mask_margin"] = float(sm[0][1])
        if sp:
            rec["solder_paste_margin"] = float(sp[0][1])
        if spr:
            rec["solder_paste_ratio"] = float(spr[0][1])
        pads.append(rec)
        gkey = (ptype, pshape, round(w, 3), round(h, 3), str(drill), round(rot % 180, 1))
        groups.setdefault(gkey, []).append(rec)

    pad_summary: list[dict[str, Any]] = []
    for (ptype, pshape, w, h, drill_s, rot_m), plist in groups.items():
        xs = [r["x"] for r in plist]
        ys = [r["y"] for r in plist]
        pad_summary.append(
            {
                "count": len(plist),
                "type": ptype,
                "shape": pshape,
                "w": w,
                "h": h,
                "rot_mod180": rot_m,
                "drill": plist[0]["drill"],
                "x_span": round(max(xs) - min(xs), 4) if len(xs) > 1 else 0.0,
                "y_span": round(max(ys) - min(ys), 4) if len(ys) > 1 else 0.0,
                "sample_numbers": [r["number"] for r in plist[:12]],
            }
        )

    models: list[dict[str, Any]] = []
    for m in children(tree, "model"):
        raw = value(m[1])
        resolved, exists, is_abs = resolve_model_path(raw, kpj)

        def _xyz(tag: str, default: list[float]) -> list[float]:
            nodes = children(m, tag)
            if not nodes:
                return default
            c = children(nodes[0], "xyz")
            return [float(c[0][1]), float(c[0][2]), float(c[0][3])] if c else default

        models.append(
            {
                "raw_path": raw,
                "resolved_path": resolved,
                "exists": exists,
                "is_absolute": is_abs,
                "offset": _xyz("offset", [0.0, 0.0, 0.0]),
                "scale": _xyz("scale", [1.0, 1.0, 1.0]),
                "rotate": _xyz("rotate", [0.0, 0.0, 0.0]),
            }
        )

    return {
        "name": fp_name,
        "path": str(p),
        "layer": fp_layer,
        "kiprjmod_used": str(kpj) if kpj else None,
        "pad_count": len(pads),
        "pad_summary": pad_summary,
        "pads": pads,
        "fab_bbox": _bbox_for_layer(tree, "F.Fab"),
        "courtyard_bbox": _bbox_for_layer(tree, "F.CrtYd"),
        "models": models,
    }


def check_3d_links(
    pretty_dir: str,
    kiprjmod_dir: str | None = None,
) -> dict[str, Any]:
    """Audit all `.kicad_mod` files in `pretty_dir` for broken, missing, or absolute 3D links."""
    pdir = Path(pretty_dir)
    if not pdir.is_dir():
        raise NotADirectoryError(f"Footprint directory not found: {pretty_dir}")

    kpj = Path(kiprjmod_dir).resolve() if kiprjmod_dir else infer_kiprjmod(pdir)
    valid: list[dict[str, Any]] = []
    broken: list[dict[str, Any]] = []
    missing_model: list[str] = []
    absolute_paths: list[dict[str, Any]] = []

    mod_files = sorted(pdir.glob("*.kicad_mod"))
    for mf in mod_files:
        tree = parse(mf.read_text(encoding="utf-8-sig"))
        models = children(tree, "model")
        if not models:
            missing_model.append(mf.name)
            continue
        for m in models:
            raw = value(m[1])
            resolved, exists, is_abs = resolve_model_path(raw, kpj)
            entry = {
                "footprint": mf.name,
                "raw_path": raw,
                "resolved_path": resolved,
            }
            if is_abs:
                absolute_paths.append(entry)
            if exists:
                valid.append(entry)
            else:
                broken.append(entry)

    return {
        "pretty_dir": str(pdir.resolve()),
        "kiprjmod_used": str(kpj) if kpj else None,
        "footprint_count": len(mod_files),
        "valid_count": len(valid),
        "broken_count": len(broken),
        "missing_model_count": len(missing_model),
        "absolute_path_count": len(absolute_paths),
        "broken": broken,
        "missing_model": missing_model,
        "absolute_paths": absolute_paths,
        "valid": valid,
    }
