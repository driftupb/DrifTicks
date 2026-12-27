"""Local STM32 product finder combining CubeMX2 CMSIS DFP packs and CubeMX1 families.xml.

Indexes both:
1. Installed STM32CubeMX2 CMSIS DFP `.pdsc` files (e.g. STM32C5 series, enriched with
   pinout descriptor USB/peripheral signals when omitted from PDSC `<feature>` tags).
2. Local STM32CubeMX 1 `db/mcu/families.xml` (covers the full legacy + modern STM32
   portfolio: F0-F7, G0/G4, H5/H7, L0-L5, U0/U5, WB/WL, etc.).

Pure-Python, read-only, and cached in memory (~150 ms first load, <5 ms subsequent queries).
"""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from typing import Any

from .dfp_db import get_cmsis_pack_roots

LEADED_PREFIXES = ("LQFP", "TQFP", "QFP", "TSSOP", "SO", "DIP", "SSOP", "MSOP", "PLCC")
QFN_PREFIXES = ("QFN", "UFQFPN", "VFQFPN", "DFN", "UQFN", "VQFN", "LGA")
BGA_PREFIXES = ("BGA", "UFBGA", "TFBGA", "LFBGA", "VFBGA", "TFBGA")
WLCSP_PREFIXES = ("WLCSP", "EWLCSP", "CSP")


def classify_package_style(package_name: str) -> str:
    u = package_name.strip().upper()
    if any(u.startswith(p) for p in LEADED_PREFIXES):
        return "leaded"
    if any(u.startswith(p) for p in QFN_PREFIXES) or "QFPN" in u:
        return "qfn"
    if any(u.startswith(p) for p in BGA_PREFIXES) or "BGA" in u:
        return "bga"
    if any(u.startswith(p) for p in WLCSP_PREFIXES) or "CSP" in u:
        return "wlcsp"
    return "other"


def extract_pin_count(package_name: str) -> int | None:
    m = re.search(r"(\d+)", package_name)
    return int(m.group(1)) if m else None


def find_cubemx1_families_xml() -> Path | None:
    env_override = os.environ.get("CUBEMX1_FAMILIES_XML")
    if env_override and Path(env_override).is_file():
        return Path(env_override)
    candidates = [
        Path(r"C:\Program Files\STMicroelectronics\STM32Cube\STM32CubeMX\db\mcu\families.xml"),
        Path(r"C:\Program Files (x86)\STMicroelectronics\STM32Cube\STM32CubeMX\db\mcu\families.xml"),
        Path("/usr/local/STMicroelectronics/STM32Cube/STM32CubeMX/db/mcu/families.xml"),
        Path.home() / "STM32CubeMX" / "db" / "mcu" / "families.xml",
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None


def _normalize_peripherals_from_mx1(periph_counts: dict[str, int]) -> dict[str, int]:
    """Produce normalized canonical tags alongside raw peripheral counts."""
    tags: dict[str, int] = {}
    for ptype, cnt in periph_counts.items():
        u = ptype.upper()
        tags[ptype] = cnt
        if u == "ETHERNET":
            tags["ETH"] = max(tags.get("ETH", 0), cnt)
        elif u == "FDCAN":
            tags["FDCAN"] = max(tags.get("FDCAN", 0), cnt)
            tags["CAN_ANY"] = max(tags.get("CAN_ANY", 0), cnt)
        elif u == "CAN":
            tags["CAN"] = max(tags.get("CAN", 0), cnt)
            tags["CAN_ANY"] = max(tags.get("CAN_ANY", 0), cnt)
        elif u in ("USB DRD_FS", "USB DEVICE", "USB OTG_FS"):
            tags["USB_FS"] = max(tags.get("USB_FS", 0), cnt)
            tags["USB_ANY"] = max(tags.get("USB_ANY", 0), cnt)
        elif u in ("USB OTG_HS", "USBH_HS"):
            tags["USB_HS"] = max(tags.get("USB_HS", 0), cnt)
            tags["USB_ANY"] = max(tags.get("USB_ANY", 0), cnt)
        elif "DAC" in u:
            tags["DAC"] = max(tags.get("DAC", 0), cnt)
        elif u == "TIMER 32-BIT":
            tags["TIM32"] = max(tags.get("TIM32", 0), cnt)
        elif u == "TIMER 16-BIT":
            tags["TIM16"] = max(tags.get("TIM16", 0), cnt)
        elif u in ("OCTOSPI", "XSPI", "XSPIM"):
            tags["OCTOSPI_XSPI"] = max(tags.get("OCTOSPI_XSPI", 0), cnt)
    return tags


def _load_cubemx1_catalog() -> list[dict[str, Any]]:
    fam_xml = find_cubemx1_families_xml()
    if not fam_xml:
        return []
    tree = ET.parse(fam_xml)
    root = tree.getroot()
    parts: list[dict[str, Any]] = []
    for fam in root:
        fam_name = fam.attrib.get("Name", "")
        for sub in fam:
            sub_name = sub.attrib.get("Name", "")
            for mcu in sub:
                if mcu.tag.split("}")[-1] != "Mcu":
                    continue
                ref = mcu.attrib.get("RefName") or mcu.attrib.get("Name") or ""
                rpn = mcu.attrib.get("RPN") or ref
                pkg = mcu.attrib.get("PackageName", "")
                cores = [c.text.strip() for c in mcu.findall("Core") if c.text]
                freq_el = mcu.find("Frequency")
                ram_el = mcu.find("Ram")
                flash_el = mcu.find("Flash")
                freq_mhz = int(float(freq_el.text.strip())) if (freq_el is not None and freq_el.text) else None
                ram_kb = int(float(ram_el.text.strip())) if (ram_el is not None and ram_el.text) else None
                flash_kb = int(float(flash_el.text.strip())) if (flash_el is not None and flash_el.text) else None

                raw_periphs: dict[str, int] = {}
                for p in mcu.findall("Peripheral"):
                    pt = p.attrib.get("Type")
                    mo = p.attrib.get("MaxOccurs", "1")
                    if pt:
                        try:
                            raw_periphs[pt] = int(mo)
                        except ValueError:
                            raw_periphs[pt] = 1

                parts.append(
                    {
                        "part": ref,
                        "rpn": rpn,
                        "family": fam_name,
                        "subfamily": sub_name,
                        "package": pkg,
                        "package_style": classify_package_style(pkg),
                        "pins": extract_pin_count(pkg),
                        "core": " + ".join(cores),
                        "max_freq_mhz": freq_mhz,
                        "flash_kb": flash_kb,
                        "ram_kb": ram_kb,
                        "peripherals": _normalize_peripherals_from_mx1(raw_periphs),
                        "source": "cubemx1_db",
                    }
                )
    return parts


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


def _pinout_has_usb_fs(pinout_path: Path) -> bool:
    if not pinout_path.is_file():
        return False
    try:
        txt = pinout_path.read_text(encoding="utf-8")
        return '"USB_DM"' in txt and '"USB_DP"' in txt
    except OSError:
        return False


def _load_cubemx2_dfp_catalog() -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    seen_packs: set[str] = set()
    pinout_usb_cache: dict[str, bool] = {}

    for root_dir in get_cmsis_pack_roots():
        st_dir = root_dir / "STMicroelectronics"
        if not st_dir.is_dir():
            continue
        for pdir in sorted(st_dir.iterdir()):
            if not pdir.is_dir() or "dfp" not in pdir.name.lower():
                continue
            # Use latest installed version of each DFP
            vers = sorted([v for v in pdir.iterdir() if v.is_dir()], key=lambda x: x.name, reverse=True)
            if not vers:
                continue
            ver_dir = vers[0]
            if pdir.name in seen_packs:
                continue
            seen_packs.add(pdir.name)
            for pdsc in ver_dir.glob("*.pdsc"):
                tree = ET.parse(pdsc)
                root = tree.getroot()

                def walk(
                    elem: ET.Element,
                    fam_name: str,
                    sub_name: str,
                    core: str,
                    freq_mhz: int | None,
                    ram_kb: int | None,
                ) -> None:
                    tag = _strip_ns(elem.tag)
                    if tag == "family":
                        fam_name = elem.attrib.get("Dfamily", fam_name)
                    elif tag == "subFamily":
                        sub_name = elem.attrib.get("DsubFamily", sub_name)

                    for ch in elem:
                        ctag = _strip_ns(ch.tag)
                        if ctag == "processor":
                            core = ch.attrib.get("Dcore", core)
                            if ch.attrib.get("Dclock"):
                                try:
                                    freq_mhz = int(ch.attrib["Dclock"]) // 1_000_000
                                except ValueError:
                                    pass
                        elif ctag == "memory" and "RAM" in ch.attrib.get("name", "").upper():
                            try:
                                sz = int(ch.attrib.get("size", "0"), 0) // 1024
                                ram_kb = (ram_kb or 0) + sz
                            except ValueError:
                                pass

                    if tag == "device":
                        dname = elem.attrib.get("Dname", "")
                        flash_kb = None
                        pkg = ""
                        pinout_rel = None
                        dev_ram = ram_kb
                        for ch in elem:
                            ctag = _strip_ns(ch.tag)
                            if ctag == "memory":
                                mname = ch.attrib.get("name", "").upper()
                                try:
                                    sz = int(ch.attrib.get("size", "0"), 0) // 1024
                                except ValueError:
                                    sz = 0
                                if "FLASH" in mname and sz:
                                    flash_kb = sz
                                elif "RAM" in mname and sz:
                                    dev_ram = (dev_ram or 0) + sz
                            elif ctag == "feature":
                                ftype = ch.attrib.get("type", "")
                                fname = ch.attrib.get("name", "")
                                fn = ch.attrib.get("n", "")
                                if ftype in ("QFP", "QFN", "BGA", "CSP", "TSSOP", "SO", "DIP"):
                                    first_tok = fname.split()[0] if fname else ftype
                                    pkg = f"{first_tok}{fn}" if fn and not any(c.isdigit() for c in first_tok) else (fname.split()[0] + (fn if fn and fn not in first_tok else ""))
                                    pkg = pkg.replace(" ", "")
                            elif ctag == "environment":
                                for sub_e in ch.iter():
                                    if _strip_ns(sub_e.tag) == "descriptor" and sub_e.attrib.get("schemaType") == "pinout":
                                        pinout_rel = sub_e.attrib.get("path")

                        # Pick the richest non-TR variant (some variants in PDSC omit <feature> tags)
                        variants = [c for c in elem if _strip_ns(c.tag) == "variant"]
                        non_tr = [v for v in variants if not v.attrib.get("Dvariant", "").endswith("TR")]
                        pool = non_tr or variants
                        rep_var = max(
                            pool,
                            key=lambda v: sum(1 for f in v if _strip_ns(f.tag) == "feature"),
                            default=None,
                        )

                        periphs: dict[str, int] = {}
                        if rep_var is not None:
                            for f in rep_var:
                                if _strip_ns(f.tag) != "feature":
                                    continue
                                ft = f.attrib.get("type", "").upper()
                                fn_name = f.attrib.get("name", "").upper()
                                try:
                                    cnt = int(f.attrib.get("n", "1"))
                                except ValueError:
                                    cnt = 1
                                if ft == "ETH":
                                    periphs["ETH"] = max(periphs.get("ETH", 0), cnt)
                                    periphs["Ethernet"] = periphs["ETH"]
                                elif ft == "CAN":
                                    if "FD" in fn_name:
                                        periphs["FDCAN"] = max(periphs.get("FDCAN", 0), cnt)
                                    else:
                                        periphs["CAN"] = max(periphs.get("CAN", 0), cnt)
                                    periphs["CAN_ANY"] = max(periphs.get("CAN_ANY", 0), cnt)
                                elif ft == "DAC":
                                    periphs["DAC"] = max(periphs.get("DAC", 0), cnt)
                                elif ft == "I2C":
                                    periphs["I2C"] = max(periphs.get("I2C", 0), cnt)
                                elif ft == "SPI":
                                    periphs["SPI"] = max(periphs.get("SPI", 0), cnt)
                                elif ft == "UART":
                                    periphs["UART"] = max(periphs.get("UART", 0), cnt)
                                elif ft == "EXTBUS" and "OCTO" in fn_name:
                                    periphs["OCTOSPI_XSPI"] = max(periphs.get("OCTOSPI_XSPI", 0), cnt)
                                elif ft == "TIMER" and f.attrib.get("m") == "32":
                                    periphs["TIM32"] = max(periphs.get("TIM32", 0), cnt)

                        if pinout_rel:
                            pfull = str((ver_dir / pinout_rel).resolve())
                            if pfull not in pinout_usb_cache:
                                pinout_usb_cache[pfull] = _pinout_has_usb_fs(Path(pfull))
                            if pinout_usb_cache[pfull]:
                                periphs["USB_FS"] = 1
                                periphs["USB_ANY"] = 1

                        part_name = rep_var.attrib.get("Dvariant", dname) if rep_var is not None else dname
                        parts.append(
                            {
                                "part": part_name,
                                "rpn": dname,
                                "family": fam_name.replace(" Series", ""),
                                "subfamily": sub_name,
                                "package": pkg,
                                "package_style": classify_package_style(pkg),
                                "pins": extract_pin_count(pkg),
                                "core": core,
                                "max_freq_mhz": freq_mhz,
                                "flash_kb": flash_kb,
                                "ram_kb": dev_ram,
                                "peripherals": periphs,
                                "source": f"cubemx2_dfp:{pdir.name}.{ver_dir.name}",
                            }
                        )
                        return

                    for ch in elem:
                        if _strip_ns(ch.tag) in ("devices", "family", "subFamily", "device"):
                            walk(ch, fam_name, sub_name, core, freq_mhz, ram_kb)

                walk(root, "", "", "", None, None)
    return parts


@lru_cache(maxsize=1)
def load_combined_catalog() -> list[dict[str, Any]]:
    mx2 = _load_cubemx2_dfp_catalog()
    mx1 = _load_cubemx1_catalog()
    return mx2 + mx1


def _matches_peripheral_req(periphs: dict[str, int], req: str) -> bool:
    u = req.strip().upper().replace("-", "_").replace(" ", "_")
    # Direct alias map
    if u in ("ETH", "ETHERNET", "RMII", "MII"):
        return periphs.get("ETH", 0) > 0 or periphs.get("Ethernet", 0) > 0
    if u in ("FDCAN", "CAN_FD", "CANFD"):
        return periphs.get("FDCAN", 0) > 0
    if u == "CAN":
        return periphs.get("CAN_ANY", 0) > 0 or periphs.get("CAN", 0) > 0 or periphs.get("FDCAN", 0) > 0
    if u in ("USB_FS", "USB_2_0_FS", "USB2_FS", "USB_2.0_FS", "USB_FULL_SPEED", "USB_DRD_FS", "USB_OTG_FS"):
        return periphs.get("USB_FS", 0) > 0
    if u in ("USB_HS", "USB_2_0_HS", "USB_HIGH_SPEED", "USB_OTG_HS"):
        return periphs.get("USB_HS", 0) > 0
    if u == "USB":
        return periphs.get("USB_ANY", 0) > 0 or periphs.get("USB_FS", 0) > 0 or periphs.get("USB_HS", 0) > 0
    if u in ("OCTOSPI", "XSPI", "OSPI"):
        return periphs.get("OCTOSPI_XSPI", 0) > 0 or any(k.upper() in ("OCTOSPI", "XSPI") for k in periphs)
    if u in ("TIM32", "TIMER_32", "32BIT_TIMER"):
        return periphs.get("TIM32", 0) > 0
    # Fallback substring check against peripheral keys
    return any(u in k.upper().replace(" ", "_") and v > 0 for k, v in periphs.items())


def search_stm32_parts(
    *,
    required_peripherals: list[str] | None = None,
    package_style: str | None = None,
    package_contains: str | None = None,
    family: str | None = None,
    min_pins: int | None = None,
    max_pins: int | None = None,
    min_flash_kb: int | None = None,
    min_ram_kb: int | None = None,
    min_freq_mhz: int | None = None,
    source_filter: str | None = None,
    limit: int = 40,
) -> dict[str, Any]:
    """Filter STM32 parts across local CubeMX2 DFP + CubeMX1 databases."""
    catalog = load_combined_catalog()
    req_list = required_peripherals or []
    pkg_style_l = package_style.strip().lower() if package_style else None
    pkg_sub_u = package_contains.strip().upper() if package_contains else None
    fam_u = family.strip().upper() if family else None
    src_l = source_filter.strip().lower() if source_filter else None

    matches: list[dict[str, Any]] = []
    for p in catalog:
        if src_l and src_l not in p["source"].lower():
            continue
        if fam_u and fam_u not in p["family"].upper() and fam_u not in p["part"].upper():
            continue
        if pkg_style_l and p["package_style"] != pkg_style_l:
            continue
        if pkg_sub_u and pkg_sub_u not in p["package"].upper():
            continue
        if min_pins is not None and (p["pins"] is None or p["pins"] < min_pins):
            continue
        if max_pins is not None and (p["pins"] is None or p["pins"] > max_pins):
            continue
        if min_flash_kb is not None and (p["flash_kb"] is None or p["flash_kb"] < min_flash_kb):
            continue
        if min_ram_kb is not None and (p["ram_kb"] is None or p["ram_kb"] < min_ram_kb):
            continue
        if min_freq_mhz is not None and (p["max_freq_mhz"] is None or p["max_freq_mhz"] < min_freq_mhz):
            continue
        if any(not _matches_peripheral_req(p["peripherals"], req) for req in req_list):
            continue
        matches.append(p)

    # Sort by pin count ascending, then family, then Flash ascending, then part name
    matches.sort(
        key=lambda x: (
            x["pins"] if x["pins"] is not None else 9999,
            x["family"],
            x["flash_kb"] if x["flash_kb"] is not None else 999999,
            x["part"],
        )
    )

    # Compact family/package breakdown across ALL matches (before truncation by `limit`)
    by_subfamily: dict[str, dict[str, Any]] = {}
    for m in matches:
        key = f"{m['family']} / {m['subfamily']}"
        entry = by_subfamily.setdefault(
            key,
            {
                "family": m["family"],
                "subfamily": m["subfamily"],
                "core": m["core"],
                "max_freq_mhz": m["max_freq_mhz"],
                "packages": set(),
                "min_pins": 9999,
                "count": 0,
                "sample_parts": [],
                "source": m["source"],
            },
        )
        entry["count"] += 1
        if m["package"]:
            entry["packages"].add(m["package"])
        if m["pins"] is not None and m["pins"] < entry["min_pins"]:
            entry["min_pins"] = m["pins"]
        if len(entry["sample_parts"]) < 3:
            entry["sample_parts"].append(m["part"])

    subfamily_summary = []
    for v in sorted(by_subfamily.values(), key=lambda x: (x["min_pins"], x["family"], x["subfamily"])):
        subfamily_summary.append(
            {
                "family": v["family"],
                "subfamily": v["subfamily"],
                "core": v["core"],
                "max_freq_mhz": v["max_freq_mhz"],
                "min_pins": v["min_pins"] if v["min_pins"] != 9999 else None,
                "packages": sorted(v["packages"], key=lambda s: (extract_pin_count(s) or 9999, s)),
                "matching_variants": v["count"],
                "sample_parts": v["sample_parts"],
                "source": v["source"],
            }
        )

    compact_matches = [
        {
            "part": m["part"],
            "family": m["family"],
            "subfamily": m["subfamily"],
            "package": m["package"],
            "pins": m["pins"],
            "core": m["core"],
            "max_freq_mhz": m["max_freq_mhz"],
            "flash_kb": m["flash_kb"],
            "ram_kb": m["ram_kb"],
            "eth": m["peripherals"].get("ETH", 0),
            "fdcan": m["peripherals"].get("FDCAN", 0),
            "usb_fs": m["peripherals"].get("USB_FS", 0),
            "usb_hs": m["peripherals"].get("USB_HS", 0),
            "source": m["source"],
        }
        for m in matches[: max(1, limit)]
    ]

    return {
        "total_catalog_parts": len(catalog),
        "total_matches": len(matches),
        "returned_count": len(compact_matches),
        "subfamily_summary": subfamily_summary,
        "parts": compact_matches,
    }
