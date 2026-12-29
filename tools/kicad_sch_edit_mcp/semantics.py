"""Semantic circuit graph analysis for existing KiCad 10 schematics.

Provides high-level EE understanding without reading raw `.kicad_sch` files:
- `trace_signal_path`: end-to-end multi-sheet signal chain across series passives + shunt branches
- `extract_power_tree`: power rails, conversion/filtering hops, powered ICs, and decoupling totals
- `detect_subcircuits`: resistor dividers (ratio/Vout), RC filters (fc), LED chains (I_LED), pull-ups/downs
- `map_sheet_interfaces`: inter-sheet global/hierarchical label matrix + orphan/direction-conflict detection
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from tools.kicad_common.kicad_env import run_kicad_cli, stage_kicad_project
from tools.kicad_common.sexp import children, parse, value

from .patch import collect_hierarchy_sheets

_GND_NAMES = {"GND", "AGND", "DGND", "PGND", "GNDA", "GNDD", "VSS", "GNDREF", "0"}
_UNIT_MULT = {
    "p": 1e-12, "pF": 1e-12,
    "n": 1e-9,  "nF": 1e-9,  "nH": 1e-9,
    "u": 1e-6,  "uF": 1e-6,  "uH": 1e-6, "µ": 1e-6,
    "m": 1e-3,  "mF": 1e-3,  "mH": 1e-3,
    "R": 1.0,   "r": 1.0,    "Ω": 1.0,
    "k": 1e3,   "K": 1e3,    "kΩ": 1e3,
    "M": 1e6,   "MΩ": 1e6,
}


def parse_eng_value(text: str) -> float | None:
    """Parse engineering values like '10k', '4k7', '5.23k', '2u2', '100n', '47p', '0R', '82R'."""
    s = text.strip().split()[0].replace("Ω", "R").replace("µ", "u")
    if not s:
        return None
    # Shorthand like 4k7, 2u2, 4R7, 0R
    m = re.match(r"^(\d+)([pnuμmkKMR])(\d+)?(?:[FHfh])?$", s)
    if m:
        whole = int(m.group(1))
        unit = m.group(2)
        frac = m.group(3)
        mult = _UNIT_MULT.get(unit)
        if mult is not None:
            val = float(f"{whole}.{frac}") if frac else float(whole)
            return val * mult
    # Standard decimal like 5.23k, 2.2uF, 100nF, 47pF, 120R
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([pnuμmkKMR])?(?:[FHfh])?$", s)
    if m:
        num = float(m.group(1))
        unit = m.group(2) or "R"
        mult = _UNIT_MULT.get(unit, 1.0)
        return num * mult
    return None


def _leaf_net(net_name: str) -> str:
    return net_name.rsplit("/", 1)[-1].upper()


def infer_rail_voltage(net_name: str) -> float | None:
    """Infer nominal DC voltage from a KiCad power rail name (e.g. `+3V3` -> 3.3, `+5V` -> 5.0, `GND` -> 0.0)."""
    clean = _leaf_net(net_name)
    if clean in _GND_NAMES or clean.endswith("_GND"):
        return 0.0
    m = re.search(r"(\d+)V(\d+)", clean)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    m = re.search(r"(\d+(?:\.\d+)?)V", clean)
    if m:
        return float(m.group(1))
    if "VBUS" in clean or "OR_5V" in clean:
        return 5.0
    return None


def is_gnd_net(net_name: str) -> bool:
    clean = _leaf_net(net_name)
    return clean in _GND_NAMES


def is_power_rail(net_name: str) -> bool:
    clean = _leaf_net(net_name)
    if is_gnd_net(clean):
        return True
    # Signal buses that happen to contain a voltage domain tag (e.g. I2C_1V8_SCL, CLK_10M_1V8) are NOT power rails
    if any(sig in clean for sig in ("I2C", "SCL", "SDA", "SPI", "UART", "TX", "RX", "CLK", "CAN", "ETH", "USB_D", "GPIO", "LED", "ADJ")):
        return False
    if clean.startswith(("+", "VDD", "VCC", "VBUS", "3V3", "1V8", "5V", "OR_5V", "OR_USB", "OR_CAN", "VBAT")):
        return True
    if clean.endswith(("_3V3", "_1V8", "_5V", "_VDD", "_VCC", "_LDO", "_PWR")):
        return True
    return False


def load_circuit_graph(sch_or_net: str | Path) -> dict[str, Any]:
    """Load exact component & net connectivity graph from a `.net` file or live `.kicad_sch` (via staged `kicad-cli`)."""
    p = Path(sch_or_net).resolve()
    if p.suffix.lower() == ".kicad_sch":
        with stage_kicad_project(p) as (staged_sch, stage_dir):
            nf = stage_dir / "graph.net"
            run_kicad_cli(["sch", "export", "netlist", "-o", str(nf), str(staged_sch)], cwd=stage_dir)
            net_text = nf.read_text(encoding="utf-8")
    else:
        net_text = p.read_text(encoding="utf-8")

    tree = parse(net_text)
    components: dict[str, dict[str, Any]] = {}
    comps_n = children(tree, "components")
    if comps_n:
        for comp in children(comps_n[0], "comp"):
            ref = value(children(comp, "ref")[0][1])
            val = value(children(comp, "value")[0][1]) if children(comp, "value") else ""
            fp = value(children(comp, "footprint")[0][1]) if children(comp, "footprint") else ""
            ds = value(children(comp, "datasheet")[0][1]) if children(comp, "datasheet") else ""
            libsrc = children(comp, "libsource")
            lib_id = ""
            if libsrc:
                ln = children(libsrc[0], "lib")
                pt = children(libsrc[0], "part")
                if ln and pt:
                    lib_id = f"{value(ln[0][1])}:{value(pt[0][1])}"
            props: dict[str, str] = {}
            for pr in children(comp, "property"):
                nm, vl = children(pr, "name"), children(pr, "value")
                if nm and vl:
                    props[value(nm[0][1])] = value(vl[0][1])
            dnp = "dnp" in [str(c[0]) for c in comp if isinstance(c, list) and c] or "DNP" in val.upper()
            components[ref] = {
                "ref": ref,
                "value": val,
                "footprint": fp,
                "datasheet": ds,
                "lib_id": lib_id,
                "mpn": props.get("MPN", ""),
                "dnp": dnp,
                "props": props,
                "pins": {},  # pin_num -> net_name
            }

    nets: dict[str, list[dict[str, str]]] = {}
    nets_n = children(tree, "nets")
    if nets_n:
        for net in children(nets_n[0], "net"):
            nname = value(children(net, "name")[0][1])
            nodes: list[dict[str, str]] = []
            for nd in children(net, "node"):
                r = value(children(nd, "ref")[0][1])
                pin = value(children(nd, "pin")[0][1])
                pf = value(children(nd, "pinfunction")[0][1]) if children(nd, "pinfunction") else ""
                pt = value(children(nd, "pintype")[0][1]) if children(nd, "pintype") else ""
                nodes.append({"ref": r, "pin": pin, "pin_name": pf, "pin_type": pt})
                if r in components:
                    components[r]["pins"][pin] = nname
            nets[nname] = nodes

    return {"source": str(p), "components": components, "nets": nets}


def _is_series_pass_through(comp: dict[str, Any]) -> bool:
    """Return True if a component is a 2-pin passive/jumper/ferrite/diode that can carry a series signal hop."""
    ref = comp["ref"]
    if len(comp["pins"]) != 2:
        return False
    return ref.startswith(("R", "L", "FB", "C", "JP", "F"))


def trace_signal_path(
    sch_or_net: str | Path,
    start: str,
    max_hops: int = 8,
) -> dict[str, Any]:
    """Trace an end-to-end signal path from a pin (`'U5.15'`, `'J1.1'`) or net (`'RF_ANT_50R'`) across series passives."""
    g = load_circuit_graph(sch_or_net)
    comps, nets = g["components"], g["nets"]

    start_net: str | None = None
    start_ref: str | None = None
    if "." in start and start.split(".", 1)[0] in comps:
        start_ref, start_pin = start.split(".", 1)
        start_net = comps[start_ref]["pins"].get(start_pin)
    else:
        # Match exact or suffix net name (e.g. "I2C_SCL" matches "/I2C_SCL")
        for n in nets:
            if n == start or n.lstrip("/") == start.lstrip("/") or n.endswith("/" + start.lstrip("/")):
                start_net = n
                break

    if not start_net or start_net not in nets:
        raise KeyError(f"Start pin/net {start!r} not found in circuit graph.")

    visited_nets: set[str] = {start_net}
    visited_comps: set[str] = set()
    queue: list[tuple[str, int]] = [(start_net, 0)]
    hops: list[dict[str, Any]] = []
    shunts: list[dict[str, Any]] = []
    endpoints: list[dict[str, str]] = []

    while queue:
        cur_net, depth = queue.pop(0)
        for nd in nets.get(cur_net, []):
            ref = nd["ref"]
            comp = comps.get(ref)
            if not comp:
                continue
            if _is_series_pass_through(comp):
                if ref in visited_comps:
                    continue
                other_pins = [(p, n) for p, n in comp["pins"].items() if p != nd["pin"]]
                if not other_pins:
                    continue
                other_pin, other_net = other_pins[0]
                if is_power_rail(other_net):
                    shunts.append({
                        "net": cur_net,
                        "ref": ref,
                        "value": comp["value"],
                        "to_rail": other_net,
                        "dnp": comp["dnp"],
                    })
                    continue
                if depth < max_hops and other_net not in visited_nets:
                    visited_comps.add(ref)
                    visited_nets.add(other_net)
                    hops.append({
                        "from_net": cur_net,
                        "via": f"{ref} ({comp['value']})",
                        "to_net": other_net,
                        "dnp": comp["dnp"],
                    })
                    queue.append((other_net, depth + 1))
            else:
                endpoints.append({
                    "net": cur_net,
                    "ref": ref,
                    "value": comp["value"],
                    "pin": nd["pin"],
                    "pin_name": nd["pin_name"],
                    "pin_type": nd["pin_type"],
                })

    return {
        "start": start,
        "start_net": start_net,
        "nets_traversed": sorted(visited_nets),
        "series_hops": hops,
        "shunt_branches": shunts,
        "endpoints": endpoints,
    }


def extract_power_tree(sch_or_net: str | Path) -> dict[str, Any]:
    """Extract all power rails, inter-rail power devices/filters, powered ICs, and decoupling totals."""
    g = load_circuit_graph(sch_or_net)
    comps, nets = g["components"], g["nets"]

    rails: dict[str, dict[str, Any]] = {}
    for nname, nodes in nets.items():
        if not is_power_rail(nname) or is_gnd_net(nname):
            continue
        ics: list[str] = []
        decoupling_caps: list[dict[str, Any]] = []
        total_uF = 0.0
        for nd in nodes:
            ref = nd["ref"]
            c = comps.get(ref)
            if not c:
                continue
            if ref.startswith(("U", "Y")):
                tag = f"{ref} ({c['value']})"
                if tag not in ics:
                    ics.append(tag)
            elif ref.startswith("C") and len(c["pins"]) == 2:
                other_nets = [nn for pp, nn in c["pins"].items() if pp != nd["pin"]]
                if other_nets and is_gnd_net(other_nets[0]):
                    val_f = parse_eng_value(c["value"])
                    if val_f is not None:
                        total_uF += val_f * 1e6
                    decoupling_caps.append({"ref": ref, "value": c["value"], "footprint": c["footprint"]})
        rails[nname] = {
            "nominal_v": infer_rail_voltage(nname),
            "powered_ics": sorted(ics),
            "decoupling_count": len(decoupling_caps),
            "total_decoupling_uF": round(total_uF, 3),
            "decoupling_caps": decoupling_caps,
        }

    # Find inter-rail links (LDOs, eFuses, ideal diodes, ferrite beads, 0R links connecting two non-GND power rails)
    rail_links: list[dict[str, Any]] = []
    for ref, c in comps.items():
        non_gnd_rails = sorted({n for n in c["pins"].values() if is_power_rail(n) and not is_gnd_net(n)})
        if len(non_gnd_rails) >= 2:
            rail_links.append({
                "ref": ref,
                "value": c["value"],
                "rails": non_gnd_rails,
            })

    return {
        "source": g["source"],
        "rail_count": len(rails),
        "rails": rails,
        "inter_rail_links": sorted(rail_links, key=lambda x: x["ref"]),
    }


def detect_subcircuits(sch_or_net: str | Path) -> dict[str, Any]:
    """Pattern-detect resistor dividers, RC low-pass filters, LED chains, and pull-up/pull-down resistors."""
    g = load_circuit_graph(sch_or_net)
    comps, nets = g["components"], g["nets"]

    resistors = {r: c for r, c in comps.items() if r.startswith("R") and len(c["pins"]) == 2}
    caps = {r: c for r, c in comps.items() if r.startswith("C") and len(c["pins"]) == 2}
    diodes = {r: c for r, c in comps.items() if r.startswith("D") and len(c["pins"]) == 2}

    dividers: list[dict[str, Any]] = []
    divider_refs: set[str] = set()
    rc_filters: list[dict[str, Any]] = []
    led_chains: list[dict[str, Any]] = []
    led_r_refs: set[str] = set()
    pullups: list[dict[str, Any]] = []
    pulldowns: list[dict[str, Any]] = []

    # 1. Detect resistor dividers on any non-power mid-node
    for nname, nodes in nets.items():
        if is_power_rail(nname):
            continue
        r_on_net = [nd["ref"] for nd in nodes if nd["ref"] in resistors]
        if len(r_on_net) >= 2:
            top_rs, bot_rs = [], []
            for rr in r_on_net:
                other = [nn for nn in resistors[rr]["pins"].values() if nn != nname]
                if not other:
                    continue
                onet = other[0]
                if is_gnd_net(onet):
                    bot_rs.append((rr, onet))
                else:
                    top_rs.append((rr, onet))
            for rt, tnet in top_rs:
                for rb, bnet in bot_rs:
                    rv_t = parse_eng_value(resistors[rt]["value"])
                    rv_b = parse_eng_value(resistors[rb]["value"])
                    ratio = round(rv_b / (rv_t + rv_b), 4) if (rv_t and rv_b and (rv_t + rv_b) > 0) else None
                    vin = infer_rail_voltage(tnet)
                    vout = round(vin * ratio, 4) if (vin is not None and ratio is not None) else None
                    dividers.append({
                        "mid_net": nname,
                        "r_top": f"{rt} ({resistors[rt]['value']})",
                        "r_bot": f"{rb} ({resistors[rb]['value']})",
                        "top_rail": tnet,
                        "ratio": ratio,
                        "v_out_est_V": vout,
                    })
                    divider_refs.update([rt, rb])

    # 2. Detect LED chains (R in series with LED to GND)
    for dref, dc in diodes.items():
        if "LED" not in dc["lib_id"].upper() and "LED" not in dc["value"].upper() and "PWR_" not in dc["value"].upper():
            continue
        dnets = list(dc["pins"].values())
        gnd_side = [n for n in dnets if is_gnd_net(n)]
        sig_side = [n for n in dnets if not is_gnd_net(n)]
        if gnd_side and sig_side:
            mid = sig_side[0]
            for nd in nets.get(mid, []):
                rref = nd["ref"]
                if rref in resistors:
                    other = [nn for nn in resistors[rref]["pins"].values() if nn != mid]
                    if other:
                        src_net = other[0]
                        rv = parse_eng_value(resistors[rref]["value"])
                        vsrc = infer_rail_voltage(src_net)
                        i_ma = round(((vsrc - 2.0) / rv) * 1000.0, 2) if (rv and rv > 0 and vsrc and vsrc > 2.0) else None
                        led_chains.append({
                            "led": f"{dref} ({dc['value']})",
                            "resistor": f"{rref} ({resistors[rref]['value']})",
                            "source_net": src_net,
                            "i_led_est_mA": i_ma,
                        })
                        led_r_refs.add(rref)

    # 3. Detect RC low-pass filters (series R feeding a signal node with a shunt C to GND)
    for nname, nodes in nets.items():
        if is_power_rail(nname):
            continue
        shunt_caps = []
        for nd in nodes:
            cref = nd["ref"]
            if cref in caps:
                other = [nn for nn in caps[cref]["pins"].values() if nn != nname]
                if other and is_gnd_net(other[0]):
                    shunt_caps.append(cref)
        if not shunt_caps:
            continue
        for nd in nodes:
            rref = nd["ref"]
            if rref in resistors and rref not in divider_refs and rref not in led_r_refs:
                rv = parse_eng_value(resistors[rref]["value"])
                if not rv or rv <= 0:
                    continue
                for cref in shunt_caps:
                    cv = parse_eng_value(caps[cref]["value"])
                    if cv and cv > 0:
                        fc = round(1.0 / (2.0 * math.pi * rv * cv), 2)
                        rc_filters.append({
                            "node": nname,
                            "resistor": f"{rref} ({resistors[rref]['value']})",
                            "capacitor": f"{cref} ({caps[cref]['value']})",
                            "fc_Hz": fc,
                        })

    # 4. Detect pull-up and pull-down resistors
    for rref, rc in resistors.items():
        if rref in divider_refs or rref in led_r_refs:
            continue
        pvals = list(rc["pins"].values())
        if len(pvals) != 2:
            continue
        n1, n2 = pvals[0], pvals[1]
        if is_power_rail(n1) == is_power_rail(n2):
            continue
        rail, sig = (n1, n2) if is_power_rail(n1) else (n2, n1)
        if is_gnd_net(rail):
            pulldowns.append({"ref": rref, "value": rc["value"], "net": sig, "rail": rail})
        else:
            pullups.append({"ref": rref, "value": rc["value"], "net": sig, "rail": rail})

    return {
        "source": g["source"],
        "dividers": dividers,
        "rc_filters": rc_filters,
        "led_chains": led_chains,
        "pullups": pullups,
        "pulldowns": pulldowns,
    }


def map_sheet_interfaces(root_sch_path: str | Path) -> dict[str, Any]:
    """Build inter-sheet global/hierarchical label map and flag orphaned globals or multi-driver conflicts."""
    root_p = Path(root_sch_path).resolve()
    sheets = collect_hierarchy_sheets(root_p)

    global_map: dict[str, list[dict[str, str]]] = {}
    hier_map: dict[str, list[dict[str, str]]] = {}

    for sp in sheets:
        tree = parse(sp.read_text(encoding="utf-8"))
        for gl in children(tree, "global_label"):
            name = value(gl[1])
            shp_n = children(gl, "shape")
            shp = str(shp_n[0][1]) if shp_n else "bidirectional"
            global_map.setdefault(name, []).append({"sheet": sp.name, "shape": shp})
        for hl in children(tree, "hierarchical_label"):
            name = value(hl[1])
            shp_n = children(hl, "shape")
            shp = str(shp_n[0][1]) if shp_n else "bidirectional"
            hier_map.setdefault(name, []).append({"sheet": sp.name, "shape": shp})

    orphaned_globals = sorted([n for n, occ in global_map.items() if len({o["sheet"] for o in occ}) == 1])
    multi_output_globals = sorted([
        n for n, occ in global_map.items()
        if sum(1 for o in occ if o["shape"] == "output") > 1
    ])

    return {
        "root_sch": str(root_p),
        "sheet_count": len(sheets),
        "sheets": [s.name for s in sheets],
        "global_net_count": len(global_map),
        "hierarchical_net_count": len(hier_map),
        "orphaned_global_labels": orphaned_globals,
        "multi_output_global_labels": multi_output_globals,
        "global_interfaces": {k: v for k, v in sorted(global_map.items())},
        "hierarchical_interfaces": {k: v for k, v in sorted(hier_map.items())},
    }
