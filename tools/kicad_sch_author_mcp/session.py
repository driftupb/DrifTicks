"""Stateful multi-sheet KiCad 10 schematic authoring session & batched block executor.

Persists a clean JSON manifest alongside the project so sheets can be built incrementally,
reflowed via `move_block`, cross-referenced via `annotate_sheet_xrefs`, and regenerated
deterministically at any time.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from tools.kicad.compact_sch import clear_lib_cache, uid
from tools.kicad_common.kicad_env import find_kicad_share_dir
from tools.kicad_common.sexp import children, parse, value

from .primitives import EnhancedSchBuilder, PAPER_DIMS, set_netclasses, snap_grid


def _parse_sym_lib_table(project_dir: Path) -> dict[str, Path]:
    """Parse project `sym-lib-table` (resolving `${KIPRJMOD}`) into `{lib_name: Path}`."""
    tbl = project_dir / "sym-lib-table"
    mapping: dict[str, Path] = {}
    if not tbl.is_file():
        return mapping
    tree = parse(tbl.read_text(encoding="utf-8"))
    for lib_n in children(tree, "lib"):
        name_n = children(lib_n, "name")
        uri_n = children(lib_n, "uri")
        if not name_n or not uri_n:
            continue
        lname = value(name_n[0][1])
        uri = value(uri_n[0][1]).replace("${KIPRJMOD}", project_dir.resolve().as_posix())
        p = Path(uri)
        if p.is_file():
            mapping[lname] = p.resolve()
    return mapping


def _resolve_sym_lib_path(lib_name: str, project_dir: Path, extra_lib_dirs: list[Path]) -> Path:
    """Resolve a KiCad symbol library name (e.g. `Device`, `DrifTicks`) to its `.kicad_sym` path."""
    proj_map = _parse_sym_lib_table(project_dir)
    if lib_name in proj_map:
        return proj_map[lib_name]
    fname = f"{lib_name}.kicad_sym"
    for d in extra_lib_dirs:
        cand = d / fname
        if cand.is_file():
            return cand.resolve()
    builtin_dir = find_kicad_share_dir("symbols", "KICAD10_SYMBOL_DIR")
    cand = builtin_dir / fname
    if cand.is_file():
        return cand.resolve()
    raise FileNotFoundError(
        f"Symbol library {lib_name!r} not found in sym-lib-table, extra_lib_dirs, or KiCad built-ins ({builtin_dir})."
    )


def _offset_op(op: dict[str, Any], dx: float, dy: float) -> dict[str, Any]:
    """Return a copy of an op dict with all absolute coordinates shifted by `(dx, dy)`."""
    out = copy.deepcopy(op)
    kind = out.get("op", "")

    def _shift_xy(pt: Any) -> Any:
        if isinstance(pt, (list, tuple)) and len(pt) == 2 and all(isinstance(v, (int, float)) for v in pt):
            return [round(float(pt[0]) + dx, 4), round(float(pt[1]) + dy, 4)]
        return pt

    if "x" in out and isinstance(out["x"], (int, float)):
        out["x"] = round(float(out["x"]) + dx, 4)
    if "y" in out and isinstance(out["y"], (int, float)):
        out["y"] = round(float(out["y"]) + dy, 4)
    for k in ("x1", "x2", "channel_x_start", "start_x"):
        if k in out and isinstance(out[k], (int, float)):
            out[k] = round(float(out[k]) + dx, 4)
    for k in ("y1", "y2", "rail_y"):
        if k in out and isinstance(out[k], (int, float)):
            out[k] = round(float(out[k]) + dy, 4)
    for k in ("from", "to", "target", "at"):
        if k in out:
            out[k] = _shift_xy(out[k])
    if "points" in out and isinstance(out["points"], list):
        out["points"] = [_shift_xy(p) for p in out["points"]]
    if kind == "route_channel" and "routes" in out:
        for r in out["routes"]:
            if isinstance(r, dict):
                if "src" in r:
                    r["src"] = _shift_xy(r["src"])
                if "dst" in r:
                    r["dst"] = _shift_xy(r["dst"])
    return out


class AuthorSession:
    """Holds the full declarative state of a KiCad 10 multi-sheet schematic project."""

    def __init__(self, manifest: dict[str, Any]) -> None:
        self.manifest = manifest
        self.project_dir = Path(manifest["project_dir"]).resolve()
        self.project_name = str(manifest["project_name"])
        self.root_uuid = str(manifest["root_uuid"])
        self.extra_lib_dirs = [Path(p).resolve() for p in manifest.get("extra_lib_dirs", [])]
        # Runtime pin maps populated during replay: sheet_id -> {pin_key: (x, y)}
        self._pin_maps: dict[str, dict[str, tuple[float, float]]] = {}
        self._unit_registry: dict[str, dict[str, Any]] = {}
        self._sheet_builders: dict[str, EnhancedSchBuilder] = {}

    @property
    def manifest_path(self) -> Path:
        return self.project_dir / f".{self.project_name}.sch_author.json"

    def save_manifest(self) -> Path:
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path.write_text(json.dumps(self.manifest, indent=2) + "\n", encoding="utf-8")
        return self.manifest_path

    @classmethod
    def create(
        cls,
        project_dir: str | Path,
        project_name: str,
        extra_lib_dirs: list[str] | None = None,
        root_paper: str = "A3",
        root_title: str | None = None,
        rev: str = "1.0",
        company: str = "",
        date: str = "",
        comment1: str = "",
        comment2: str = "",
        create_lib_tables: bool = True,
    ) -> "AuthorSession":
        pdir = Path(project_dir).resolve()
        pdir.mkdir(parents=True, exist_ok=True)
        root_uuid = uid()

        # Ensure .kicad_pro exists
        pro_path = pdir / f"{project_name}.kicad_pro"
        if not pro_path.is_file():
            pro_path.write_text(
                json.dumps({"meta": {"filename": pro_path.name, "version": 1}, "net_settings": {}}, indent=2) + "\n",
                encoding="utf-8",
            )

        if create_lib_tables:
            for tbl_name, root_tag in (("sym-lib-table", "sym_lib_table"), ("fp-lib-table", "fp_lib_table")):
                tp = pdir / tbl_name
                if not tp.is_file():
                    tp.write_text(f"({root_tag}\n\t(version 7)\n)\n", encoding="utf-8")

        manifest: dict[str, Any] = {
            "version": 1,
            "project_dir": str(pdir),
            "project_name": project_name,
            "root_uuid": root_uuid,
            "extra_lib_dirs": [str(Path(d).resolve()) for d in (extra_lib_dirs or [])],
            "template": {
                "rev": rev,
                "company": company,
                "date": date,
                "comment1": comment1,
                "comment2": comment2,
                "accent_rgb": [204, 255, 0],
                "logos": [],
            },
            "sheets": {
                "root": {
                    "sheet_id": "root",
                    "filename": f"{project_name}.kicad_sch",
                    "title": root_title or project_name,
                    "paper": root_paper,
                    "page": 1,
                    "sheet_uuid": root_uuid,
                    "parent_sheet_id": None,
                    "instance_path": f"/{root_uuid}",
                    "blocks": {},
                    "block_order": [],
                    "subsheets": [],
                    "xrefs": [],
                }
            },
        }
        sess = cls(manifest)
        sess.save_manifest()
        return sess

    @classmethod
    def load(cls, manifest_path: str | Path) -> "AuthorSession":
        p = Path(manifest_path).resolve()
        data = json.loads(p.read_text(encoding="utf-8"))
        return cls(data)

    def register_project_lib(self, lib_name: str, sym_lib_path: Path) -> None:
        """Register a custom `.kicad_sym` library in project `sym-lib-table` if not already present."""
        tbl = self.project_dir / "sym-lib-table"
        try:
            rel = sym_lib_path.resolve().relative_to(self.project_dir.resolve()).as_posix()
            uri = f"${{KIPRJMOD}}/{rel}"
        except ValueError:
            uri = sym_lib_path.resolve().as_posix()

        entry = f'\t(lib (name "{lib_name}")(type "KiCad")(uri "{uri}")(options "")(descr ""))'
        if not tbl.is_file():
            tbl.write_text(f"(sym_lib_table\n\t(version 7)\n{entry}\n)\n", encoding="utf-8")
            return
        txt = tbl.read_text(encoding="utf-8")
        if f'(name "{lib_name}")' in txt:
            return
        idx = txt.rfind(")")
        if idx >= 0:
            tbl.write_text(txt[:idx].rstrip() + "\n" + entry + "\n)\n", encoding="utf-8")

    def set_template(
        self,
        rev: str | None = None,
        company: str | None = None,
        date: str | None = None,
        comment1: str | None = None,
        comment2: str | None = None,
        accent_rgb: list[int] | None = None,
        logos: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        tpl = self.manifest["template"]
        if rev is not None:
            tpl["rev"] = rev
        if company is not None:
            tpl["company"] = company
        if date is not None:
            tpl["date"] = date
        if comment1 is not None:
            tpl["comment1"] = comment1
        if comment2 is not None:
            tpl["comment2"] = comment2
        if accent_rgb is not None:
            tpl["accent_rgb"] = [int(c) for c in accent_rgb[:3]]
        if logos is not None:
            tpl["logos"] = logos
        self.save_manifest()
        return dict(tpl)

    def create_sheet(
        self,
        sheet_id: str,
        filename: str,
        title: str,
        paper: str = "A3",
        page: int | None = None,
        parent_sheet_id: str = "root",
        use_page_frame: bool = True,
    ) -> dict[str, Any]:
        if paper not in PAPER_DIMS:
            raise ValueError(f"Unsupported paper {paper!r}; choose from {list(PAPER_DIMS)}")
        sheets = self.manifest["sheets"]
        if parent_sheet_id not in sheets:
            raise KeyError(f"Parent sheet {parent_sheet_id!r} does not exist")
        if not filename.endswith(".kicad_sch"):
            filename = f"{filename}.kicad_sch"

        existing = sheets.get(sheet_id)
        sh_uuid = existing["sheet_uuid"] if existing else uid()
        parent_path = sheets[parent_sheet_id]["instance_path"]
        inst_path = f"{parent_path}/{sh_uuid}"
        page_num = page if page is not None else (existing["page"] if existing else len(sheets) + 1)

        sheets[sheet_id] = {
            "sheet_id": sheet_id,
            "filename": filename,
            "title": title,
            "paper": paper,
            "page": int(page_num),
            "sheet_uuid": sh_uuid,
            "parent_sheet_id": parent_sheet_id,
            "instance_path": inst_path,
            "use_page_frame": use_page_frame,
            "blocks": existing["blocks"] if existing else {},
            "block_order": existing["block_order"] if existing else [],
            "subsheets": existing["subsheets"] if existing else [],
            "xrefs": existing["xrefs"] if existing else [],
        }
        self.save_manifest()
        return {
            "sheet_id": sheet_id,
            "filename": filename,
            "page": int(page_num),
            "sheet_uuid": sh_uuid,
            "instance_path": inst_path,
        }

    def add_subsheet(
        self,
        parent_sheet_id: str,
        child_sheet_id: str,
        x: float,
        y: float,
        w: float,
        h: float,
        pins: list[dict[str, Any]] | None = None,
        fill_rgb: list[int] | None = None,
        border_rgb: list[int] | None = None,
        display_name: str | None = None,
    ) -> dict[str, Any]:
        sheets = self.manifest["sheets"]
        if parent_sheet_id not in sheets:
            raise KeyError(f"Parent sheet {parent_sheet_id!r} not found")
        if child_sheet_id not in sheets:
            raise KeyError(f"Child sheet {child_sheet_id!r} not found")

        child = sheets[child_sheet_id]
        parent = sheets[parent_sheet_id]
        # Ensure child's instance_path matches parent_sheet_id
        child["parent_sheet_id"] = parent_sheet_id
        child["instance_path"] = f"{parent['instance_path']}/{child['sheet_uuid']}"

        spec = {
            "child_sheet_id": child_sheet_id,
            "name": display_name or child["title"],
            "filename": child["filename"],
            "x": snap_grid(x),
            "y": snap_grid(y),
            "w": snap_grid(w),
            "h": snap_grid(h),
            "page": child["page"],
            "sheet_uuid": child["sheet_uuid"],
            "pins": pins or [],
            "fill_rgb": fill_rgb or [244, 248, 252],
            "border_rgb": border_rgb or [60, 100, 140],
        }
        parent["subsheets"] = [s for s in parent["subsheets"] if s["child_sheet_id"] != child_sheet_id] + [spec]
        self.save_manifest()
        pin_coords = self._replay_sheet(parent_sheet_id)["subsheet_pins"].get(child_sheet_id, {})
        return {"parent_sheet_id": parent_sheet_id, "child_sheet_id": child_sheet_id, "pins": pin_coords}

    def apply_block_ops(
        self,
        sheet_id: str,
        block_name: str,
        ops: list[dict[str, Any]],
        replace: bool = True,
    ) -> dict[str, Any]:
        sheets = self.manifest["sheets"]
        if sheet_id not in sheets:
            raise KeyError(f"Sheet {sheet_id!r} not found")
        sh = sheets[sheet_id]
        if replace or block_name not in sh["blocks"]:
            sh["blocks"][block_name] = list(ops)
        else:
            sh["blocks"][block_name].extend(ops)
        if block_name not in sh["block_order"]:
            sh["block_order"].append(block_name)
        self.save_manifest()
        info = self._replay_sheet(sheet_id)
        return {
            "sheet_id": sheet_id,
            "block_name": block_name,
            "op_count": len(sh["blocks"][block_name]),
            "pins": info["pins"],
            "warnings": info["warnings"],
        }

    def move_block(
        self,
        sheet_id: str,
        block_name: str,
        dx: float,
        dy: float,
    ) -> dict[str, Any]:
        sheets = self.manifest["sheets"]
        if sheet_id not in sheets:
            raise KeyError(f"Sheet {sheet_id!r} not found")
        sh = sheets[sheet_id]
        if block_name not in sh["blocks"]:
            raise KeyError(f"Block {block_name!r} not found on sheet {sheet_id!r}")
        dx = snap_grid(dx)
        dy = snap_grid(dy)
        sh["blocks"][block_name] = [_offset_op(op, dx, dy) for op in sh["blocks"][block_name]]
        self.save_manifest()
        info = self._replay_sheet(sheet_id)
        return {
            "sheet_id": sheet_id,
            "block_name": block_name,
            "dx": dx,
            "dy": dy,
            "pins": info["pins"],
        }

    def _resolve_pt(self, val: Any, pin_map: dict[str, tuple[float, float]]) -> tuple[float, float]:
        if isinstance(val, (list, tuple)) and len(val) == 2:
            return (round(float(val[0]), 4), round(float(val[1]), 4))
        if isinstance(val, str):
            if val in pin_map:
                return pin_map[val]
            raise KeyError(f"Pin/anchor reference {val!r} not found. Known keys sample: {sorted(pin_map)[:15]}")
        raise ValueError(f"Invalid coordinate or pin reference: {val!r}")

    def _ensure_registered(self, sch: EnhancedSchBuilder, lib_id: str) -> None:
        if lib_id in getattr(sch, "embedded", {}):
            return
        if ":" not in lib_id:
            raise ValueError(f"lib_id must be 'Library:Symbol', got {lib_id!r}")
        lib_name, sym_name = lib_id.split(":", 1)
        lib_path = _resolve_sym_lib_path(lib_name, self.project_dir, self.extra_lib_dirs)
        sch.register(lib_name, sym_name, lib_path=lib_path)

    def _replay_sheet(self, sheet_id: str) -> dict[str, Any]:
        sh_meta = self.manifest["sheets"][sheet_id]
        tpl = self.manifest["template"]
        total_pages = len(self.manifest["sheets"])
        comments = [c for c in (tpl.get("comment1", ""), f"Sheet {sh_meta['page']} of {total_pages} | {sh_meta['filename']}") if c]
        sch = EnhancedSchBuilder(
            project_name=self.project_name,
            root_uuid=self.root_uuid,
            paper=sh_meta["paper"],
            title=sh_meta["title"],
            rev=tpl.get("rev", "1.0"),
            company=tpl.get("company", ""),
            date=tpl.get("date", ""),
            comments=comments,
            instance_path=sh_meta["instance_path"],
            page_num=str(sh_meta["page"]),
        )
        # Unique #PWR offset per sheet so multi-sheet ERC never reports duplicate #PWR01
        sch.pwr_counter = int(sh_meta["page"]) * 100

        if sh_meta.get("use_page_frame", sheet_id != "root"):
            accent = tuple(tpl.get("accent_rgb", [204, 255, 0]))
            sch.apply_template(
                sh_meta["title"],
                int(sh_meta["page"]),
                paper=sh_meta["paper"],
                accent_rgb=(accent[0], accent[1], accent[2]),
                logos=tpl.get("logos", []),
            )

        pin_map: dict[str, tuple[float, float]] = {}
        subsheet_pins: dict[str, dict[str, tuple[float, float]]] = {}
        warnings: list[str] = []

        # 1. Place subsheet blocks first so wires in blocks can connect to sheet pins!
        for sub in sh_meta.get("subsheets", []):
            pcoords = sch.sheet_block_with_pins(
                name=sub["name"],
                filename=sub["filename"],
                x=float(sub["x"]),
                y=float(sub["y"]),
                w=float(sub["w"]),
                h=float(sub["h"]),
                page_num=str(sub["page"]),
                sheet_uuid=sub["sheet_uuid"],
                pins=sub.get("pins", []),
                fill_rgb=tuple(sub.get("fill_rgb", [244, 248, 252])),
                border_rgb=tuple(sub.get("border_rgb", [60, 100, 140])),
                parent_path=sh_meta["instance_path"],
            )
            subsheet_pins[sub["child_sheet_id"]] = pcoords
            for pname, pxy in pcoords.items():
                pin_map[f"{sub['child_sheet_id']}.{pname}"] = pxy

        # 2. Replay all blocks in order
        for bname in sh_meta.get("block_order", []):
            for op in sh_meta["blocks"].get(bname, []):
                kind = op.get("op", "")
                if kind in ("place", "place_by_pin"):
                    lib_id = op["lib_id"]
                    self._ensure_registered(sch, lib_id)
                    ref = str(op["ref"])
                    val = str(op["value"])
                    unit = int(op.get("unit", 1))
                    # Inherit shared multi-unit BOM metadata if already registered
                    reg_meta = self._unit_registry.get(ref, {})
                    fp = op.get("footprint", reg_meta.get("footprint", ""))
                    mpn = op.get("mpn", reg_meta.get("mpn", ""))
                    ds = op.get("datasheet", reg_meta.get("datasheet", ""))
                    desc = op.get("desc", reg_meta.get("desc", ""))
                    self._unit_registry.setdefault(ref, {"footprint": fp, "mpn": mpn, "datasheet": ds, "desc": desc, "units": set()})
                    self._unit_registry[ref]["units"].add(unit)

                    extra_kw: dict[str, Any] = {}
                    if "ref_offset" in op and op["ref_offset"] is not None:
                        extra_kw["ref_offset"] = tuple(op["ref_offset"])
                    if "val_offset" in op and op["val_offset"] is not None:
                        extra_kw["val_offset"] = tuple(op["val_offset"])
                    if kind == "place":
                        pins = sch.place(
                            lib_id, ref, val,
                            float(op["x"]), float(op["y"]),
                            rot=int(op.get("rot", 0)),
                            mirror=op.get("mirror"),
                            unit=unit,
                            footprint=fp, mpn=mpn, datasheet=ds, desc=desc,
                            dnp=bool(op.get("dnp", False)),
                            **extra_kw,
                        )
                    else:
                        tx, ty = self._resolve_pt(op["target"], pin_map)
                        tx = round(tx + float(op.get("dx", 0.0)), 4)
                        ty = round(ty + float(op.get("dy", 0.0)), 4)
                        pins = sch.place_by_pin(
                            lib_id, ref, val,
                            str(op["pin"]), (tx, ty),
                            rot=int(op.get("rot", 0)),
                            mirror=op.get("mirror"),
                            unit=unit,
                            footprint=fp, mpn=mpn, datasheet=ds, desc=desc,
                            dnp=bool(op.get("dnp", False)),
                            **extra_kw,
                        )
                    for pnum, pxy in pins.items():
                        pin_map[f"{ref}.{pnum}"] = pxy
                        pin_map[f"{ref}[{unit}].{pnum}"] = pxy

                elif kind == "pack_decoupling_bank":
                    self._ensure_registered(sch, "Device:C")
                    self._ensure_registered(sch, "power:GND")
                    caps_arg = []
                    for c in op["caps"]:
                        meta = {k: v for k, v in c.items() if k in ("footprint", "mpn", "datasheet", "desc")}
                        caps_arg.append((c["ref"], c["value"], meta))
                    sch.pack_decoupling_bank(
                        caps_arg,
                        rail_y=float(op["rail_y"]),
                        start_x=float(op["start_x"]),
                        pitch=float(op.get("pitch", 7.62)),
                        cap_drop=float(op.get("cap_drop", op.get("drop", 6.35))),
                    )

                elif kind == "gnd_on_pin":
                    self._ensure_registered(sch, "power:GND")
                    pt = self._resolve_pt(op["target"], pin_map)
                    sch.gnd_on_pin(pt, drop=float(op.get("drop", 0.0)))

                elif kind == "power":
                    net = str(op["net"])
                    self._ensure_registered(sch, f"power:{net}")
                    pt = self._resolve_pt(op["target"], pin_map)
                    px = round(pt[0] + float(op.get("dx", 0.0)), 4)
                    py = round(pt[1] + float(op.get("dy", 0.0)), 4)
                    sch.power(net, px, py, rot=int(op.get("rot", 0)))
                    if op.get("connect", False) and (px, py) != pt:
                        sch.wire(pt[0], pt[1], px, py)

                elif kind == "pwr_flag":
                    self._ensure_registered(sch, "power:PWR_FLAG")
                    pt = self._resolve_pt(op["target"], pin_map)
                    px = round(pt[0] + float(op.get("dx", 0.0)), 4)
                    py = round(pt[1] + float(op.get("dy", 0.0)), 4)
                    sch.pwr_flag(px, py, rot=int(op.get("rot", 0)))
                    if op.get("connect", False) and (px, py) != pt:
                        sch.wire(pt[0], pt[1], px, py)

                elif kind == "wire":
                    p1 = self._resolve_pt(op["from"], pin_map)
                    p2 = self._resolve_pt(op["to"], pin_map)
                    if op.get("ortho", False) and p1[0] != p2[0] and p1[1] != p2[1]:
                        mid = (p2[0], p1[1]) if op.get("elbow", "hv") == "hv" else (p1[0], p2[1])
                        sch.poly([p1, mid, p2])
                    else:
                        sch.wire(p1[0], p1[1], p2[0], p2[1])

                elif kind == "poly":
                    pts = [self._resolve_pt(p, pin_map) for p in op["points"]]
                    sch.poly(pts)

                elif kind == "junction":
                    pt = self._resolve_pt(op["at"], pin_map)
                    sch.junction(pt[0], pt[1])

                elif kind == "no_connect":
                    pt = self._resolve_pt(op["target"], pin_map)
                    sch.no_connect(pt[0], pt[1])

                elif kind == "route_channel":
                    routes = [
                        (
                            self._resolve_pt(r["src"], pin_map),
                            self._resolve_pt(r["dst"], pin_map),
                            r.get("label"),
                            r.get("label_side", "dst"),
                        )
                        for r in op["routes"]
                    ]
                    sch.route_channel(
                        routes,
                        channel_x_start=float(op["channel_x_start"]),
                        pitch=float(op.get("pitch", 2.54)),
                        direction=int(op.get("direction", 1)),
                    )

                elif kind in ("label", "glabel", "hlabel"):
                    pt = self._resolve_pt(op["at"], pin_map)
                    lx = round(pt[0] + float(op.get("dx", 0.0)), 4)
                    ly = round(pt[1] + float(op.get("dy", 0.0)), 4)
                    if kind == "label":
                        sch.label(op["name"], lx, ly, rot=int(op.get("rot", 0)), justify=op.get("justify", "left bottom"))
                    elif kind == "glabel":
                        sch.glabel(op["name"], lx, ly, shape=op.get("shape", "bidirectional"), rot=int(op.get("rot", 0)), justify=op.get("justify", "left"))
                    else:
                        sch.hlabel(op["name"], lx, ly, shape=op.get("shape", "bidirectional"), rot=int(op.get("rot", 0)), justify=op.get("justify", "left"))

                elif kind == "section_frame":
                    sch.add_section_frame(
                        float(op["x"]), float(op["y"]), float(op["w"]), float(op["h"]),
                        title=str(op["title"]),
                        subtitle=str(op.get("subtitle", "")),
                        border_rgb=tuple(op.get("border_rgb", [140, 150, 160])),
                        fill_rgb=tuple(op["fill_rgb"]) if op.get("fill_rgb") else None,
                        header_fill_rgb=tuple(op["header_fill_rgb"]) if op.get("header_fill_rgb") else None,
                    )

                elif kind == "table":
                    sch.add_table(
                        float(op["x"]), float(op["y"]),
                        headers=list(op["headers"]),
                        rows=list(op["rows"]),
                        col_widths=op.get("col_widths"),
                        title=str(op.get("title", "")),
                        row_h=float(op.get("row_h", 5.08)),
                    )

                elif kind == "note_box":
                    sch.note_box(
                        float(op["x"]), float(op["y"]), float(op["w"]), float(op["h"]),
                        kind=str(op.get("kind", "info")),
                        title=str(op["title"]),
                        lines=list(op.get("lines", [])),
                        size=float(op.get("size", 1.1)),
                        line_step=float(op.get("line_step", 3.2)),
                    )

                elif kind == "diagram_box":
                    anchors = sch.add_diagram_box(
                        float(op["x"]), float(op["y"]), float(op["w"]), float(op["h"]),
                        title=str(op["title"]),
                        lines=op.get("lines"),
                        border_rgb=tuple(op.get("border_rgb", [40, 90, 140])),
                        fill_rgb=tuple(op.get("fill_rgb", [244, 248, 252])),
                    )
                    if op.get("id"):
                        for edge in ("left", "right", "top", "bottom"):
                            pin_map[f"{op['id']}.{edge}"] = anchors[edge]

                elif kind == "arrow":
                    p1 = self._resolve_pt(op["from"], pin_map)
                    p2 = self._resolve_pt(op["to"], pin_map)
                    sch.add_arrow(
                        p1[0], p1[1], p2[0], p2[1],
                        label=str(op.get("label", "")),
                        color_rgb=tuple(op.get("color_rgb", [55, 75, 95])),
                        bidirectional=bool(op.get("bidirectional", False)),
                    )

                elif kind == "image":
                    sch.image(Path(op["path"]), float(op["x"]), float(op["y"]), scale=float(op.get("scale", 1.0)))

                elif kind == "text":
                    sch.text_ex(
                        str(op["text"]), float(op["x"]), float(op["y"]),
                        size=float(op.get("size", 1.5)),
                        bold=bool(op.get("bold", False)),
                        rgb=tuple(op.get("color", [30, 35, 42])),
                        justify=str(op.get("justify", "left")),
                    )

                else:
                    warnings.append(f"Unknown op kind {kind!r} in block {bname!r}")

        # 3. Replay auto-generated cross-sheet reference annotations
        for xr in sh_meta.get("xrefs", []):
            sch.text_ex(
                xr["text"], float(xr["x"]), float(xr["y"]),
                size=1.0, bold=False, rgb=(65, 95, 130), justify=xr.get("justify", "left"),
            )

        self._pin_maps[sheet_id] = pin_map
        self._sheet_builders[sheet_id] = sch
        return {"pins": pin_map, "subsheet_pins": subsheet_pins, "warnings": warnings}

    def annotate_sheet_xrefs(self) -> dict[str, Any]:
        """Scan all global labels across all sheets and annotate each with 'To/From Sh. XX'."""
        # Collect global label occurrences: net_name -> list[(sheet_id, page, x, y, shape, rot)]
        occ: dict[str, list[dict[str, Any]]] = {}
        for sid, sh in self.manifest["sheets"].items():
            info = self._replay_sheet(sid)
            pmap = info["pins"]
            for bname in sh.get("block_order", []):
                for op in sh["blocks"].get(bname, []):
                    if op.get("op") == "glabel":
                        pt = self._resolve_pt(op["at"], pmap)
                        lx = round(pt[0] + float(op.get("dx", 0.0)), 4)
                        ly = round(pt[1] + float(op.get("dy", 0.0)), 4)
                        occ.setdefault(str(op["name"]), []).append({
                            "sheet_id": sid,
                            "page": int(sh["page"]),
                            "x": lx,
                            "y": ly,
                            "shape": str(op.get("shape", "bidirectional")),
                            "rot": int(op.get("rot", 0)),
                        })
            sh["xrefs"] = []

        annotated = 0
        for net_name, items in occ.items():
            pages_by_sheet = {it["sheet_id"]: it["page"] for it in items}
            if len(pages_by_sheet) < 2:
                continue
            for it in items:
                other_pages = sorted({p for s, p in pages_by_sheet.items() if s != it["sheet_id"]})
                prefix = "From Sh." if it["shape"] == "input" else ("To Sh." if it["shape"] == "output" else "Sh.")
                txt = f"{prefix} {', '.join(f'{p:02d}' for p in other_pages)}"
                just = "right" if it["rot"] == 180 else "left"
                self.manifest["sheets"][it["sheet_id"]]["xrefs"].append({
                    "net": net_name,
                    "text": txt,
                    "x": it["x"],
                    "y": round(it["y"] - 2.54, 4),
                    "justify": just,
                })
                annotated += 1

        self.save_manifest()
        return {"inter_sheet_nets": sum(1 for v in occ.values() if len({i["sheet_id"] for i in v}) >= 2), "annotations_added": annotated}

    def write_project(self) -> dict[str, Any]:
        """Rebuild and write all `.kicad_sch` sheets in the session to `project_dir`."""
        clear_lib_cache()
        self._unit_registry.clear()
        written: list[dict[str, Any]] = []
        # Replay in page order so multi-unit metadata flows deterministically
        ordered = sorted(self.manifest["sheets"].values(), key=lambda s: int(s["page"]))
        for sh in ordered:
            sid = sh["sheet_id"]
            self._replay_sheet(sid)
            out_path = self.project_dir / sh["filename"]
            self._sheet_builders[sid].write(out_path)
            written.append({"sheet_id": sid, "page": sh["page"], "path": str(out_path)})
        self.save_manifest()
        return {
            "project_dir": str(self.project_dir),
            "root_sch": str(self.project_dir / self.manifest["sheets"]["root"]["filename"]),
            "manifest": str(self.manifest_path),
            "sheets_written": written,
        }


# In-memory registry of active sessions keyed by session_id
_SESSIONS: dict[str, AuthorSession] = {}


def get_session(session_id: str) -> AuthorSession:
    if session_id in _SESSIONS:
        return _SESSIONS[session_id]
    # Also allow passing a direct path to a `.sch_author.json` manifest
    p = Path(session_id)
    if p.is_file():
        sess = AuthorSession.load(p)
        _SESSIONS[session_id] = sess
        return sess
    raise KeyError(f"Unknown session_id {session_id!r}. Call create_project_session first or pass a manifest path.")


def register_session(session_id: str, sess: AuthorSession) -> None:
    _SESSIONS[session_id] = sess
