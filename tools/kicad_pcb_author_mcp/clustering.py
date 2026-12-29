"""Stage 1: Functional cluster partitioning around active ICs/connectors and
VF2 structural graph isomorphism for identical/replicated circuit block detection.

Works on BOTH:
- An existing `.kicad_pcb` (via `extract_rich_board`), and
- A KiCad schematic `.kicad_sch` (via `kicad-cli sch export netlist`, read-only staged in `%TEMP%`)
  so agents can inspect clusters & repeated channels before PCB layout even begins.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import networkx as nx
from networkx.algorithms import isomorphism

from tools.kicad_pcb_mcp.geometry import is_power_or_gnd_net

from .pcbnew_ops import extract_rich_board

_ANCHOR_PREFIXES = ("U", "IC", "J", "P", "T", "M", "Y", "X")
_PASSIVE_PREFIXES = ("R", "C", "L", "FB", "D", "Q", "TP", "JP", "F", "RV", "RN", "Z")
_MECHANICAL_PREFIXES = ("H", "MH", "FID", "MP", "NT")


def _ref_prefix(ref: str) -> str:
    m = re.match(r"^([A-Za-z_]+)", ref or "")
    return m.group(1).upper() if m else ""


def _natural_key(ref: str) -> tuple[str, int, str]:
    m = re.match(r"^([A-Za-z_]+)(\d+)(.*)$", ref or "")
    if m:
        return (m.group(1), int(m.group(2)), m.group(3))
    return (ref or "", 0, "")


def _is_gnd_net(net: str) -> bool:
    leaf = (net or "").rsplit("/", 1)[-1].upper()
    return bool(re.match(r"^(?:A|D|P|CHASSIS_?)?GND\d*$|^VSS\w*$", leaf))


def _is_decoupling_cap(fp: dict[str, Any]) -> tuple[bool, str | None]:
    """Return `(True, rail_net)` if footprint is a 2-pin capacitor bridging a power rail to GND."""
    if _ref_prefix(fp["ref"]) != "C":
        return (False, None)
    nets = [p["net"] for p in fp.get("pads", []) if p.get("net")]
    uniq = sorted(set(nets))
    if len(uniq) != 2:
        return (False, None)
    a, b = uniq
    if _is_gnd_net(a) and is_power_or_gnd_net(b) and not _is_gnd_net(b):
        return (True, b)
    if _is_gnd_net(b) and is_power_or_gnd_net(a) and not _is_gnd_net(a):
        return (True, a)
    return (False, None)


def _load_netlist_components(sch_path: str | Path) -> list[dict[str, Any]]:
    """Convert a `.kicad_sch` (via read-only TEMP netlist export) into a board-like component list."""
    from tools.kicad_common.kicad_env import run_kicad_cli, stage_kicad_project
    from tools.kicad_common.sexp import children, find_child, get_val, parse_unquoted

    sch = Path(sch_path).expanduser().resolve()
    if not sch.is_file():
        raise FileNotFoundError(f"Schematic not found: {sch}")

    with stage_kicad_project(sch) as (staged_sch, stage_dir):
        net_file = stage_dir / "exported.net"
        run_kicad_cli(["sch", "export", "netlist", "--output", str(net_file), str(staged_sch)])
        tree = parse_unquoted(net_file.read_text(encoding="utf-8", errors="replace"))

    comps_node = find_child(tree, "components")
    nets_node = find_child(tree, "nets")

    comp_map: dict[str, dict[str, Any]] = {}
    if comps_node:
        for c in children(comps_node, "comp"):
            ref = get_val(c, "ref") or ""
            if not ref:
                continue
            val = get_val(c, "value") or ""
            fp = get_val(c, "footprint") or ""
            fp_short = fp.rsplit(":", 1)[-1] if ":" in fp else fp
            sp = find_child(c, "sheetpath")
            sheet_names = get_val(sp, "names") if sp else ""
            sheet_file = ""
            for prop in children(c, "property"):
                if get_val(prop, "name") == "Sheetfile":
                    sheet_file = get_val(prop, "value") or ""
            comp_map[ref] = {
                "ref": ref,
                "value": val,
                "fp_id": fp_short,
                "layer": "F.Cu",
                "x": 0.0,
                "y": 0.0,
                "rot_deg": 0.0,
                "sheet_file": sheet_file,
                "sheet_path": sheet_names or "",
                "pads": [],
            }

    if nets_node:
        for n in children(nets_node, "net"):
            nname = get_val(n, "name") or ""
            for nd in children(n, "node"):
                ref = get_val(nd, "ref") or ""
                pin = get_val(nd, "pin") or ""
                if ref in comp_map:
                    comp_map[ref]["pads"].append({"num": pin, "net": nname, "x": 0.0, "y": 0.0})

    return sorted(comp_map.values(), key=lambda f: _natural_key(f["ref"]))


def _normalize_value_signature(ref: str, value: str, fp_id: str) -> str:
    """Create a canonical component signature for VF2 isomorphism matching."""
    pref = _ref_prefix(ref)
    val_clean = re.sub(r"\s+", " ", (value or "").strip()).upper()
    # Normalize channel-specific connector/TP labels (e.g. CH1_TERM -> CH*_TERM)
    val_clean = re.sub(r"CH\d+", "CH*", val_clean)
    return f"{pref}|{fp_id}|{val_clean}"


def _build_cluster_bipartite_graph(
    refs: list[str],
    fp_by_ref: dict[str, dict[str, Any]],
) -> nx.Graph:
    """Build a labeled component-net bipartite graph for exact VF2 structural isomorphism."""
    ref_set = set(refs)
    g = nx.Graph()
    net_members: dict[str, list[tuple[str, str]]] = defaultdict(list)

    for ref in refs:
        fp = fp_by_ref[ref]
        g.add_node(
            f"C:{ref}",
            kind="comp",
            sig=_normalize_value_signature(ref, fp["value"], fp["fp_id"]),
            ref=ref,
        )
        for pad in fp.get("pads", []):
            net = pad.get("net") or ""
            if net:
                net_members[net].append((ref, str(pad.get("num", ""))))

    for net, endpoints in net_members.items():
        if not endpoints:
            continue
        is_pwr = is_power_or_gnd_net(net)
        # Global power rails keep their exact rail name; internal/signal nets are structural
        leaf = net.rsplit("/", 1)[-1]
        if is_pwr:
            nsig = f"PWR:{leaf.upper()}"
        else:
            # Count how many external vs internal pins touch this net
            nsig = f"SIG:deg{len(endpoints)}"
        nid = f"N:{net}"
        g.add_node(nid, kind="net", sig=nsig, net=net)
        for ref, pnum in endpoints:
            if ref in ref_set:
                # For symmetric 2-pin passives (R, C, L, FB), pin 1/2 are interchangeable
                pref = _ref_prefix(ref)
                edge_pin = "*" if pref in ("R", "C", "L", "FB") else pnum
                g.add_edge(f"C:{ref}", nid, pin=edge_pin)
    return g


def detect_isomorphic_blocks(
    clusters: list[dict[str, Any]],
    fp_by_ref: dict[str, dict[str, Any]],
    min_components: int = 3,
) -> list[dict[str, Any]]:
    """Detect structurally identical clusters via exact VF2 graph isomorphism.

    Returns groups of identical blocks with canonical source cluster and exact
    `ref_map` (`source_ref -> target_ref`) ready for `replicate_cluster_layout`.
    """
    candidates = [c for c in clusters if len(c["members"]) >= min_components]
    graphs: dict[str, nx.Graph] = {
        c["cluster_id"]: _build_cluster_bipartite_graph(c["members"], fp_by_ref)
        for c in candidates
    }
    sigs: dict[str, tuple[int, tuple[tuple[str, int], ...]]] = {}
    for c in candidates:
        cnt = Counter(
            _normalize_value_signature(r, fp_by_ref[r]["value"], fp_by_ref[r]["fp_id"])
            for r in c["members"]
        )
        sigs[c["cluster_id"]] = (len(c["members"]), tuple(sorted(cnt.items())))

    visited: set[str] = set()
    iso_families: list[dict[str, Any]] = []

    def _node_match(n1: dict[str, Any], n2: dict[str, Any]) -> bool:
        return n1.get("kind") == n2.get("kind") and n1.get("sig") == n2.get("sig")

    def _edge_match(e1: dict[str, Any], e2: dict[str, Any]) -> bool:
        return e1.get("pin") == e2.get("pin")

    for i, c_src in enumerate(candidates):
        sid = c_src["cluster_id"]
        if sid in visited:
            continue
        matches: list[dict[str, Any]] = []
        for j in range(i + 1, len(candidates)):
            c_tgt = candidates[j]
            tid = c_tgt["cluster_id"]
            if tid in visited:
                continue
            if sigs[sid] != sigs[tid]:
                continue
            gm = isomorphism.GraphMatcher(
                graphs[sid],
                graphs[tid],
                node_match=_node_match,
                edge_match=_edge_match,
            )
            if gm.is_isomorphic():
                mapping = gm.mapping
                ref_map = {
                    k[2:]: v[2:]
                    for k, v in mapping.items()
                    if k.startswith("C:") and v.startswith("C:")
                }
                matches.append(
                    {
                        "target_cluster_id": tid,
                        "target_anchor": c_tgt["anchor_ref"],
                        "ref_map": dict(sorted(ref_map.items(), key=lambda kv: _natural_key(kv[0]))),
                    }
                )
                visited.add(tid)

        if matches:
            visited.add(sid)
            iso_families.append(
                {
                    "family_id": f"ISO_{c_src['anchor_ref']}",
                    "canonical_cluster_id": sid,
                    "canonical_anchor": c_src["anchor_ref"],
                    "component_count": len(c_src["members"]),
                    "instance_count": 1 + len(matches),
                    "replicates": matches,
                }
            )

    return iso_families


def extract_clusters_and_blocks(
    path: str | Path,
    max_hops: int = 2,
    min_iso_components: int = 3,
    include_decoupling_bindings: bool = True,
    intent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Partition a `.kicad_pcb` or `.kicad_sch` into anchor-IC functional clusters,
    bind decoupling capacitors to target IC power pins, and detect isomorphic blocks.

    Returns a declarative JSON Placement Spec that an LLM can inspect/refine before
    calling `solve_local_cluster` and `solve_floorplan`.
    """
    p = Path(path).expanduser().resolve()
    suf = p.suffix.lower()
    has_coords = False
    if suf == ".kicad_pcb":
        rich = extract_rich_board(p)
        footprints = rich["footprints"]
        has_coords = True
    elif suf == ".kicad_sch":
        footprints = _load_netlist_components(p)
    else:
        raise ValueError(f"Expected `.kicad_pcb` or `.kicad_sch`, got: {p.name}")

    fp_by_ref = {fp["ref"]: fp for fp in footprints if fp.get("ref")}
    for fp in fp_by_ref.values():
        if has_coords and fp.get("sheet_path"):
            fp["sheet_path"] = fp["sheet_path"].rsplit("/", 1)[0] + "/"
        fp["pads"] = [p for p in fp["pads"] if p["num"]]

    # 1. Classify anchors vs passives vs mechanicals
    anchors: list[str] = []
    passives: list[str] = []
    mechanicals: list[str] = []
    for ref, fp in sorted(fp_by_ref.items(), key=lambda kv: _natural_key(kv[0])):
        pref = _ref_prefix(ref)
        if pref in _MECHANICAL_PREFIXES:
            mechanicals.append(ref)
        elif pref in _ANCHOR_PREFIXES or len(fp.get("pads", [])) >= 4:
            # Exclude 4-pin tactile switches/LEDs if they are purely passive? Keep >=4-pad ICs/connectors as anchors
            if pref in _PASSIVE_PREFIXES and len(fp.get("pads", [])) <= 4:
                passives.append(ref)
            else:
                anchors.append(ref)
        else:
            passives.append(ref)

    # 2. Build signal-net adjacency (ignoring global power/GND nets)
    net_to_refs: dict[str, set[str]] = defaultdict(set)
    for ref, fp in fp_by_ref.items():
        for pad in fp.get("pads", []):
            net = pad.get("net") or ""
            if not net:
                continue
            if not is_power_or_gnd_net(net):
                net_to_refs[net].add(ref)

    comp_adj: dict[str, set[str]] = defaultdict(set)
    for net, rset in net_to_refs.items():
        for r in rset:
            comp_adj[r].update(rset - {r})

    # 3. Assign each passive to its primary anchor IC/connector
    anchor_set = set(anchors)
    cluster_members: dict[str, list[str]] = {a: [a] for a in anchors}
    decoupling_bindings: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unassigned_passives: list[str] = []

    from .intent import compile_intent, supply_bindings
    owners, links = compile_intent(fp_by_ref, intent)
    if set(owners) - set(passives) or set(owners.values()) - anchor_set:
        raise ValueError("Ownership requires passive -> anchor")
    assigned = supply_bindings(fp_by_ref, passives, anchors, owners)
    deferred = []
    for pref_ref in passives:
        fp = fp_by_ref[pref_ref]
        if pref_ref in assigned:
            binding = assigned[pref_ref]
            a = binding["target_ic"]
            cluster_members[a].append(pref_ref)
            if include_decoupling_bindings:
                decoupling_bindings[a].append(binding)
            continue
        if pref_ref in owners:
            cluster_members[owners[pref_ref]].append(pref_ref)
            continue
        if (intent or {}).get("defer_test_points") and _ref_prefix(pref_ref) == "TP":
            deferred.append(pref_ref)
            continue

        # Signal-graph BFS up to `max_hops` to find nearest anchor(s)
        visited_bfs = {pref_ref}
        frontier = {pref_ref}
        found_anchors: list[tuple[int, str]] = []
        for hop in range(1, max_hops + 1):
            nxt: set[str] = set()
            for cur in frontier:
                for nb in comp_adj.get(cur, ()):
                    if nb in visited_bfs:
                        continue
                    visited_bfs.add(nb)
                    if nb in anchor_set:
                        found_anchors.append((hop, nb))
                    else:
                        nxt.add(nb)
            if found_anchors:
                break
            frontier = nxt

        if found_anchors:
            def _sig_score(item: tuple[int, str]):
                hop, a = item
                afp = fp_by_ref[a]
                same_sheet = 0 if (fp.get("sheet_path") and fp.get("sheet_path") == afp.get("sheet_path")) else 1
                # Prefer smaller local ICs over giant central MCU/headers when tied on hop distance
                # (passives on an ADC/PHY/op-amp belong to that local IC, not the 144-pin MCU!)
                n_pads = len(afp.get("pads", []))
                is_mega = 1 if n_pads >= 60 else 0
                same_file = bool(fp.get("sheet_file") and fp["sheet_file"] == afp.get("sheet_file"))
                return (hop, not same_file, same_sheet, is_mega, n_pads, _natural_key(a))

            _, best_a = min(found_anchors, key=_sig_score)
            cluster_members[best_a].append(pref_ref)
        else:
            unassigned_passives.append(pref_ref)

    # 4. Also detect sheet-level multi-IC subcircuit blocks (e.g., daq-shield-rev-2's 4x identical channel sheets!)
    sheet_groups: dict[str, list[str]] = defaultdict(list)
    for ref, fp in fp_by_ref.items():
        if ref in mechanicals:
            continue
        sp = fp.get("sheet_path") or ""
        # Group by parent hierarchical sheet path (strip leaf component UUID on PCB paths)
        if sp.count("/") >= 2:
            parent_sheet = sp.rsplit("/", 1)[0]
            if parent_sheet and parent_sheet != "/":
                sheet_groups[parent_sheet].append(ref)

    clusters_out: list[dict[str, Any]] = []
    for a in sorted(anchors, key=_natural_key):
        members = sorted(cluster_members[a], key=_natural_key)
        afp = fp_by_ref[a]
        clusters_out.append(
            {
                "cluster_id": f"CL_{a}",
                "anchor_ref": a,
                "anchor_value": afp["value"],
                "anchor_fp": afp["fp_id"],
                "anchor_pad_count": len(afp.get("pads", [])),
                "sheet_file": afp.get("sheet_file", ""),
                "sheet_path": afp.get("sheet_path", ""),
                "member_count": len(members),
                "members": members,
                "passives": [m for m in members if m != a],
                "decoupling_bindings": decoupling_bindings.get(a, []),
            }
        )

    # Detect isomorphic clusters (single-IC clusters)
    iso_clusters = detect_isomorphic_blocks(clusters_out, fp_by_ref, min_components=min_iso_components)

    # Also detect isomorphic hierarchical sheet blocks (multi-IC channels like CH1..CH4!)
    sheet_clusters_pseudo: list[dict[str, Any]] = []
    for spath, refs in sorted(sheet_groups.items()):
        if len(refs) < min_iso_components:
            continue
        # Pick primary IC/connector in sheet as representative anchor
        sheet_anchors = [r for r in sorted(refs, key=_natural_key) if r in anchor_set]
        rep_anchor = sheet_anchors[0] if sheet_anchors else sorted(refs, key=_natural_key)[0]
        sheet_clusters_pseudo.append(
            {
                "cluster_id": f"SHEET_{spath}",
                "anchor_ref": rep_anchor,
                "members": sorted(refs, key=_natural_key),
            }
        )
    iso_sheets = detect_isomorphic_blocks(sheet_clusters_pseudo, fp_by_ref, min_components=min_iso_components)

    return {
        "source_file": str(p),
        "source_type": "pcb" if has_coords else "schematic",
        "total_components": len(fp_by_ref),
        "anchor_count": len(anchors),
        "cluster_count": len(clusters_out),
        "mechanical_refs": mechanicals,
        "deferred_refs": deferred,
        "links": links,
        "unassigned_passives": unassigned_passives,
        "clusters": clusters_out,
        "isomorphic_clusters": iso_clusters,
        "isomorphic_sheet_blocks": iso_sheets,
    }
