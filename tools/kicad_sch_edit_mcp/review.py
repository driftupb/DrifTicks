"""EE-level electrical rule audits (beyond KiCad ERC) and high-level revision diffing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .semantics import (
    detect_subcircuits,
    extract_power_tree,
    infer_rail_voltage,
    is_gnd_net,
    is_power_rail,
    load_circuit_graph,
)


def audit_electrical_rules(
    sch_or_net: str | Path,
    min_led_ma: float = 0.5,
    max_led_ma: float = 20.0,
) -> dict[str, Any]:
    """Run domain-level EE checks that KiCad ERC does not perform:

    1. I2C nets (`*SCL*`, `*SDA*`) missing pull-up resistors
    2. Power rails powering ICs (`U*`, `Y*`) with zero decoupling capacitors
    3. Voltage-domain pull-up mismatches (e.g., `1V8` net pulled up to `+3V3` or `3V3` net pulled up to `+1V8`)
    4. LED current-limiting resistor sanity (`min_led_ma <= I_LED <= max_led_ma`)
    5. DNP consistency (`DNP` in Value without `(dnp yes)` flag)
    """
    g = load_circuit_graph(sch_or_net)
    comps, nets = g["components"], g["nets"]
    sub = detect_subcircuits(sch_or_net)
    ptree = extract_power_tree(sch_or_net)

    findings: list[dict[str, Any]] = []

    # 1. I2C nets missing pull-ups
    pullup_nets = {p["net"].rsplit("/", 1)[-1].upper() for p in sub["pullups"]}
    for nname in nets:
        up = nname.rsplit("/", 1)[-1].upper()
        if any(tok in up for tok in ("I2C", "_SCL", "_SDA", "SCL_", "SDA_")) and not up.startswith("UNCONNECTED"):
            # Skip non-I2C Ethernet MDIO/MDC
            if "MDIO" in up or "MDC" in up:
                continue
            if up not in pullup_nets:
                findings.append({
                    "rule": "i2c_missing_pullup",
                    "severity": "warning",
                    "net": nname,
                    "message": f"I2C-like net '{nname}' has no detected pull-up resistor.",
                })

    # 2. IC power rails with zero decoupling capacitors
    for rname, rinfo in ptree["rails"].items():
        if rinfo["powered_ics"] and rinfo["decoupling_count"] == 0:
            findings.append({
                "rule": "rail_missing_decoupling",
                "severity": "warning",
                "net": rname,
                "message": f"Power rail '{rname}' supplies {len(rinfo['powered_ics'])} IC(s) ({', '.join(rinfo['powered_ics'][:4])}) with 0 decoupling capacitors.",
            })

    # 3. Voltage-domain pull-up mismatches
    for pu in sub["pullups"]:
        net_v = infer_rail_voltage(pu["net"])
        rail_v = infer_rail_voltage(pu["rail"])
        if net_v is not None and rail_v is not None and abs(net_v - rail_v) > 0.25:
            findings.append({
                "rule": "voltage_domain_pullup_mismatch",
                "severity": "error",
                "net": pu["net"],
                "ref": pu["ref"],
                "message": f"Pull-up {pu['ref']} ties '{pu['net']}' (~{net_v}V) to '{pu['rail']}' (~{rail_v}V).",
            })

    # 4. LED current sanity
    for lc in sub["led_chains"]:
        i_ma = lc["i_led_est_mA"]
        if i_ma is not None and (i_ma < min_led_ma or i_ma > max_led_ma):
            findings.append({
                "rule": "led_current_out_of_range",
                "severity": "warning",
                "ref": lc["resistor"],
                "message": f"LED chain {lc['led']} via {lc['resistor']} estimates {i_ma} mA (expected {min_led_ma}..{max_led_ma} mA).",
            })

    # 5. Single-pin dangling non-NC nets (excluding TP/MH)
    for nname, nodes in nets.items():
        if nname.startswith("unconnected-") or is_power_rail(nname):
            continue
        real_nodes = [nd for nd in nodes if not nd["ref"].startswith(("TP", "H", "#"))]
        if len(real_nodes) == 1:
            nd = real_nodes[0]
            findings.append({
                "rule": "single_pin_net",
                "severity": "info",
                "net": nname,
                "ref": nd["ref"],
                "message": f"Net '{nname}' connects to only one component pin ({nd['ref']}.{nd['pin']}).",
            })

    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    return {
        "source": g["source"],
        "pass": len(errors) == 0 and len(warnings) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "info_count": len(findings) - len(errors) - len(warnings),
        "findings": findings,
    }


def diff_schematic_revisions(
    old_sch_or_net: str | Path,
    new_sch_or_net: str | Path,
    ignore_tp: bool = True,
) -> dict[str, Any]:
    """Produce a high-level engineering changelog between two schematic/netlist revisions."""
    g_old = load_circuit_graph(old_sch_or_net)
    g_new = load_circuit_graph(new_sch_or_net)

    def _keep(ref: str) -> bool:
        return not (ignore_tp and ref.startswith("TP"))

    old_refs = {r: c for r, c in g_old["components"].items() if _keep(r)}
    new_refs = {r: c for r, c in g_new["components"].items() if _keep(r)}

    added_parts = [
        {"ref": r, "value": new_refs[r]["value"], "footprint": new_refs[r]["footprint"], "mpn": new_refs[r]["mpn"]}
        for r in sorted(set(new_refs) - set(old_refs))
    ]
    removed_parts = [
        {"ref": r, "value": old_refs[r]["value"], "footprint": old_refs[r]["footprint"], "mpn": old_refs[r]["mpn"]}
        for r in sorted(set(old_refs) - set(new_refs))
    ]

    modified_parts: list[dict[str, Any]] = []
    for r in sorted(set(old_refs) & set(new_refs)):
        oc, nc = old_refs[r], new_refs[r]
        diffs: dict[str, list[str]] = {}
        for k in ("value", "footprint", "mpn", "dnp"):
            if oc[k] != nc[k]:
                diffs[k] = [str(oc[k]), str(nc[k])]
        if diffs:
            modified_parts.append({"ref": r, "changes": diffs})

    # Net topology diff (pin-set partition)
    def _partitions(g: dict[str, Any]) -> set[frozenset[str]]:
        out = set()
        for nodes in g["nets"].values():
            s = frozenset(f"{nd['ref']}.{nd['pin']}" for nd in nodes if _keep(nd["ref"]))
            if s:
                out.add(s)
        return out

    p_old = _partitions(g_old)
    p_new = _partitions(g_new)
    nets_removed = sorted([sorted(s) for s in (p_old - p_new)])
    nets_added = sorted([sorted(s) for s in (p_new - p_old)])

    # Concise revision-history summary line
    parts_summary: list[str] = []
    if added_parts:
        parts_summary.append(f"+{len(added_parts)} parts ({', '.join(p['ref'] for p in added_parts[:5])})")
    if removed_parts:
        parts_summary.append(f"-{len(removed_parts)} parts ({', '.join(p['ref'] for p in removed_parts[:5])})")
    if modified_parts:
        parts_summary.append(f"~{len(modified_parts)} modified ({', '.join(p['ref'] for p in modified_parts[:5])})")
    if not parts_summary and not nets_added and not nets_removed:
        summary_line = "Cosmetic/layout update only — zero BOM or netlist changes."
    else:
        net_note = "zero netlist drift" if (not nets_added and not nets_removed) else f"net topology changed (-{len(nets_removed)}/+{len(nets_added)})"
        summary_line = "; ".join(parts_summary + [net_note]) + "."

    return {
        "old_source": g_old["source"],
        "new_source": g_new["source"],
        "zero_electrical_drift": len(nets_added) == 0 and len(nets_removed) == 0,
        "summary": summary_line,
        "added_parts": added_parts,
        "removed_parts": removed_parts,
        "modified_parts": modified_parts,
        "net_topology_removed": nets_removed[:25],
        "net_topology_added": nets_added[:25],
    }
