"""Pure-Python parser and inspector for STM32CubeMX2 .ioc2 project bundles.

An .ioc2 file is a TOML-like text archive containing:
- Embedded files as `"File: <relative-path>" = \"\"\"<content>\"\"\"`
- Top-level `["Project Description"]` metadata (`workingAreaId`, `version`, `mx2Version`)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FILE_SECTION_RE = re.compile(
    r'^"(File:[^"]+)"\s*=\s*"""\r?\n?(.*?)"""',
    re.MULTILINE | re.DOTALL,
)
WORKING_AREA_RE = re.compile(r'^(workingAreaId\s*=\s*)"([^"]+)"', re.MULTILINE)
MX2_VERSION_RE = re.compile(r'^mx2Version\s*=\s*"([^"]+)"', re.MULTILINE)
FORMAT_VERSION_RE = re.compile(r'^version\s*=\s*"([^"]+)"', re.MULTILINE)


@dataclass
class MCUIdentity:
    variant: str | None = None
    pack_vendor: str | None = None
    pack_name: str | None = None
    pack_version: str | None = None
    raw_uid: str | None = None
    board_type: str | None = None


@dataclass
class Ioc2Document:
    path: Path
    raw_text: str
    files: dict[str, str] = field(default_factory=dict)
    working_area_id: str | None = None
    mx2_version: str | None = None
    format_version: str | None = None

    def get_json(self, rel_path: str) -> Any | None:
        key = rel_path if rel_path.startswith("File: ") else f"File: {rel_path}"
        body = self.files.get(key)
        if body is None:
            return None
        return json.loads(body)

    def find_files(self, suffix: str) -> list[str]:
        return [k for k in self.files if k.endswith(suffix)]


def parse_ioc2(path: str | Path) -> Ioc2Document:
    """Parse an .ioc2 bundle without modifying it."""
    p = Path(path).resolve()
    if not p.is_file():
        raise FileNotFoundError(f".ioc2 file not found: {p}")
    raw = p.read_text(encoding="utf-8")
    files: dict[str, str] = {}
    for m in FILE_SECTION_RE.finditer(raw):
        files[m.group(1)] = m.group(2)

    wa = WORKING_AREA_RE.search(raw)
    mx2v = MX2_VERSION_RE.search(raw)
    fv = FORMAT_VERSION_RE.search(raw)
    return Ioc2Document(
        path=p,
        raw_text=raw,
        files=files,
        working_area_id=wa.group(2) if wa else None,
        mx2_version=mx2v.group(1) if mx2v else None,
        format_version=fv.group(1) if fv else None,
    )


def extract_mcu_identity(doc: Ioc2Document) -> MCUIdentity:
    """Extract MCU part/variant and CMSIS DFP pack identity from hw-composition.store.json."""
    hw_keys = doc.find_files("hw-composition.store.json")
    for k in hw_keys:
        data = doc.get_json(k)
        if not isinstance(data, dict):
            continue
        for board in data.get("boards", []):
            uid = board.get("mcuUID")
            if not uid:
                continue
            ident = MCUIdentity(raw_uid=uid, board_type=board.get("type"))
            # Format: STMicroelectronics.stm32c5xx_dfp.2.2.0$STMicroelectronics:13::STM32C593RET6
            if "$" in uid:
                pack_part, mcu_part = uid.split("$", 1)
                parts = pack_part.split(".")
                if len(parts) >= 3:
                    ident.pack_vendor = parts[0]
                    ident.pack_name = parts[1]
                    ident.pack_version = ".".join(parts[2:])
                if "::" in mcu_part:
                    ident.variant = mcu_part.split("::")[-1]
                else:
                    ident.variant = mcu_part
            else:
                ident.variant = uid
            return ident
    return MCUIdentity()


def normalize_pin_short_name(pin_name: str) -> str:
    """Normalize die pad names like 'PA13(JTMS/SWDIO)' or 'PH0-OSC_IN(PH0)' -> 'PA13', 'PH0'."""
    base = pin_name.split("(", 1)[0].split("-", 1)[0].strip()
    return base


def extract_pinout_state(doc: Ioc2Document) -> dict[str, Any]:
    """Extract normalized pin assignments, labels, excluded pins, and conflicts from pinout.store.json."""
    store = doc.get_json(".settings/pinout.store.json") or {}
    cfg = store.get("pinout-configuration", {})
    user_cfgs = cfg.get("userConfigurations", [])
    need_cfgs = cfg.get("needConfigurations", [])

    # Labels in MX2 pinout.store.json v10 are stored as [{"position": "5", "labels": ["CLK_25M_HSE"]}, ...]
    # We index by both pin name (if provided) and package pin position.
    labels_by_pin: dict[str, list[str]] = {}
    labels_by_position: dict[str, list[str]] = {}
    raw_labels = store.get("pinout-labels", [])
    if isinstance(raw_labels, list):
        for entry in raw_labels:
            if not isinstance(entry, dict):
                continue
            pos = entry.get("position")
            pname = entry.get("pin") or entry.get("pinName") or entry.get("name")
            if isinstance(pname, dict):
                pname = pname.get("name")
            vals: list[str] = []
            if "labels" in entry and isinstance(entry["labels"], list):
                vals = [str(x) for x in entry["labels"]]
            elif "label" in entry and entry["label"]:
                vals = [str(entry["label"])]
            if not vals:
                continue
            if pos is not None:
                labels_by_position.setdefault(str(pos), []).extend(vals)
            if pname:
                labels_by_pin.setdefault(str(pname), []).extend(vals)
    elif isinstance(raw_labels, dict):
        for pname, val in raw_labels.items():
            if isinstance(val, list):
                labels_by_pin[pname] = [str(x) for x in val]
            elif val:
                labels_by_pin[pname] = [str(val)]

    assignments: dict[str, list[dict[str, Any]]] = {}

    def _record(item: dict[str, Any], source: str) -> None:
        pin_obj = item.get("pin") or {}
        sig_obj = item.get("signal") or {}
        pname = pin_obj.get("name") if isinstance(pin_obj, dict) else str(pin_obj)
        if not pname:
            return
        pos_str = str(pin_obj.get("position", "")) if isinstance(pin_obj, dict) else ""
        merged_labels = list(dict.fromkeys(labels_by_pin.get(pname, []) + labels_by_position.get(pos_str, [])))
        if merged_labels and pname not in labels_by_pin:
            labels_by_pin[pname] = merged_labels
        entry = {
            "pin": pname,
            "short_pin": normalize_pin_short_name(pname),
            "position": pos_str,
            "signal": sig_obj.get("name", ""),
            "instance": sig_obj.get("instance", ""),
            "signal_type": sig_obj.get("type", ""),
            "af": sig_obj.get("alternateFunctionId"),
            "pinned": bool(item.get("pinned", False)),
            "source": source,
            "labels": merged_labels,
        }
        assignments.setdefault(pname, []).append(entry)

    for u in user_cfgs:
        _record(u, "user")
    for n in need_cfgs:
        _record(n, "need")

    # Detect multi-signal conflicts on the same pin
    conflicts: list[dict[str, Any]] = []
    for pname, entries in assignments.items():
        distinct_sigs = sorted({(e["signal"], e["instance"]) for e in entries})
        if len(distinct_sigs) > 1:
            conflicts.append(
                {
                    "pin": pname,
                    "reason": "multiple_signals_on_pin",
                    "signals": [f"{s} ({i})" for s, i in distinct_sigs],
                }
            )

    # Also detect duplicate non-GPIO signals assigned to multiple pins
    signal_to_pins: dict[str, list[str]] = {}
    for pname, entries in assignments.items():
        for e in entries:
            sig = e["signal"]
            if sig and sig != "GPIO":
                signal_to_pins.setdefault(sig, [])
                if pname not in signal_to_pins[sig]:
                    signal_to_pins[sig].append(pname)
    for sig, pins in signal_to_pins.items():
        if len(pins) > 1:
            conflicts.append(
                {
                    "signal": sig,
                    "reason": "signal_assigned_to_multiple_pins",
                    "pins": pins,
                }
            )

    return {
        "store_version": store.get("version"),
        "assigned_pins": assignments,
        "labels": labels_by_pin,
        "labels_by_position": labels_by_position,
        "excluded_pins": store.get("pinout-excluded-pins", []),
        "gpio_groups": store.get("pinout-gpio-groups", []),
        "conflicts": conflicts,
    }


def extract_peripherals(doc: Ioc2Document) -> dict[str, Any]:
    """Extract enabled peripherals from project/.settings/peripherals.store.json."""
    periph_keys = doc.find_files("peripherals.store.json")
    enabled: dict[str, Any] = {}
    for k in periph_keys:
        data = doc.get_json(k) or {}
        cfg = data.get("configuration", {})
        if isinstance(cfg, dict):
            for name, info in cfg.items():
                enabled[name] = {
                    "driverId": info.get("driverId") if isinstance(info, dict) else None,
                    "driverConfigurationId": info.get("driverConfigurationId") if isinstance(info, dict) else None,
                }
    return enabled


def extract_clock_summary(doc: Ioc2Document) -> dict[str, Any]:
    """Extract compact summary of key oscillators, SYSCLK, buses, and peripheral clocks."""
    clk = doc.get_json(".settings/clock.store.json") or {}
    settings = clk.get("userSettings", [])
    by_id = {item.get("id"): item for item in settings if isinstance(item, dict) and item.get("id")}

    interesting_keys = [
        "HSE",
        "LSE",
        "HSI",
        "LSI",
        "PSI",
        "PSIK",
        "PSI_Clock_Mux",
        "System_Clock_Source",
        "System_Clock_Frequency",
        "HCLK_Frequency",
        "APB1_Peripheral_Clock",
        "APB2_Peripheral_Clock",
        "APB3_Peripheral_Clock",
        "USB_RNG_Clock_Source",
        "USBFS_Input_Clock",
        "ETH1_Clock_Source",
        "ETH1_Input_Clock",
        "ETH1_RMII_REF",
        "ETH1_REF_Clock_Source",
        "ETH1_REF_Input_Clock",
        "FDCAN_Clock_Source",
        "FDCAN1_Input_Clock",
        "I2C1_Clock_Source",
        "I2C1_Input_Clock",
        "USART3_Clock_Source",
        "USART3_Input_Clock",
        "TIMx_Input_Clock",
        "TIMx2_Input_Clock",
    ]
    summary: dict[str, Any] = {}
    for k in interesting_keys:
        if k in by_id:
            it = by_id[k]
            summary[k] = {
                "value": it.get("value"),
                "outFrequency": it.get("outFrequency"),
                "isLocked": it.get("isLocked"),
            }
    return {
        "total_clock_nodes": len(settings),
        "key_clocks": summary,
    }


def copy_ioc2_safely(
    source_path: str | Path,
    dest_path: str | Path,
    *,
    fresh_working_area_id: bool = True,
    backup_if_exists: bool = True,
) -> dict[str, Any]:
    """Copy an .ioc2 file atomically to dest_path, optionally assigning a fresh workingAreaId.

    Assigning a fresh workingAreaId avoids CubeMX2 backend working_area cache collisions
    when mutating a scratch/test copy of an existing project.
    """
    src = Path(source_path).resolve()
    dst = Path(dest_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Source .ioc2 not found: {src}")

    dst.parent.mkdir(parents=True, exist_ok=True)
    backup_path: Path | None = None
    if dst.exists() and backup_if_exists:
        backup_path = dst.with_suffix(dst.suffix + ".bak")
        shutil.copy2(dst, backup_path)

    content = src.read_text(encoding="utf-8")
    new_wa_id: str | None = None
    if fresh_working_area_id and src != dst:
        new_wa_id = str(uuid.uuid4())
        if WORKING_AREA_RE.search(content):
            content = WORKING_AREA_RE.sub(rf'\1"{new_wa_id}"', content, count=1)

    # Atomic write via temp file in destination directory
    fd, tmp_name = tempfile.mkstemp(prefix=".ioc2_tmp_", suffix=".ioc2", dir=str(dst.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(content)
        os.replace(tmp_name, dst)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return {
        "source": str(src),
        "destination": str(dst),
        "backup": str(backup_path) if backup_path else None,
        "workingAreaId": new_wa_id,
    }
