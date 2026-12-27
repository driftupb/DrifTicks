"""Pure-Python parser, inspector, creator, and atomic mutator for STM32CubeMX 1 `.ioc` files.

A CubeMX 1 `.ioc` file is a Java `.properties` key=value file containing:
- `Mcu.Name`, `Mcu.UserName`, `Mcu.Family`, `Mcu.Package`, `Mcu.IP0..N`, `Mcu.Pin0..N`
- `<PIN>.Signal`, `<PIN>.Mode`, `<PIN>.Locked`, `<PIN>.GPIO_Label`, `<PIN>.GPIOParameters`
- `RCC.*` clock tree settings (`RCC.HSE_VALUE`, `RCC.SYSCLKFreq_VALUE`, etc.)
- `ProjectManager.*` toolchain & code generation settings
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .cubemx1_db import find_cubemx1_root, load_cubemx1_pinout_db, resolve_mx1_mcu_xml
from .ioc2_parser import normalize_pin_short_name


def is_ioc1_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() == ".ioc"


def _unescape_prop(val: str) -> str:
    return val.replace("\\:", ":").replace("\\=", "=").replace("\\ ", " ").replace("\\\\", "\\")


def _escape_prop_key(key: str) -> str:
    return key.replace("\\", "\\\\").replace(":", "\\:").replace("=", "\\=").replace(" ", "\\ ")


def _escape_prop_val(val: str) -> str:
    return val.replace("\\", "\\\\").replace(":", "\\:")


def parse_ioc1(path: str | Path) -> dict[str, Any]:
    """Parse a CubeMX 1 `.ioc` properties file."""
    p = Path(path).resolve()
    if not p.is_file():
        raise FileNotFoundError(f".ioc file not found: {p}")
    props: dict[str, str] = {}
    comments: list[str] = []
    for raw_line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#") or line.startswith("!"):
            comments.append(raw_line)
            continue
        # Split on first unescaped '='
        m = re.match(r"^((?:\\.|[^=\\])*?)=(.*)$", line)
        if not m:
            continue
        k = _unescape_prop(m.group(1).strip())
        v = _unescape_prop(m.group(2).strip())
        props[k] = v
    return {"path": p, "props": props, "comments": comments}


def write_ioc1_atomic(path: str | Path, props: dict[str, str], comments: list[str] | None = None, backup_if_exists: bool = True) -> dict[str, Any]:
    """Atomically write a CubeMX 1 `.ioc` properties file (sorted keys, optional `.bak` backup)."""
    dst = Path(path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    backup_path: Path | None = None
    if dst.exists() and backup_if_exists:
        backup_path = dst.with_suffix(dst.suffix + ".bak")
        shutil.copy2(dst, backup_path)

    lines: list[str] = list(comments or ["#MicroXplorer Configuration settings - do not modify"])
    for k in sorted(props.keys()):
        lines.append(f"{_escape_prop_key(k)}={_escape_prop_val(props[k])}")
    content = "\n".join(lines) + "\n"

    fd, tmp_name = tempfile.mkstemp(prefix=".ioc1_tmp_", suffix=".ioc", dir=str(dst.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.replace(tmp_name, dst)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return {"destination": str(dst), "backup": str(backup_path) if backup_path else None}


def extract_ioc1_pinout_state(parsed: dict[str, Any]) -> dict[str, Any]:
    """Extract pin assignments, labels, and conflicts from a parsed `.ioc` in the same shape as `extract_pinout_state`."""
    props: dict[str, str] = parsed["props"]
    mcu_name = props.get("Mcu.Name") or props.get("Mcu.UserName") or ""
    db = load_cubemx1_pinout_db(mcu_name) if mcu_name else None

    # Collect per-pin properties (<pin_key>.Signal, .GPIO_Label, .Locked, .Mode)
    pin_props: dict[str, dict[str, str]] = {}
    for k, v in props.items():
        if "." not in k:
            continue
        prefix, field = k.rsplit(".", 1)
        if field in ("Signal", "GPIO_Label", "Locked", "Mode", "GPIOParameters", "GPIO_ModeDefaultOutputPP"):
            # Skip non-pin prefixes like Mcu, RCC, NVIC, ProjectManager, etc.
            if prefix.startswith(("Mcu", "RCC", "NVIC", "ProjectManager", "SH.", "VP_", "PCC.", "Mx", "File")):
                continue
            pin_props.setdefault(prefix, {})[field] = v

    assignments: dict[str, list[dict[str, Any]]] = {}
    labels_by_pin: dict[str, list[str]] = {}
    labels_by_position: dict[str, list[str]] = {}

    for raw_pin, pdata in pin_props.items():
        sig = pdata.get("Signal")
        lbl = pdata.get("GPIO_Label")
        pad = db.resolve_pad(raw_pin) if db else raw_pin
        if not pad:
            pad = raw_pin
        short = normalize_pin_short_name(pad)
        pos = db.pad_to_positions.get(pad, [""])[0] if db else ""

        if lbl:
            labels_by_pin.setdefault(pad, []).append(lbl)
            if pos:
                labels_by_position.setdefault(pos, []).append(lbl)

        if not sig:
            continue
        # Normalize CubeMX 1 GPIO signals (GPIO_Output, GPIO_Input, GPIO_Analog, GPIO_EXTI*) -> GPIO
        norm_sig = "GPIO" if sig.startswith("GPIO_") else sig
        chk = db.check_signal_legality(pad, norm_sig) if db else {}
        entry = {
            "pin": pad,
            "short_pin": short,
            "position": pos,
            "signal": norm_sig,
            "raw_signal": sig,
            "instance": chk.get("instance", norm_sig.split("_", 1)[0] if "_" in norm_sig else norm_sig),
            "signal_type": chk.get("type", ""),
            "af": chk.get("af"),
            "pinned": pdata.get("Locked", "false").lower() == "true",
            "source": "ioc1",
            "labels": labels_by_pin.get(pad, []),
        }
        assignments.setdefault(pad, []).append(entry)

    # Detect conflicts (duplicate non-GPIO signals on multiple pins)
    conflicts: list[dict[str, Any]] = []
    sig_to_pins: dict[str, list[str]] = {}
    for pad, entries in assignments.items():
        if len({e["signal"] for e in entries}) > 1:
            conflicts.append({"pin": pad, "reason": "multiple_signals_on_pin", "signals": [e["signal"] for e in entries]})
        for e in entries:
            if e["signal"] != "GPIO":
                sig_to_pins.setdefault(e["signal"], []).append(pad)
    for sig, pins in sig_to_pins.items():
        if len(pins) > 1:
            conflicts.append({"signal": sig, "reason": "signal_assigned_to_multiple_pins", "pins": pins})

    return {
        "store_version": props.get("File.Version"),
        "assigned_pins": assignments,
        "labels": labels_by_pin,
        "labels_by_position": labels_by_position,
        "excluded_pins": [],
        "gpio_groups": [],
        "conflicts": conflicts,
    }


def inspect_ioc1(path: str | Path) -> dict[str, Any]:
    """Inspect a CubeMX 1 `.ioc` file, returning the same compact schema as `inspect_ioc2`."""
    parsed = parse_ioc1(path)
    props: dict[str, str] = parsed["props"]
    mcu_name = props.get("Mcu.Name") or props.get("Mcu.UserName") or ""
    family = props.get("Mcu.Family", "")
    pkg = props.get("Mcu.Package", "")
    mx_ver = props.get("MxCube.Version", "")

    pinout = extract_ioc1_pinout_state(parsed)
    ips = sorted({v for k, v in props.items() if re.match(r"^Mcu\.IP\d+$", k)})
    rcc_keys = {k.removeprefix("RCC."): v for k, v in props.items() if k.startswith("RCC.") and ("Freq" in k or "VALUE" in k or "Source" in k or "OSC" in k)}

    package_info: dict[str, Any] = {"package_name": pkg}
    if mcu_name:
        try:
            db = load_cubemx1_pinout_db(mcu_name)
            package_info.update(
                {
                    "package_name": db.package_name or pkg,
                    "package_type": db.package_type,
                    "num_ios": db.characteristics.get("NbIOs"),
                    "pinout_descriptor": str(db.path),
                }
            )
        except Exception as exc:
            package_info["error"] = str(exc)

    compact_pins: list[dict[str, Any]] = []
    for _, entries in sorted(
        pinout["assigned_pins"].items(),
        key=lambda kv: int(kv[1][0]["position"]) if kv[1] and kv[1][0]["position"].isdigit() else 999,
    ):
        for e in entries:
            compact_pins.append(
                {
                    "position": e["position"],
                    "pin": e["short_pin"],
                    "signal": e["signal"],
                    "raw_signal": e.get("raw_signal"),
                    "af": e["af"],
                    "instance": e["instance"],
                    "pinned": e["pinned"],
                    "source": e["source"],
                    "labels": e["labels"],
                }
            )

    mx1_root = find_cubemx1_root()
    return {
        "file": str(parsed["path"]),
        "format": "cubemx1_ioc",
        "mx1_version": mx_ver,
        "format_version": props.get("File.Version"),
        "mcu": {
            "variant": mcu_name,
            "family": family,
            "pack_vendor": "STMicroelectronics",
            "pack_name": f"cubemx1_{family.lower()}" if family else "cubemx1",
            "pack_version": props.get("MxDb.Version", ""),
        },
        "package": package_info,
        "enabled_peripherals": ips,
        "clock_summary": {"total_rcc_keys": sum(1 for k in props if k.startswith("RCC.")), "key_clocks": rcc_keys},
        "assigned_pin_count": len(compact_pins),
        "assigned_pins": compact_pins,
        "labels": pinout["labels"],
        "conflicts": pinout["conflicts"],
        "cli_available": bool(mx1_root and (mx1_root / "STM32CubeMX.exe").is_file()),
        "cli_path": str(mx1_root / "STM32CubeMX.exe") if mx1_root else None,
    }


def create_ioc1_file(
    mcu: str,
    project_name: str,
    project_location: str | Path,
    *,
    toolchain: str = "CMake",
    overwrite: bool = False,
) -> dict[str, Any]:
    """Create a valid minimal CubeMX 1 `.ioc` file directly from local CubeMX 1 MCU XML metadata (<30 ms)."""
    info = resolve_mx1_mcu_xml(mcu)
    db = load_cubemx1_pinout_db(info["ref_name"])
    loc = Path(project_location).resolve()
    loc.mkdir(parents=True, exist_ok=True)
    out_ioc = loc / f"{project_name.strip()}.ioc"
    if out_ioc.exists() and not overwrite:
        return {"ok": False, "error": f"Target .ioc already exists: {out_ioc} (pass overwrite=True to replace)."}

    props: dict[str, str] = {
        "File.Version": "6",
        "KeepUserPlacement": "false",
        "Mcu.CPN": mcu.strip(),
        "Mcu.Family": info["family"],
        "Mcu.IP0": "NVIC",
        "Mcu.IP1": "RCC",
        "Mcu.IP2": "SYS",
        "Mcu.IPNb": "3",
        "Mcu.Name": info["ref_name"],
        "Mcu.Package": db.package_name,
        "Mcu.PinsNb": "0",
        "Mcu.UserName": info["ref_name"],
        "MxCube.Version": "6.14.0",
        "MxDb.Version": db.meta.get("pack_version", "DB.6.0.140"),
        "ProjectManager.DeviceId": info["ref_name"],
        "ProjectManager.ProjectName": project_name.strip(),
        "ProjectManager.TargetToolchain": toolchain,
    }
    write_ioc1_atomic(out_ioc, props, backup_if_exists=overwrite)
    return {
        "ok": True,
        "format": "cubemx1_ioc",
        "mcu": info["ref_name"],
        "package": db.package_name,
        "project_name": project_name.strip(),
        "project_location": str(loc),
        "ioc_path": str(out_ioc),
    }


def assign_pins_ioc1(
    path: str | Path,
    assignments: list[dict[str, Any]],
    output_path: str | Path,
    pin_signals: bool = True,
) -> dict[str, Any]:
    """Safely validate and apply pin -> signal/label assignments to a CubeMX 1 `.ioc` copy."""
    parsed = parse_ioc1(path)
    props = dict(parsed["props"])
    mcu_name = props.get("Mcu.Name") or props.get("Mcu.UserName") or ""
    db = load_cubemx1_pinout_db(mcu_name)

    # Pre-validate every assignment against CubeMX 1 XML pinout DB
    precheck_errors: list[dict[str, Any]] = []
    ops: list[dict[str, Any]] = []
    for idx, item in enumerate(assignments):
        pin_q = str(item.get("pin", "")).strip()
        sig_q = item.get("signal")
        label_q = item.get("label")
        lock_pin = bool(item.get("pinned", pin_signals))

        pad = db.resolve_pad(pin_q)
        if not pad:
            precheck_errors.append({"index": idx, "pin": pin_q, "error": f"Unknown pin '{pin_q}' on {mcu_name}"})
            continue
        canonical_sig: str | None = None
        raw_ioc_sig: str | None = None
        if sig_q:
            sq = str(sig_q).strip()
            check_sig = "GPIO" if sq.startswith("GPIO_") else sq
            chk = db.check_signal_legality(pad, check_sig)
            if not chk["valid"]:
                precheck_errors.append({"index": idx, "pin": normalize_pin_short_name(pad), "signal": sq, **chk})
                continue
            canonical_sig = chk["signal"]
            raw_ioc_sig = sq if sq.startswith("GPIO_") else ("GPIO_Output" if canonical_sig == "GPIO" else canonical_sig)
        ops.append({"pad": pad, "short_pin": normalize_pin_short_name(pad), "signal": canonical_sig, "raw_sig": raw_ioc_sig, "label": str(label_q).strip() if label_q else None, "locked": lock_pin})

    if precheck_errors:
        return {
            "ok": False,
            "stage": "cubemx1_xml_precheck",
            "errors": precheck_errors,
            "message": "Aborted before modifying any file due to illegal pin/signal assignments.",
        }

    # Existing Mcu.Pin* list & Mcu.IP* list
    existing_pins = [v for k, v in sorted(props.items()) if re.match(r"^Mcu\.Pin\d+$", k)]
    existing_ips = [v for k, v in sorted(props.items()) if re.match(r"^Mcu\.IP\d+$", k)]

    results = []
    for op in ops:
        pad = op["pad"]
        if op["raw_sig"]:
            props[f"{pad}.Signal"] = op["raw_sig"]
            props[f"{pad}.Locked"] = "true" if op["locked"] else "false"
            if pad not in existing_pins:
                existing_pins.append(pad)
            if op["signal"] and op["signal"] != "GPIO":
                inst = op["signal"].split("_", 1)[0]
                if inst not in existing_ips:
                    existing_ips.append(inst)
        if op["label"]:
            props[f"{pad}.GPIO_Label"] = op["label"]
            gp = props.get(f"{pad}.GPIOParameters", "")
            parts = [x for x in gp.split(",") if x]
            if "GPIO_Label" not in parts:
                parts.append("GPIO_Label")
                props[f"{pad}.GPIOParameters"] = ",".join(parts)
        results.append({"pin": op["short_pin"], "die_pad": pad, "signal": op["raw_sig"], "label": op["label"], "ok": True})

    # Rebuild Mcu.Pin0..N and Mcu.IP0..N cleanly
    for k in list(props.keys()):
        if re.match(r"^Mcu\.Pin\d+$", k) or re.match(r"^Mcu\.IP\d+$", k):
            del props[k]
    for i, pin_name in enumerate(existing_pins):
        props[f"Mcu.Pin{i}"] = pin_name
    props["Mcu.PinsNb"] = str(len(existing_pins))
    for i, ip_name in enumerate(existing_ips):
        props[f"Mcu.IP{i}"] = ip_name
    props["Mcu.IPNb"] = str(len(existing_ips))

    write_info = write_ioc1_atomic(output_path, props, comments=parsed["comments"], backup_if_exists=True)
    return {
        "ok": True,
        "format": "cubemx1_ioc",
        "output_path": write_info["destination"],
        "backup": write_info["backup"],
        "applied_count": len(results),
        "error_count": 0,
        "errors": [],
        "saved": True,
        "results": results,
    }


def generate_code_ioc1(
    ioc_path: str | Path,
    destination: str | Path,
    *,
    toolchain: str = "CMake",
    timeout: int = 180,
) -> dict[str, Any]:
    """Run CubeMX 1 CLI script (`config load` + `project generate`) to generate firmware from an `.ioc`."""
    mx1_root = find_cubemx1_root()
    if not mx1_root:
        return {"ok": False, "error": "STM32CubeMX 1 installation not found."}
    java = mx1_root / "jre" / "bin" / "java.exe"
    jar = mx1_root / "STM32CubeMX.exe"
    if not java.is_file() or not jar.is_file():
        return {"ok": False, "error": f"CubeMX 1 JRE/JAR not found under {mx1_root}"}

    src = Path(ioc_path).resolve()
    dst = Path(destination).resolve()
    dst.mkdir(parents=True, exist_ok=True)
    proj_name = src.stem

    script_text = "\n".join(
        [
            f'config load "{src}"',
            f'project path "{dst}"',
            f'project name "{proj_name}"',
            f'project toolchain "{toolchain}"',
            "project generate",
            "exit",
        ]
    ) + "\n"

    fd, script_path = tempfile.mkstemp(prefix="cubemx1_gen_", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(script_text)
        proc = subprocess.run(
            [str(java), "-jar", str(jar), "-q", script_path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"CubeMX 1 code generation timed out after {timeout}s"}
    finally:
        try:
            os.unlink(script_path)
        except OSError:
            pass

    gen_files = sorted(str(p.relative_to(dst)) for p in dst.rglob("*") if p.is_file())
    return {
        "ok": proc.returncode == 0 and len(gen_files) > 0,
        "format": f"cubemx1_{toolchain}",
        "ioc_path": str(src),
        "destination": str(dst),
        "returncode": proc.returncode,
        "generated_file_count": len(gen_files),
        "sample_files": gen_files[:25],
    }
