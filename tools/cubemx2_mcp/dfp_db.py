"""Local STM32CubeMX2 CMSIS DFP database reader.

Discovers installed ST Device Family Packs under CMSIS_PACK_ROOT (defaulting to
%LOCALAPPDATA%/stm32cube/packs on Windows or ~/.local/share/stm32cube/packs),
parses `.pdsc` device descriptor mappings, and loads official ST pinout JSON
databases (`Descriptors/pinout/*_pinout.json`) for instant AF/pin legality queries.
"""

from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from typing import Any

from .ioc2_parser import MCUIdentity, extract_mcu_identity, normalize_pin_short_name, parse_ioc2


def get_cmsis_pack_roots() -> list[Path]:
    """Return candidate directories containing installed STM32Cube2 CMSIS packs."""
    candidates: list[Path] = []
    env_root = os.environ.get("CMSIS_PACK_ROOT")
    if env_root:
        candidates.append(Path(env_root))
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "stm32cube" / "packs")
    home = Path.home()
    candidates.extend(
        [
            home / "AppData" / "Local" / "stm32cube" / "packs",
            home / ".local" / "share" / "stm32cube" / "packs",
            home / "STM32Cube" / "Repository" / "Packs",
        ]
    )
    seen: set[Path] = set()
    out: list[Path] = []
    for p in candidates:
        rp = p.resolve()
        if rp not in seen and rp.is_dir():
            seen.add(rp)
            out.append(rp)
    return out


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


def _parse_version_tuple(ver: str) -> tuple[int, ...]:
    parts: list[int] = []
    for tok in ver.replace("-", ".").split("."):
        try:
            parts.append(int(tok))
        except ValueError:
            parts.append(0)
    return tuple(parts)


@lru_cache(maxsize=32)
def _index_pdsc_descriptors(pdsc_path_str: str) -> dict[str, dict[str, str]]:
    """Map every Dvariant and Dname in a PDSC file to its {schemaType: relative_path} descriptors."""
    pdsc_path = Path(pdsc_path_str)
    tree = ET.parse(pdsc_path)
    root = tree.getroot()
    mapping: dict[str, dict[str, str]] = {}

    def _collect_local_descriptors(node: ET.Element, out: dict[str, str]) -> None:
        for ch in node:
            tag = _strip_ns(ch.tag)
            if tag == "environment":
                for sub in ch.iter():
                    if _strip_ns(sub.tag) == "descriptor":
                        st = sub.attrib.get("schemaType")
                        pth = sub.attrib.get("path")
                        if st and pth:
                            out[st] = pth
            elif tag == "descriptors":
                for sub in ch:
                    if _strip_ns(sub.tag) == "descriptor":
                        st = sub.attrib.get("schemaType")
                        pth = sub.attrib.get("path")
                        if st and pth:
                            out[st] = pth

    def walk(elem: ET.Element, inherited: dict[str, str]) -> None:
        cur = dict(inherited)
        _collect_local_descriptors(elem, cur)
        dname = elem.attrib.get("Dname")
        dvar = elem.attrib.get("Dvariant")
        if dname and cur:
            mapping[dname.upper()] = dict(cur)
        if dvar and cur:
            mapping[dvar.upper()] = dict(cur)
        for ch in elem:
            if _strip_ns(ch.tag) in ("devices", "family", "subFamily", "device", "variant"):
                walk(ch, cur)

    walk(root, {})
    return mapping


def find_mcu_descriptors(
    mcu_variant: str,
    pack_vendor: str | None = None,
    pack_name: str | None = None,
    pack_version: str | None = None,
) -> dict[str, Any]:
    """Locate the DFP pack directory and descriptor JSON paths for an MCU part/variant."""
    target = mcu_variant.strip().upper()
    roots = get_cmsis_pack_roots()

    # Collect candidate pack directories, prioritizing exact pack match if specified
    pack_dirs: list[tuple[int, tuple[int, ...], Path]] = []
    for root in roots:
        vendor_dirs = [root / pack_vendor] if (pack_vendor and (root / pack_vendor).is_dir()) else [
            d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")
        ]
        for vdir in vendor_dirs:
            if not vdir.is_dir():
                continue
            pdirs = [vdir / pack_name] if (pack_name and (vdir / pack_name).is_dir()) else [
                d for d in vdir.iterdir() if d.is_dir() and "dfp" in d.name.lower()
            ]
            for pdir in pdirs:
                if not pdir.is_dir():
                    continue
                for ver_dir in pdir.iterdir():
                    if not ver_dir.is_dir():
                        continue
                    prio = 0
                    if pack_version and ver_dir.name == pack_version:
                        prio = 2
                    elif pack_name and pdir.name == pack_name:
                        prio = 1
                    pack_dirs.append((prio, _parse_version_tuple(ver_dir.name), ver_dir))

    pack_dirs.sort(key=lambda x: (x[0], x[1]), reverse=True)

    for _, _, ver_dir in pack_dirs:
        pdscs = list(ver_dir.glob("*.pdsc"))
        for pdsc in pdscs:
            idx = _index_pdsc_descriptors(str(pdsc))
            matched_key = None
            if target in idx:
                matched_key = target
            else:
                # Fallback prefix match (e.g. STM32C593RET6 -> STM32C593RE)
                for k in idx:
                    if target.startswith(k) or k.startswith(target):
                        matched_key = k
                        break
            if matched_key:
                descs = {
                    st: str((ver_dir / rel).resolve())
                    for st, rel in idx[matched_key].items()
                }
                return {
                    "mcu": mcu_variant,
                    "matched_pdsc_key": matched_key,
                    "pack_dir": str(ver_dir),
                    "pack_vendor": ver_dir.parent.parent.name,
                    "pack_name": ver_dir.parent.name,
                    "pack_version": ver_dir.name,
                    "descriptors": descs,
                }

    raise FileNotFoundError(
        f"No installed STM32CubeMX2 DFP descriptor found for MCU '{mcu_variant}' "
        f"under {[str(r) for r in roots]}."
    )


def compute_package_side(package_name: str, package_type: str, position: str) -> str | None:
    """Compute physical package side for 4-edge QFP/QFN packages (counter-clockwise from pin 1)."""
    if package_type != "4-edges-external":
        return None
    if not position.isdigit():
        return None
    pos = int(position)
    # Infer total pin count from package name digits (e.g. LQFP64 -> 64, UFQFPN48 -> 48)
    digits = "".join(ch for ch in package_name if ch.isdigit())
    if not digits:
        return None
    total = int(digits)
    if total % 4 != 0 or pos < 1 or pos > total:
        return None
    per_side = total // 4
    side_idx = (pos - 1) // per_side
    return ["Left", "Bottom", "Right", "Top"][side_idx]


class McuPinoutDB:
    """Indexed view of an ST DFP `*_pinout.json` descriptor."""

    def __init__(self, pinout_json_path: str | Path, meta: dict[str, Any] | None = None):
        self.path = Path(pinout_json_path)
        self.meta = meta or {}
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.characteristics: dict[str, Any] = raw.get("characteristics", {})
        self.die_pads: dict[str, dict[str, Any]] = raw.get("die_pads", {})
        self.bonds: list[dict[str, Any]] = raw.get("bonds", [])
        self.signals: list[dict[str, Any]] = raw.get("signals", [])

        self.package_name: str = self.characteristics.get("package_name", "")
        self.package_type: str = self.characteristics.get("package_type", "")

        # Position <-> die_pad mappings (a die_pad like VDD/VSS can bond to multiple positions)
        self.pos_to_pad: dict[str, str] = {}
        self.pad_to_positions: dict[str, list[str]] = {}
        for b in self.bonds:
            pos = str(b["position"])
            pad = b["die_pad"]
            self.pos_to_pad[pos] = pad
            self.pad_to_positions.setdefault(pad, []).append(pos)

        # Short-name index (e.g., "PA13" -> "PA13(JTMS/SWDIO)", "PH0" -> "PH0-OSC_IN(PH0)")
        self.short_to_pad: dict[str, str] = {}
        for pad in self.die_pads:
            self.short_to_pad[pad.upper()] = pad
            short = normalize_pin_short_name(pad).upper()
            self.short_to_pad.setdefault(short, pad)

        # Signal index per pad
        self.pad_signals: dict[str, list[dict[str, Any]]] = {}
        for s in self.signals:
            self.pad_signals.setdefault(s["die_pad"], []).append(s)

    def resolve_pad(self, pin_query: str) -> str | None:
        """Resolve a pin name ('PA13', 'PA13(JTMS/SWDIO)', 'PH0') or package pin number ('46') to canonical die_pad."""
        q = pin_query.strip()
        if q in self.pos_to_pad:
            return self.pos_to_pad[q]
        return self.short_to_pad.get(q.upper())

    def get_pin_info(self, pad: str) -> dict[str, Any]:
        pad_meta = self.die_pads.get(pad, {})
        positions = self.pad_to_positions.get(pad, [])
        sides = [
            compute_package_side(self.package_name, self.package_type, p)
            for p in positions
        ]
        sigs = []
        for s in self.pad_signals.get(pad, []):
            fn = s.get("function", {})
            sigs.append(
                {
                    "signal": s["name"],
                    "instance": s["instance"],
                    "type": fn.get("type"),
                    "af": fn.get("id"),
                }
            )
        return {
            "die_pad": pad,
            "short_name": normalize_pin_short_name(pad),
            "positions": positions,
            "sides": [x for x in sides if x],
            "pin_type": pad_meta.get("pin_type"),
            "pad_type": pad_meta.get("type"),
            "io_structure": pad_meta.get("io_structure"),
            "power_source": pad_meta.get("power_source"),
            "signals": sigs,
        }

    def check_signal_legality(self, pin_query: str, signal_name: str) -> dict[str, Any]:
        """Check if a given pin supports the given signal name (exact or case-insensitive)."""
        pad = self.resolve_pad(pin_query)
        if not pad:
            return {
                "valid": False,
                "reason": f"Unknown pin '{pin_query}' on {self.meta.get('mcu', self.package_name)}",
            }
        target = signal_name.strip().upper()
        for s in self.pad_signals.get(pad, []):
            if s["name"].upper() == target:
                fn = s.get("function", {})
                return {
                    "valid": True,
                    "die_pad": pad,
                    "short_name": normalize_pin_short_name(pad),
                    "positions": self.pad_to_positions.get(pad, []),
                    "signal": s["name"],
                    "instance": s["instance"],
                    "type": fn.get("type"),
                    "af": fn.get("id"),
                }
        # Suggest candidate pins that DO support this signal
        alt_pins = []
        for s in self.signals:
            if s["name"].upper() == target:
                alt_pins.append(
                    {
                        "pin": normalize_pin_short_name(s["die_pad"]),
                        "positions": self.pad_to_positions.get(s["die_pad"], []),
                        "af": s.get("function", {}).get("id"),
                    }
                )
        return {
            "valid": False,
            "die_pad": pad,
            "short_name": normalize_pin_short_name(pad),
            "positions": self.pad_to_positions.get(pad, []),
            "reason": f"Pin {normalize_pin_short_name(pad)} does not support signal '{signal_name}'",
            "available_on_pin": [s["name"] for s in self.pad_signals.get(pad, [])],
            "signal_available_on_other_pins": alt_pins,
        }

    def query_signals(
        self,
        *,
        pin: str | None = None,
        peripheral: str | None = None,
        signal: str | None = None,
        include_gpio: bool = False,
    ) -> list[dict[str, Any]]:
        """Filter signals by pin, peripheral/instance substring, or signal substring."""
        target_pad = self.resolve_pad(pin) if pin else None
        if pin and not target_pad:
            return []

        periph_u = peripheral.strip().upper() if peripheral else None
        sig_u = signal.strip().upper() if signal else None

        results: list[dict[str, Any]] = []
        for s in self.signals:
            if not include_gpio and s["name"] == "GPIO":
                continue
            if target_pad and s["die_pad"] != target_pad:
                continue
            if periph_u and periph_u not in s["instance"].upper() and periph_u not in s["name"].upper():
                continue
            if sig_u and sig_u not in s["name"].upper():
                continue
            pad = s["die_pad"]
            positions = self.pad_to_positions.get(pad, [])
            fn = s.get("function", {})
            results.append(
                {
                    "pin": normalize_pin_short_name(pad),
                    "die_pad": pad,
                    "positions": positions,
                    "side": compute_package_side(self.package_name, self.package_type, positions[0])
                    if positions
                    else None,
                    "signal": s["name"],
                    "instance": s["instance"],
                    "type": fn.get("type"),
                    "af": fn.get("id"),
                }
            )
        results.sort(key=lambda r: (int(r["positions"][0]) if r["positions"] and r["positions"][0].isdigit() else 999, r["signal"]))
        return results


@lru_cache(maxsize=16)
def load_pinout_db_for_mcu(
    mcu_variant: str,
    pack_vendor: str | None = None,
    pack_name: str | None = None,
    pack_version: str | None = None,
) -> McuPinoutDB:
    desc = find_mcu_descriptors(mcu_variant, pack_vendor, pack_name, pack_version)
    pinout_path = desc["descriptors"].get("pinout")
    if not pinout_path:
        raise FileNotFoundError(f"DFP for {mcu_variant} has no pinout descriptor")
    return McuPinoutDB(pinout_path, meta=desc)


def load_pinout_db(mcu_or_ioc2: str | Path) -> McuPinoutDB:
    """Load McuPinoutDB from an `.ioc2`, a CubeMX 1 `.ioc`, or any MCU part name (CubeMX2 DFP or CubeMX1 XML)."""
    s = str(mcu_or_ioc2)
    p = Path(s)
    if s.lower().endswith(".ioc"):
        from .cubemx1_db import load_cubemx1_pinout_db
        from .ioc1_parser import parse_ioc1

        parsed = parse_ioc1(p)
        mcu_name = parsed["props"].get("Mcu.Name") or parsed["props"].get("Mcu.UserName")
        if not mcu_name:
            raise ValueError(f"Could not determine Mcu.Name from {p}")
        return load_cubemx1_pinout_db(mcu_name)
    if s.lower().endswith(".ioc2") or p.is_file():
        doc = parse_ioc2(p)
        ident: MCUIdentity = extract_mcu_identity(doc)
        if not ident.variant:
            raise ValueError(f"Could not determine MCU variant from {p}")
        return load_pinout_db_for_mcu(
            ident.variant,
            pack_vendor=ident.pack_vendor,
            pack_name=ident.pack_name,
            pack_version=ident.pack_version,
        )
    try:
        return load_pinout_db_for_mcu(s)
    except FileNotFoundError:
        from .cubemx1_db import load_cubemx1_pinout_db

        return load_cubemx1_pinout_db(s)
