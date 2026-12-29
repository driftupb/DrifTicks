"""KiCad 10 symbol customization: flattening `(extends ...)`, pin regrouping, hidden stacked power pins, and multi-unit splitting."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.kicad.compact_sch import fmt, q
from tools.kicad_common.kicad_env import find_kicad_cli, find_kicad_share_dir, run_kicad_cli
from tools.kicad_common.sexp import children, dump, parse, value


def _extract_all_pins(sym_node: list[Any], lib_tree: list[Any]) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Extract all pins (resolving `(extends ...)` if present) and top-level properties from a symbol."""
    # Resolve extends chain
    chain = [sym_node]
    cur = sym_node
    seen = {value(sym_node[1])}
    while True:
        ext = children(cur, "extends")
        if not ext:
            break
        parent_name = value(ext[0][1])
        if parent_name in seen:
            break
        seen.add(parent_name)
        parent = next((s for s in children(lib_tree, "symbol") if value(s[1]) == parent_name), None)
        if parent is None:
            break
        chain.append(parent)
        cur = parent
    chain.reverse()

    props: dict[str, str] = {}
    pins: dict[str, dict[str, Any]] = {}
    for node in chain:
        for pr in children(node, "property"):
            props[value(pr[1])] = value(pr[2])
        for sub in children(node, "symbol"):
            for p in children(sub, "pin"):
                ptype = str(p[1])
                pstyle = str(p[2])
                name_n = children(p, "name")
                num_n = children(p, "number")
                pname = value(name_n[0][1]) if name_n else ""
                pnum = value(num_n[0][1]) if num_n else ""
                if pnum:
                    pins[pnum] = {"number": pnum, "name": pname, "type": ptype, "style": pstyle}
    return pins, props


def _find_source_lib(source_lib: str, search_dirs: list[Path] | None = None) -> Path:
    p = Path(source_lib)
    if p.is_file():
        return p.resolve()
    name = source_lib if source_lib.endswith(".kicad_sym") else f"{source_lib}.kicad_sym"
    for d in search_dirs or []:
        cand = d / name
        if cand.is_file():
            return cand.resolve()
    builtin = find_kicad_share_dir("symbols", "KICAD10_SYMBOL_DIR") / name
    if builtin.is_file():
        return builtin.resolve()
    raise FileNotFoundError(f"Source symbol library not found: {source_lib}")


def _build_unit_sexp(
    sym_name: str,
    unit_idx: int,
    unit_spec: dict[str, Any],
    all_pins: dict[str, dict[str, Any]],
    pin_len: float = 2.54,
    pitch: float = 2.54,
    min_width: float = 15.24,
    min_height: float = 10.16,
) -> tuple[str, dict[str, Any]]:
    """Build one KiCad 10 symbol unit (`_u_1`) with clean pin grouping, optional group labels, and stacked hidden power pins."""
    left_spec = unit_spec.get("left", [])
    right_spec = unit_spec.get("right", [])
    top_spec = unit_spec.get("top", [])
    bottom_spec = unit_spec.get("bottom", [])
    collapse_map: dict[str, list[str]] = unit_spec.get("collapse_pins", {})
    group_labels: list[dict[str, Any]] = unit_spec.get("group_labels", [])

    def _slot_count(items: list[Any]) -> int:
        # None or "" acts as a 1-pitch visual spacer between pin groups
        return len(items)

    n_lr = max(_slot_count(left_spec), _slot_count(right_spec), 1)
    n_tb = max(_slot_count(top_spec), _slot_count(bottom_spec), 1)

    half_h = max(min_height / 2.0, ((n_lr + 1) * pitch) / 2.0)
    half_h = round(round(half_h / 1.27) * 1.27, 4)
    half_w = max(min_width / 2.0, ((n_tb + 2) * pitch) / 2.0)
    half_w = round(round(half_w / 1.27) * 1.27, 4)

    lines: list[str] = []
    lines.append(f'\t\t(symbol {q(f"{sym_name}_{unit_idx}_1")}')
    lines.append(
        f'\t\t\t(rectangle (start {fmt(-half_w)} {fmt(half_h)}) (end {fmt(half_w)} {fmt(-half_h)})'
        f' (stroke (width 0.254) (type default)) (fill (type background)))'
    )

    if unit_spec.get("unit_title"):
        lines.append(
            f'\t\t\t(text {q(str(unit_spec["unit_title"]))} (at 0 {fmt(half_h - 1.905)} 0)'
            f' (effects (font (size 1.27 1.27) (bold yes))))'
        )

    for gl in group_labels:
        gx = float(gl.get("x", 0.0))
        gy = float(gl.get("y", 0.0))
        lines.append(
            f'\t\t\t(text {q(str(gl["text"]))} (at {fmt(gx)} {fmt(gy)} 0)'
            f' (effects (font (size 1.1 1.1) (bold yes) (color 60 80 110 1))))'
        )

    placed_pins: dict[str, dict[str, Any]] = {}

    def _emit_pin(pnum: str, px: float, py: float, rot: int, hidden: bool = False, override_type: str | None = None) -> None:
        info = all_pins.get(str(pnum))
        if info is None:
            raise KeyError(f"Pin {pnum!r} not found in source symbol (available: {sorted(all_pins)[:12]}...)")
        ptype = override_type or info["type"]
        pstyle = info.get("style", "line")
        hide_tok = " (hide yes)" if hidden else ""
        lines.append(
            f'\t\t\t(pin {ptype} {pstyle} (at {fmt(px)} {fmt(py)} {rot}) (length {fmt(pin_len)}){hide_tok}'
            f' (name {q(info["name"])} (effects (font (size 1.27 1.27))))'
            f' (number {q(str(pnum))} (effects (font (size 1.27 1.27)))))'
        )
        placed_pins[str(pnum)] = {
            "name": info["name"],
            "type": ptype,
            "pos": [px, py],
            "rot": rot,
            "hidden": hidden,
            "unit": unit_idx,
        }

    def _emit_with_collapsed(pnum: str, px: float, py: float, rot: int) -> None:
        _emit_pin(pnum, px, py, rot, hidden=False)
        for dup in collapse_map.get(str(pnum), []):
            # KiCad stacked hidden power pins MUST be `passive` to avoid ERC power-pin conflicts
            _emit_pin(str(dup), px, py, rot, hidden=True, override_type="passive")

    # Left pins (top to bottom -> positive Y down to negative Y in KiCad symbol coords!)
    if left_spec:
        y0 = round(((len(left_spec) - 1) / 2.0) * pitch, 4)
        for idx, item in enumerate(left_spec):
            if item is None or item == "":
                continue
            py = round(round((y0 - idx * pitch) / 1.27) * 1.27, 4)
            _emit_with_collapsed(str(item), round(-half_w - pin_len, 4), py, 0)

    # Right pins (top to bottom)
    if right_spec:
        y0 = round(((len(right_spec) - 1) / 2.0) * pitch, 4)
        for idx, item in enumerate(right_spec):
            if item is None or item == "":
                continue
            py = round(round((y0 - idx * pitch) / 1.27) * 1.27, 4)
            _emit_with_collapsed(str(item), round(half_w + pin_len, 4), py, 180)

    # Top pins (left to right)
    if top_spec:
        x0 = round(-((len(top_spec) - 1) / 2.0) * pitch, 4)
        for idx, item in enumerate(top_spec):
            if item is None or item == "":
                continue
            px = round(round((x0 + idx * pitch) / 1.27) * 1.27, 4)
            _emit_with_collapsed(str(item), px, round(half_h + pin_len, 4), 270)

    # Bottom pins (left to right)
    if bottom_spec:
        x0 = round(-((len(bottom_spec) - 1) / 2.0) * pitch, 4)
        for idx, item in enumerate(bottom_spec):
            if item is None or item == "":
                continue
            px = round(round((x0 + idx * pitch) / 1.27) * 1.27, 4)
            _emit_with_collapsed(str(item), px, round(-half_h - pin_len, 4), 90)

    lines.append("\t\t)")
    return "\n".join(lines), {"unit": unit_idx, "half_w": half_w, "half_h": half_h, "pins": placed_pins}


def customize_symbol(
    source_lib: str,
    source_symbol: str,
    target_lib_path: str | Path,
    new_name: str | None = None,
    units: list[dict[str, Any]] | None = None,
    left: list[str | None] | None = None,
    right: list[str | None] | None = None,
    top: list[str | None] | None = None,
    bottom: list[str | None] | None = None,
    collapse_pins: dict[str, list[str]] | None = None,
    pin_type_overrides: dict[str, str] | None = None,
    properties_override: dict[str, str] | None = None,
    min_width: float = 15.24,
    min_height: float = 10.16,
    search_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    """Flatten, reorder pins, collapse duplicate power/GND pins, or split a symbol into multiple units.

    Writes the customized symbol into `target_lib_path` (creating the `.kicad_sym` file if needed,
    or replacing `new_name` in-place while preserving all other symbols in the library).
    """
    src_path = _find_source_lib(source_lib, search_dirs=search_dirs)
    src_tree = parse(src_path.read_text(encoding="utf-8"))
    sym_node = next((s for s in children(src_tree, "symbol") if value(s[1]) == source_symbol), None)
    if sym_node is None:
        raise KeyError(f"Symbol {source_symbol!r} not found in {src_path}")

    all_pins, props = _extract_all_pins(sym_node, src_tree)
    for pnum, ptype in (pin_type_overrides or {}).items():
        if str(pnum) in all_pins:
            all_pins[str(pnum)]["type"] = str(ptype)

    sym_name = new_name or source_symbol
    if units is None:
        units = [
            {
                "left": left or [],
                "right": right or [],
                "top": top or [],
                "bottom": bottom or [],
                "collapse_pins": collapse_pins or {},
            }
        ]

    # Verify every pin in the source symbol is accounted for (or report any omitted pins)
    assigned: set[str] = set()
    unit_sexps: list[str] = []
    unit_meta: list[dict[str, Any]] = []
    for u_idx, u_spec in enumerate(units, start=1):
        u_sexp, u_info = _build_unit_sexp(
            sym_name,
            u_idx,
            u_spec,
            all_pins,
            min_width=float(u_spec.get("min_width", min_width)),
            min_height=float(u_spec.get("min_height", min_height)),
        )
        unit_sexps.append(u_sexp)
        unit_meta.append(u_info)
        assigned.update(u_info["pins"].keys())

    missing_pins = sorted(set(all_pins.keys()) - assigned)
    if missing_pins:
        raise ValueError(
            f"All source pins must be assigned to a unit or collapse_pins. Unassigned pins: {missing_pins}"
        )

    final_props = dict(props)
    final_props.setdefault("Reference", "U")
    final_props["Value"] = sym_name
    final_props.setdefault("Footprint", "")
    final_props.setdefault("Datasheet", "~")
    final_props.update(properties_override or {})

    top_h = max(u["half_h"] for u in unit_meta)
    prop_lines = [
        f'\t\t(property "Reference" {q(final_props["Reference"])} (at 0 {fmt(top_h + 2.54)} 0) (effects (font (size 1.27 1.27))))',
        f'\t\t(property "Value" {q(final_props["Value"])} (at 0 {fmt(-top_h - 2.54)} 0) (effects (font (size 1.27 1.27))))',
        f'\t\t(property "Footprint" {q(final_props["Footprint"])} (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))',
        f'\t\t(property "Datasheet" {q(final_props["Datasheet"])} (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))',
    ]
    for k, v in final_props.items():
        if k in ("Reference", "Value", "Footprint", "Datasheet"):
            continue
        prop_lines.append(
            f'\t\t(property {q(k)} {q(str(v))} (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))'
        )

    sym_sexp = (
        f'\t(symbol {q(sym_name)} (exclude_from_sim no) (in_bom yes) (on_board yes)\n'
        + "\n".join(prop_lines)
        + "\n"
        + "\n".join(unit_sexps)
        + "\n\t)"
    )

    tgt_path = Path(target_lib_path).resolve()
    tgt_path.parent.mkdir(parents=True, exist_ok=True)
    if tgt_path.is_file():
        tgt_tree = parse(tgt_path.read_text(encoding="utf-8"))
        kept = [s for s in children(tgt_tree, "symbol") if value(s[1]) != sym_name]
        body_syms = [dump(s, indent=1) for s in kept] + [sym_sexp]
    else:
        body_syms = [sym_sexp]

    lib_text = (
        '(kicad_symbol_lib\n'
        '\t(version 20241209)\n'
        '\t(generator "kicad_sch_author_mcp")\n'
        '\t(generator_version "1.0")\n'
        + "\n".join(body_syms)
        + "\n)\n"
    )
    tgt_path.write_text(lib_text, encoding="utf-8")
    if find_kicad_cli():
        run_kicad_cli(["sym", "upgrade", "--force", str(tgt_path)], cwd=tgt_path.parent)

    return {
        "target_lib": str(tgt_path),
        "symbol_name": sym_name,
        "unit_count": len(unit_meta),
        "total_pins": len(assigned),
        "units": unit_meta,
    }
