"""STM32CubeMX 1 local MCU XML + GPIO AF database adapter.

Reads ST's local STM32CubeMX 1 database (`db/mcu/families.xml`, `db/mcu/<MCU>.xml`,
and `db/mcu/IP/GPIO-<version>_Modes.xml`) and constructs an `McuPinoutDB`-compatible
object so all MCP pinout, AF, solver, KiCad comparison, and audit tools work
seamlessly across all ~3,000 legacy and modern STM32 families (F0-F7, G0/G4, H5/H7,
L0-L5, U0/U5, WB/WL, etc.).
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from typing import Any

from .dfp_db import McuPinoutDB, compute_package_side
from .ioc2_parser import normalize_pin_short_name


def find_cubemx1_root() -> Path | None:
    env_override = os.environ.get("CUBEMX1_DIR")
    if env_override and Path(env_override).is_dir():
        return Path(env_override)
    candidates = [
        Path(r"C:\Program Files\STMicroelectronics\STM32Cube\STM32CubeMX"),
        Path(r"C:\Program Files (x86)\STMicroelectronics\STM32Cube\STM32CubeMX"),
        Path("/usr/local/STMicroelectronics/STM32Cube/STM32CubeMX"),
        Path.home() / "STM32CubeMX",
    ]
    for c in candidates:
        if (c / "db" / "mcu" / "families.xml").is_file():
            return c
    return None


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


@lru_cache(maxsize=1)
def _index_mx1_families() -> dict[str, dict[str, Any]]:
    """Index CubeMX 1 families.xml by RefName, Name, and RPN-normalized lookup keys."""
    root_dir = find_cubemx1_root()
    if not root_dir:
        return {}
    fam_xml = root_dir / "db" / "mcu" / "families.xml"
    if not fam_xml.is_file():
        return {}

    tree = ET.parse(fam_xml)
    root = tree.getroot()
    idx: dict[str, dict[str, Any]] = {}
    for fam in root:
        fam_name = fam.attrib.get("Name", "")
        for sub in fam:
            sub_name = sub.attrib.get("Name", "")
            for mcu in sub:
                if _strip_ns(mcu.tag) != "Mcu":
                    continue
                xml_stem = mcu.attrib.get("Name", "")
                ref = mcu.attrib.get("RefName", "") or xml_stem
                rpn = mcu.attrib.get("RPN", "")
                pkg = mcu.attrib.get("PackageName", "")
                rec = {
                    "xml_stem": xml_stem,
                    "ref_name": ref,
                    "rpn": rpn,
                    "family": fam_name,
                    "subfamily": sub_name,
                    "package": pkg,
                }
                for key in (ref, xml_stem):
                    if key:
                        idx[key.upper()] = rec
                if rpn:
                    idx.setdefault(rpn.upper(), rec)
    return idx


def resolve_mx1_mcu_xml(mcu_query: str) -> dict[str, Any]:
    """Resolve an MCU name like 'STM32H563RGT6', 'STM32H563RGTx', or 'STM32F407VG' to its CubeMX 1 XML file."""
    root_dir = find_cubemx1_root()
    if not root_dir:
        raise FileNotFoundError("STM32CubeMX 1 installation not found.")
    mcu_dir = root_dir / "db" / "mcu"
    idx = _index_mx1_families()

    q = mcu_query.strip().upper()
    # Strip tape-and-reel suffix
    if q.endswith("TR") and len(q) > 10:
        q = q[:-2]

    candidates = [q]
    # Replace trailing temp-grade digit (e.g. STM32H563RGT6 -> STM32H563RGTX)
    if re.search(r"[A-Z]\d$", q):
        candidates.append(q[:-1] + "X")
    # Also handle CPN with trailing letter+digit+suffix (e.g. STM32H563RGT6Q -> STM32H563RGTXQ)
    m_suf = re.match(r"^(STM32[A-Z0-9]+[A-Z])\d([A-Z])$", q)
    if m_suf:
        candidates.append(f"{m_suf.group(1)}X{m_suf.group(2)}")
        candidates.append(f"{m_suf.group(1)}X")

    rec: dict[str, Any] | None = None
    for c in candidates:
        if c in idx:
            rec = idx[c]
            break

    # Fallback: prefix match against RefName
    if rec is None:
        for k, v in idx.items():
            if k.startswith(q) or (len(q) >= 11 and k.startswith(q[:11])):
                rec = v
                break

    if rec is None:
        raise FileNotFoundError(f"MCU '{mcu_query}' not found in CubeMX 1 database ({mcu_dir}).")

    xml_path = mcu_dir / f"{rec['xml_stem']}.xml"
    if not xml_path.is_file():
        # Try RefName directly
        alt = mcu_dir / f"{rec['ref_name']}.xml"
        if alt.is_file():
            xml_path = alt
        else:
            raise FileNotFoundError(f"CubeMX 1 MCU XML not found: {xml_path}")

    return {**rec, "xml_path": str(xml_path), "mx1_root": str(root_dir)}


@lru_cache(maxsize=32)
def _load_gpio_af_map(gpio_modes_xml_str: str) -> dict[tuple[str, str], str]:
    """Parse `IP/GPIO-<version>_Modes.xml` into {(pin_short_upper, signal_upper): 'AFx'}."""
    path = Path(gpio_modes_xml_str)
    if not path.is_file():
        return {}
    tree = ET.parse(path)
    root = tree.getroot()
    af_map: dict[tuple[str, str], str] = {}
    for pin_el in root:
        if _strip_ns(pin_el.tag) != "GPIO_Pin":
            continue
        pname = pin_el.attrib.get("Name", "")
        short = normalize_pin_short_name(pname).upper()
        for ps in pin_el:
            if _strip_ns(ps.tag) != "PinSignal":
                continue
            sname = ps.attrib.get("Name", "").upper()
            af_val: str | None = None
            for sub in ps.iter():
                if _strip_ns(sub.tag) == "PossibleValue" and sub.text:
                    m = re.search(r"GPIO_(AF\d+)_", sub.text.strip())
                    if m:
                        af_val = m.group(1)
                        break
            if af_val and sname:
                af_map[(short, sname)] = af_val
                af_map[(pname.upper(), sname)] = af_val
    return af_map


def _infer_instance_from_signal(sig_name: str, pin_short: str) -> str:
    if sig_name == "GPIO":
        if len(pin_short) >= 2 and pin_short[0] == "P" and pin_short[1].isalpha():
            return f"GPIO{pin_short[1]}"
        return "GPIO"
    if "_" in sig_name:
        return sig_name.split("_", 1)[0]
    return sig_name


def _infer_signal_type(sig_name: str, af: str | None) -> str:
    u = sig_name.upper()
    if u == "GPIO":
        return "user_gpio"
    if af:
        return "alternate"
    if any(u.startswith(p) for p in ("ADC", "DAC", "COMP", "OPAMP", "VREFBUF")):
        return "analog"
    return "additional"


def _infer_package_type(package_name: str) -> str:
    u = package_name.upper()
    if any(u.startswith(p) for p in ("LQFP", "TQFP", "QFP", "UFQFPN", "VFQFPN", "QFN")):
        return "4-edges-external"
    return "other"


@lru_cache(maxsize=32)
def load_cubemx1_pinout_db(mcu_query: str) -> McuPinoutDB:
    """Load an `McuPinoutDB`-compatible database from CubeMX 1 XML files."""
    info = resolve_mx1_mcu_xml(mcu_query)
    xml_path = Path(info["xml_path"])
    mx1_root = Path(info["mx1_root"])
    root = ET.parse(xml_path).getroot()

    package_name = root.attrib.get("Package") or info.get("package", "")
    package_type = _infer_package_type(package_name)

    # Locate GPIO Modes XML for AF numbers
    af_map: dict[tuple[str, str], str] = {}
    for ch in root:
        if _strip_ns(ch.tag) == "IP" and ch.attrib.get("Name") == "GPIO":
            gv = ch.attrib.get("Version", "")
            gpath = mx1_root / "db" / "mcu" / "IP" / f"GPIO-{gv}_Modes.xml"
            if gpath.is_file():
                af_map = _load_gpio_af_map(str(gpath))
            break

    die_pads: dict[str, dict[str, Any]] = {}
    bonds: list[dict[str, Any]] = []
    signals: list[dict[str, Any]] = []
    nb_ios = 0

    for ch in root:
        if _strip_ns(ch.tag) != "Pin":
            continue
        pname = ch.attrib.get("Name", "")
        pos = str(ch.attrib.get("Position", ""))
        ptype = ch.attrib.get("Type", "")
        short = normalize_pin_short_name(pname)
        is_io = ptype == "I/O"
        if is_io:
            nb_ios += 1

        bonds.append({"die_pad": pname, "position": pos})
        if pname not in die_pads:
            port = short[1] if (len(short) >= 2 and short[0] == "P" and short[1].isalpha()) else None
            idx_m = re.match(r"^P[A-Z](\d+)$", short)
            die_pads[pname] = {
                "type": "gpio" if is_io else ptype.lower(),
                "port": port,
                "index": int(idx_m.group(1)) if idx_m else None,
                "pin_type": ptype,
                "io_structure": {"type": "unknown", "options": []},
                "power_source": "VDD",
            }

        for s in ch:
            if _strip_ns(s.tag) != "Signal":
                continue
            sname = s.attrib.get("Name", "")
            if not sname:
                continue
            af = af_map.get((short.upper(), sname.upper())) or af_map.get((pname.upper(), sname.upper()))
            stype = _infer_signal_type(sname, af)
            fn: dict[str, Any] = {"type": stype}
            if af:
                fn["id"] = af
            signals.append(
                {
                    "name": sname,
                    "instance": _infer_instance_from_signal(sname, short),
                    "die_pad": pname,
                    "function": fn,
                }
            )

    # Construct McuPinoutDB without needing a JSON file on disk
    db = McuPinoutDB.__new__(McuPinoutDB)
    db.path = xml_path
    db.meta = {
        "mcu": info["ref_name"],
        "queried_mcu": mcu_query,
        "pack_vendor": "STMicroelectronics",
        "pack_name": f"cubemx1_{info['family'].lower()}",
        "pack_version": root.attrib.get("DBVersion", "MX1"),
        "source": "cubemx1_db",
        "family": info["family"],
        "subfamily": info["subfamily"],
    }
    db.characteristics = {
        "package_name": package_name,
        "package_type": package_type,
        "die_name": root.attrib.get("ClockTree", ""),
        "NbIOs": nb_ios,
    }
    db.die_pads = die_pads
    db.bonds = bonds
    db.signals = signals
    db.package_name = package_name
    db.package_type = package_type

    db.pos_to_pad = {}
    db.pad_to_positions = {}
    for b in bonds:
        p = str(b["position"])
        pad = b["die_pad"]
        db.pos_to_pad[p] = pad
        db.pad_to_positions.setdefault(pad, []).append(p)

    db.short_to_pad = {}
    for pad in die_pads:
        db.short_to_pad[pad.upper()] = pad
        db.short_to_pad.setdefault(normalize_pin_short_name(pad).upper(), pad)

    db.pad_signals = {}
    for s in signals:
        db.pad_signals.setdefault(s["die_pad"], []).append(s)

    return db
