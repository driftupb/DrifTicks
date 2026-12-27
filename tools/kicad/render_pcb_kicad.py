#!/usr/bin/env python3
"""
Reproducible KiCad 10 native raytraced 3D render pipeline for DrifTicks-REV1.

Strictly read-only on the .kicad_pcb and project/library files.
Generates a 9-shot showcase pack into hardware/review/renders/.

Usage:
    python tools/kicad/render_pcb_kicad.py
    python tools/kicad/render_pcb_kicad.py --width 3840 --height 2160
    python tools/kicad/render_pcb_kicad.py --shots 01_hero_3q_bnc_logo 08_closeup_stm32_drift
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


DEFAULT_KICAD_CLI = r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PCB = REPO_ROOT / "hardware" / "DriftTicks-REV1" / "DrifTicks-REV1.kicad_pcb"
DEFAULT_OUT_DIR = REPO_ROOT / "hardware" / "review" / "renders"


@dataclass(frozen=True)
class LightingPreset:
    top: str
    bottom: str
    side: str
    camera: str
    side_elevation: str


# Sculpted studio lighting: restrained cool top fill prevents MagJack/metal blowout,
# strong warm low-angle side key (24 deg) carves BNC barrels, STM32 gull-wing pins,
# gold SMA brass, and solder-mask trace relief; gentle cool camera fill keeps silkscreen crisp.
LIGHTING_3D_STUDIO = LightingPreset(
    top="0.18,0.20,0.24",
    bottom="0.10,0.11,0.13",
    side="0.88,0.80,0.68",
    camera="0.30,0.32,0.36",
    side_elevation="24",
)

# Balanced orthographic lighting: even illumination for flat top/bottom inspection
# while preserving copper trace relief and ENIG gold sheen without specular glare.
LIGHTING_ORTHO = LightingPreset(
    top="0.32,0.34,0.36",
    bottom="0.38,0.40,0.42",
    side="0.68,0.64,0.58",
    camera="0.34,0.35,0.36",
    side_elevation="32",
)


@dataclass(frozen=True)
class RenderShot:
    name: str
    description: str
    lighting: LightingPreset
    background: str = "opaque"
    perspective: bool = True
    floor: bool = True
    side: str | None = None
    rotate: str | None = None
    pivot: str | None = None
    pan: str | None = None
    zoom: float = 1.0


SHOTS: list[RenderShot] = [
    RenderShot(
        name="01_hero_3q_bnc_logo",
        description="Hero 3/4 view: BNC edge, DRIFT logo, STM32, SMA & MagJack",
        lighting=LIGHTING_3D_STUDIO,
        background="opaque",
        perspective=True,
        floor=True,
        rotate="-50,0,28",
        pivot="0,-0.6,0",
        zoom=0.78,
    ),
    RenderShot(
        name="02_hero_3q_io_edge",
        description="Opposite 3/4 view: USB-C, CAN-FD, SMA, MagJack & side profile",
        lighting=LIGHTING_3D_STUDIO,
        background="opaque",
        perspective=True,
        floor=True,
        rotate="-52,0,152",
        pivot="0,-0.25,0",
        zoom=0.78,
    ),
    RenderShot(
        name="03_hero_3q_transparent",
        description="Hero 3/4 view with transparent background for README/docs",
        lighting=LIGHTING_3D_STUDIO,
        background="transparent",
        perspective=True,
        floor=True,
        rotate="-50,0,28",
        pivot="0,-0.6,0",
        zoom=0.78,
    ),
    RenderShot(
        name="04_top_ortho",
        description="Orthographic top view with board stackup colors",
        lighting=LIGHTING_ORTHO,
        background="opaque",
        perspective=False,
        floor=False,
        side="top",
        pivot="0,-0.45,0",
        zoom=0.76,
    ),
    RenderShot(
        name="05_bottom_ortho",
        description="Orthographic bottom view with board stackup colors",
        lighting=LIGHTING_ORTHO,
        background="opaque",
        perspective=False,
        floor=False,
        side="bottom",
        pivot="0,-0.45,0",
        zoom=0.76,
    ),
    RenderShot(
        name="06_front_bnc_edge",
        description="Low-angle edge shot across the 4 BNC connectors",
        lighting=LIGHTING_3D_STUDIO,
        background="opaque",
        perspective=True,
        floor=True,
        rotate="-72,0,12",
        pivot="0,-1.8,0",
        zoom=0.98,
    ),
    RenderShot(
        name="07_back_io_edge",
        description="Low-angle edge shot across USB-C, CAN-FD, SMA & MagJack",
        lighting=LIGHTING_3D_STUDIO,
        background="opaque",
        perspective=True,
        floor=True,
        rotate="-73,0,166",
        pivot="0,1.2,0",
        zoom=1.02,
    ),
    RenderShot(
        name="08_closeup_stm32_drift",
        description="Macro closeup across STM32H725ZET6, DRIFT logo & passives",
        lighting=LIGHTING_3D_STUDIO,
        background="opaque",
        perspective=True,
        floor=True,
        rotate="-38,0,18",
        pivot="-0.35,-1.05,0",
        zoom=1.85,
    ),
    RenderShot(
        name="09_closeup_rf_eth",
        description="Macro closeup across MAX-M10M, SMA, LAN8742A & MagJack",
        lighting=LIGHTING_3D_STUDIO,
        background="opaque",
        perspective=True,
        floor=True,
        rotate="-40,0,-24",
        pivot="1.95,2.75,0",
        zoom=1.85,
    ),
]


def resolve_kicad_cli(explicit: str | None) -> str:
    if explicit:
        return explicit
    if Path(DEFAULT_KICAD_CLI).is_file():
        return DEFAULT_KICAD_CLI
    found = shutil.which("kicad-cli")
    if found:
        return found
    raise FileNotFoundError(
        f"kicad-cli not found at {DEFAULT_KICAD_CLI!r} or on PATH. Pass --kicad-cli."
    )


def build_command(
    cli: str,
    pcb: Path,
    out_file: Path,
    shot: RenderShot,
    width: int,
    height: int,
    quality: str,
) -> list[str]:
    cmd = [
        cli,
        "pcb",
        "render",
        "--output",
        str(out_file),
        "--width",
        str(width),
        "--height",
        str(height),
        "--quality",
        quality,
        "--use-board-stackup-colors",
        "--background",
        shot.background,
        "--zoom",
        f"{shot.zoom:.2f}",
        "--light-top",
        shot.lighting.top,
        "--light-bottom",
        shot.lighting.bottom,
        "--light-side",
        shot.lighting.side,
        "--light-camera",
        shot.lighting.camera,
        "--light-side-elevation",
        shot.lighting.side_elevation,
    ]
    if shot.perspective:
        cmd.append("--perspective")
    if shot.floor:
        cmd.append("--floor")
    if shot.side:
        cmd.extend(["--side", shot.side])
    if shot.rotate:
        cmd.extend(["--rotate", shot.rotate])
    if shot.pivot:
        cmd.extend(["--pivot", shot.pivot])
    if shot.pan:
        cmd.extend(["--pan", shot.pan])
    cmd.append(str(pcb))
    return cmd


def main() -> int:
    parser = argparse.ArgumentParser(description="Render DrifTicks-REV1 3D showcase pack via KiCad 10 CLI.")
    parser.add_argument("--kicad-cli", default=None, help="Path to kicad-cli executable.")
    parser.add_argument("--pcb", type=Path, default=DEFAULT_PCB, help="Path to .kicad_pcb file (read-only).")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="Output directory for PNG renders.")
    parser.add_argument("--width", type=int, default=2560, help="Output image width in pixels (default: 2560).")
    parser.add_argument("--height", type=int, default=1440, help="Output image height in pixels (default: 1440).")
    parser.add_argument("--quality", default="high", choices=["basic", "high", "user", "job_settings"])
    parser.add_argument("--shots", nargs="*", default=None, help="Optional subset of shot names to render.")
    args = parser.parse_args()

    cli = resolve_kicad_cli(args.kicad_cli)
    if not args.pcb.is_file():
        print(f"ERROR: PCB file not found: {args.pcb}", file=sys.stderr)
        return 1

    args.out_dir.mkdir(parents=True, exist_ok=True)

    selected = SHOTS
    if args.shots:
        want = set(args.shots)
        selected = [s for s in SHOTS if s.name in want]
        missing = want - {s.name for s in selected}
        if missing:
            print(f"ERROR: Unknown shot(s): {sorted(missing)}", file=sys.stderr)
            return 2

    total_t0 = time.time()
    print(f"Rendering {len(selected)} shot(s) at {args.width}x{args.height} (quality={args.quality})")
    print(f"PCB: {args.pcb}")
    print(f"Out: {args.out_dir}\n", flush=True)

    for idx, shot in enumerate(selected, 1):
        out_file = args.out_dir / f"{shot.name}.png"
        cmd = build_command(cli, args.pcb, out_file, shot, args.width, args.height, args.quality)
        print(f"[{idx}/{len(selected)}] {shot.name}.png — {shot.description}", flush=True)
        t0 = time.time()
        res = subprocess.run(cmd, capture_output=True, text=True)
        dt = time.time() - t0
        if res.returncode != 0:
            print(f"  FAILED (rc={res.returncode}) after {dt:.1f}s:\n{res.stderr}", file=sys.stderr)
            return res.returncode
        size_kb = out_file.stat().st_size / 1024.0
        print(f"  OK ({dt:.1f}s, {size_kb:.0f} KB)", flush=True)

    print(f"\nAll {len(selected)} renders complete in {time.time() - total_t0:.1f}s.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
