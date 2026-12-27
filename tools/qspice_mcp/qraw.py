"""QSPICE `.qraw` binary waveform file parser.

Reuses and hardens the binary parsing logic from `hardware/sim/qspice/run_qspice_sims.py`
with full metadata extraction (title, plotname, flags, variable types) and support for
both real (transient/DC/OP) and complex (AC) binary layouts.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

import numpy as np


@dataclass
class QrawData:
    """Parsed QSPICE `.qraw` dataset."""

    path: Path
    title: str
    plotname: str
    flags: list[str]
    is_complex: bool
    n_vars: int
    n_pts: int
    x_name: str
    var_names: list[str]
    var_types: dict[str, str]
    data: dict[str, np.ndarray]

    @property
    def analysis_type(self) -> str:
        """Infer compact analysis type from plotname/flags/x_name."""
        pn = self.plotname.lower()
        if "ac" in pn or self.is_complex or self.x_name == "frequency":
            return "ac"
        if "transient" in pn or self.x_name == "time":
            return "tran"
        if "dc" in pn:
            return "dc"
        if "operating" in pn:
            return "op"
        if "noise" in pn:
            return "noise"
        return pn or "unknown"

    def resolve_signal(self, name: str) -> str:
        """Resolve a user-supplied signal name to a canonical key in `self.data`.

        Supports exact case-insensitive matches as well as bare node names
        (e.g. ``v5_out`` -> ``v(v5_out)``) when unambiguous.
        """
        key = name.strip().lower()
        if key in self.data:
            return key
        v_key = f"v({key})"
        if v_key in self.data:
            return v_key
        i_key = f"i({key})"
        if i_key in self.data:
            return i_key
        available = ", ".join(self.var_names[:20])
        suffix = f" ... (+{len(self.var_names) - 20} more)" if len(self.var_names) > 20 else ""
        raise KeyError(
            f"Signal '{name}' not found in {self.path.name}. Available signals: {available}{suffix}"
        )


def _parse_header(header: str, raw_path: Path) -> dict[str, Any]:
    title_m = re.search(r"^Title:\s*(.*)$", header, re.M)
    plot_m = re.search(r"^Plotname:\s*(.*)$", header, re.M)
    flags_m = re.search(r"^Flags:\s*(.*)$", header, re.M)
    nvars_m = re.search(r"No\.\s*Variables:\s*(\d+)", header)
    npts_m = re.search(r"No\.\s*Points:\s*(\d+)", header)

    if not nvars_m or not npts_m:
        raise ValueError(f"Malformed .qraw header in {raw_path}: missing variable or point count")

    n_vars = int(nvars_m.group(1))
    n_pts = int(npts_m.group(1))
    flags_str = flags_m.group(1).strip() if flags_m else ""
    flags = [f.strip().lower() for f in re.split(r"[\s,]+", flags_str) if f.strip()]
    is_complex = "complex" in flags

    if "Variables:" not in header:
        raise ValueError(f"Malformed .qraw header in {raw_path}: missing Variables section")

    vars_section = header.split("Variables:", 1)[1]
    var_names: list[str] = []
    var_types: dict[str, str] = {}
    for line in vars_section.splitlines():
        m = re.match(r"^\s*(\d+)\s+(\S+)(?:\s+(\S+))?", line)
        if m:
            vname = m.group(2)
            vtype = (m.group(3) or "unknown").lower()
            var_names.append(vname)
            var_types[vname.lower()] = vtype

    if len(var_names) != n_vars:
        raise ValueError(
            f"Header mismatch in {raw_path}: expected {n_vars} variables, parsed {len(var_names)}"
        )

    return {
        "title": title_m.group(1).strip() if title_m else "",
        "plotname": plot_m.group(1).strip() if plot_m else "",
        "flags": flags,
        "is_complex": is_complex,
        "n_vars": n_vars,
        "n_pts": n_pts,
        "var_names": var_names,
        "var_types": var_types,
    }


def load_qraw(raw_path: str | Path) -> QrawData:
    """Parse a QSPICE `.qraw` binary file into a `QrawData` object."""
    path = Path(raw_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f".qraw file not found: {path}")

    blob = path.read_bytes()
    idx = blob.find(b"Binary:")
    if idx < 0:
        raise ValueError(f"No 'Binary:' marker found in {path} (only binary .qraw files are supported)")
    nl = blob.find(b"\n", idx)
    if nl < 0:
        raise ValueError(f"No newline after 'Binary:' marker in {path}")

    header = blob[:idx].decode("latin1")
    payload = blob[nl + 1 :]
    meta = _parse_header(header, path)

    n_vars: int = meta["n_vars"]
    n_pts: int = meta["n_pts"]
    is_complex: bool = meta["is_complex"]
    var_names: list[str] = meta["var_names"]
    lower_names = [v.lower() for v in var_names]

    if n_pts == 0:
        out = {name: np.array([], dtype="<c16" if (is_complex and i > 0) else "<f8") for i, name in enumerate(lower_names)}
    elif is_complex:
        bpp = len(payload) // n_pts
        if bpp == 8 + (n_vars - 1) * 16:
            dt = np.dtype([(lower_names[0], "<f8")] + [(v, "<c16") for v in lower_names[1:]])
            rec = np.frombuffer(payload, dtype=dt, count=n_pts)
            out = {k: np.array(rec[k], copy=False) for k in dt.names}
        elif bpp == n_vars * 16:
            arr = np.frombuffer(payload, dtype="<c16", count=n_pts * n_vars).reshape((n_pts, n_vars))
            out = {lower_names[0]: arr[:, 0].real}
            for i in range(1, n_vars):
                out[lower_names[i]] = arr[:, i]
        elif bpp == 8 + (n_vars - 1) * 8:
            # 8-byte float64 frequency + 8-byte complex64 variables
            dt = np.dtype([(lower_names[0], "<f8")] + [(v, "<c8") for v in lower_names[1:]])
            rec = np.frombuffer(payload, dtype=dt, count=n_pts)
            out = {k: np.array(rec[k], copy=False) for k in dt.names}
        else:
            raise ValueError(
                f"Unsupported complex .qraw record size in {path}: {bpp} bytes/pt for {n_vars} vars"
            )
    else:
        bpp = len(payload) // n_pts
        if bpp == n_vars * 8:
            arr = np.frombuffer(payload, dtype="<f8", count=n_pts * n_vars).reshape((n_pts, n_vars))
            out = {lower_names[i]: arr[:, i] for i in range(n_vars)}
        elif bpp == 8 + (n_vars - 1) * 4:
            # 8-byte float64 time/x + 4-byte float32 variables
            dt = np.dtype([(lower_names[0], "<f8")] + [(v, "<f4") for v in lower_names[1:]])
            rec = np.frombuffer(payload, dtype=dt, count=n_pts)
            out = {k: np.array(rec[k], dtype="<f8") for k in dt.names}
        else:
            raise ValueError(
                f"Unsupported real .qraw record size in {path}: {bpp} bytes/pt for {n_vars} vars"
            )

    return QrawData(
        path=path,
        title=meta["title"],
        plotname=meta["plotname"],
        flags=meta["flags"],
        is_complex=is_complex,
        n_vars=n_vars,
        n_pts=n_pts,
        x_name=lower_names[0] if lower_names else "",
        var_names=var_names,
        var_types=meta["var_types"],
        data=out,
    )
