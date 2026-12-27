# JLCPCB — Rigid PCB manufacturing capabilities (4L)

**Scope:** Four-layer rigid FR-4 PCBs. Standard multilayer capabilities and applicable optional processes are retained. HDI limits are listed separately because they are not standard PCB design rules.

**Verified:** 2026-12-24 against [Rigid PCB Capabilities][1], supplemented by the [4-layer PCB specifications][2] and [HDI capabilities FAQ][3].

## 1. PCB specifications

| Parameter | 4L capability | Conditions / notes |
| --- | --- | --- |
| Copper layers | 4 | Rigid FR-4 |
| Controlled impedance | Available | Stackup-dependent |
| Impedance tolerance | ±10% for ≥ 50 Ω; ±5 Ω for < 50 Ω | ±5% by special request according to the general capabilities FAQ; confirm for the required stackup |
| Material | FR-4 | Grade A laminate; suppliers include Nan Ya, KB and Shengyi |
| Prepreg dielectric constant (Dk) | 7628: 4.4; 3313: 4.1; 2116: 4.16 | General published prepreg values; use the actual stackup for impedance calculations |
| Maximum dimensions | 663 × 593 mm | Thickness ≥ 0.8 mm |
| Maximum dimensions, thin board | 599 × 497 mm | Thickness < 0.8 mm |
| Extended maximum dimensions | 1016 × 596 mm | Subject to order-form availability and review |
| Minimum dimensions | 3 × 3 mm | Thickness ≥ 0.6 mm; panelization recommended for small boards |
| Minimum dimensions with castellations or plated edges | 10 × 10 mm | Thickness ≥ 0.6 mm |
| Finished thickness | 0.6, 0.8, 1.0, 1.2, 1.6, 2.0 mm | Dedicated 4L page [2]; see verification notes |
| Thickness tolerance, ≥ 1.0 mm | ±10% | Example: 1.6 mm nominal → 1.44–1.76 mm |
| Thickness tolerance, < 1.0 mm | ±0.1 mm | Example: 0.8 mm nominal → 0.7–0.9 mm |
| Outer-layer finished copper weight | 1 oz, 2 oz | |
| Inner-layer finished copper weight | 0.5 oz, 1 oz, 2 oz | Default: 0.5 oz |
| Solder mask | Green, purple, red, yellow, blue, white, black | Liquid photoimageable (LPI) |
| Surface finish | HASL (leaded or lead-free), ENIG, OSP | Availability depends on board configuration; HASL not supported at thickness ≤ 0.4 mm |
| Outline dimensional tolerance | ±0.2 mm regular CNC; ±0.1 mm precision CNC; ±0.4 mm V-score | See Section 6 |

## 2. Drilling and holes

| Parameter | 4L capability | Conditions / notes |
| --- | --- | --- |
| Drill diameter | 0.15–6.3 mm | Holes ≥ 6.3 mm are routed after a smaller pilot hole is drilled |
| Advanced minimum drill diameter | 0.10 mm | Board thickness ≤ 1.0 mm; ENIG or OSP required; additional cost |
| Finished through-hole tolerance | +0.13 / −0.08 mm | Example: 0.60 mm nominal → 0.52–0.73 mm |
| Press-fit hole tolerance | ±0.05 mm | Circular holes, finished diameter 0.55–2.0 mm; ENIG; identify specific holes in PCB order remarks |
| Recommended PTH diameter | ≥ 0.50 mm | Reduces risk of solder mask or tin remaining in the hole |
| Average hole plating thickness | 18 µm | |
| Hole position tolerance | ±0.075 mm | |
| Standard minimum via hole / pad diameter | 0.15 / 0.25 mm | |
| Advanced minimum via hole / pad diameter | 0.10 / 0.20 mm | Board thickness ≤ 1.0 mm; ENIG or OSP required |
| Via pad diameter minus hole diameter | ≥ 0.10 mm | ≥ 0.15 mm preferred |
| Preferred minimum via hole diameter | 0.20 mm | |
| Minimum non-plated hole diameter (NPTH) | 0.50 mm | Define on mechanical or keep-out layer |
| Minimum plated slot width | 0.35 mm | Multilayer capability; website also specifies 0.50 mm for pad-defined plated slots. Verify widths below 0.50 mm before ordering |
| Minimum non-plated slot width | 1.0 mm | Define in mechanical layer (GM1 or GKO) |
| Minimum plated slot length | 2 × width | |
| Plated slot width tolerance | +0.13 / −0.08 mm | Drill-formed |
| Non-plated slot width tolerance | ±0.2 mm | CNC-routed |
| Via hole-to-hole spacing | 0.20 mm | |
| Pad hole-to-hole spacing | 0.45 mm | |
| Rectangular holes or slots with sharp corners | Not supported | Rounded corners required |
| Countersink holes | Available | |

Additional costs apply to 0.10 mm and 0.15 mm via holes with any pad diameter, and to 0.20 mm or 0.25 mm via holes with pad diameter < 0.45 mm. Select the corresponding via option when ordering. The dedicated 4L page [2] lists minimum via options with a finished copper weight of 0.5 oz (H oz) and 1 oz; confirm applicability to other copper weights.

### Castellated holes

- Minimum hole diameter: 0.50 mm.
- Hole-to-board-edge dimension: ≥ 1.0 mm (manufacturer's L dimension).
- Hole-to-hole spacing: ≥ 0.50 mm.
- Minimum board size: 10 × 10 mm.
- Minimum thickness: 0.60 mm.

### Plated edges

- Minimum board size: 10 × 10 mm.
- Minimum thickness: 0.60 mm.
- Copper plating with ENIG; HASL not supported.
- At least three interruptions in edge plating for support tabs; larger boards may need more.

### Blind slots

Available for 4L FR-4 with board thickness ≥ 0.80 mm.

| Parameter | Minimum |
| --- | --- |
| Slot width (W) | 1.0 mm |
| Slot depth (D) | 0.20 mm |
| Annular width of plated blind slot (A) | 0.30 mm |
| Clearance from non-plated blind slot to pads, tracks or copper (S) | 0.20 mm |
| Remaining thickness below slot to nearest inner copper layer or substrate surface (R) | 0.20 mm |

### Backdrilling

Available for 4L FR-4 with board thickness ≥ 0.80 mm.

| Parameter | Capability |
| --- | --- |
| Through-hole diameter (D) | 0.20–0.50 mm; epoxy filling after backdrilling |
| Backdrill diameter (W) | Typically through-hole diameter + 0.20 mm |
| Backdrill depth (L) | Customizable by layer |
| Remaining dielectric to adjacent inner copper layer (T) | ≥ 0.15 mm |
| Clearance from backdrill edge to pad, track or copper (S) | ≥ 0.20 mm |

## 3. Copper tracks and pads

| Parameter | 4L capability | Conditions / notes |
| --- | --- | --- |
| Minimum track width / clearance, 1 oz | 0.09 / 0.09 mm (3.5 / 3.5 mil) | Local 3 mil track width permitted in BGA fan-out areas |
| Minimum track width / clearance, 2 oz | 0.15 / 0.15 mm (6 / 6 mil) | |
| Track width tolerance | ±20% | Example: 0.10 mm nominal → 0.08–0.12 mm |
| PTH annular ring, 1 oz | 0.20 mm recommended; 0.15 mm absolute minimum | |
| PTH annular ring, 2 oz | ≥ 0.254 mm | |
| NPTH pad annular ring | ≥ 0.45 mm recommended | 0.20 mm of copper around the hole is removed to allow sealing-film adhesion; undersized rings can disappear |
| Minimum BGA pad diameter | 0.20 mm | 0.20–0.25 mm pads require ENIG |
| BGA pad-to-track clearance | ≥ 0.10 mm recommended; ≥ 0.09 mm minimum | Filled and capped vias may be placed inside BGA pads |
| Trace-coil width / clearance, masked, 1 oz | 0.15 / 0.15 mm | |
| Trace-coil width / clearance, exposed, 1 oz | 0.25 / 0.25 mm | ENIG only; HASL poses a short-circuit risk |
| Hatched copper grid width and spacing | 0.25 mm | |
| Same-net track spacing | 0.25 mm | |
| Inner-layer via hole-to-copper clearance | 0.20 mm | |
| Inner-layer PTH pad hole-to-copper clearance | 0.30 mm | |
| Pad-to-track clearance, 1 oz | ≥ 0.10 mm | Local minimum 0.09 mm at BGA pads |
| SMD pad-to-pad clearance | ≥ 0.15 mm | Different nets |
| Minimum SMD pad dimensions | 0.25 × 0.25 mm | |
| Via hole-to-track clearance | 0.20 mm | |
| PTH-to-track clearance | 0.28 mm minimum; 0.35 mm recommended | |
| NPTH-to-track clearance | 0.20 mm | |

## 4. Solder mask

| Parameter | 4L capability | Conditions / notes |
| --- | --- | --- |
| Pad-to-mask-opening size ratio | 1:1 | Zero expansion permitted with LDI equipment; repeat orders may use previous production files |
| Solder-mask opening to adjacent track clearance | ≥ 0.09 mm | |
| Minimum pad spacing for mask bridge, 1 oz | 0.10 mm | Green, purple, red, yellow, blue |
| Minimum pad spacing for mask bridge, 1 oz | 0.13 mm | Black or white |
| Minimum pad spacing for mask bridge, 2 oz | 0.20 mm | Any color |
| Solder-mask dielectric constant (Dk) | 3.8 | |
| Solder-mask thickness | ≥ 10 µm | |

### Solder-mask-plugged vias

- No solder-mask openings on either face of the via.
- Clearance from other solder-mask openings: ≥ 0.35 mm.
- Maximum specified via diameter: 0.50 mm.

### Via-in-pad (filled and capped)

- Epoxy resin or copper paste fill followed by plating.
- Compatible via diameter: 0.15–0.55 mm.
- Copper paste is an option for higher thermal conductivity.
- Optional paid process for 4L, not the default.

## 5. Legend (silkscreen)

| Parameter | 4L capability |
| --- | --- |
| Minimum line width | 0.15 mm |
| Minimum text height | 1.0 mm (40 mil) |
| Preferred character width-to-height ratio | 1:6 |
| Preferred hollow-carved character width-to-height ratio | 1:6 |
| Minimum pad-to-silkscreen clearance | 0.15 mm |

## 6. Board outline and panelization

### CNC routing

- Copper clearance from routed board edges and routed slots: ≥ 0.20 mm.
- Board-edge dimensional tolerance: ±0.20 mm (regular) or ±0.10 mm (high precision).
- High-precision routing: minimum board dimensions 50 × 50 mm, with at least three tooling holes ≥ 1.5 mm diameter at different corners.

### V-cut (V-scoring)

| Parameter | Capability |
| --- | --- |
| Copper-to-V-cut-edge clearance | ≥ 0.40 mm |
| Board-edge dimensional tolerance | ±0.40 mm |
| Minimum PCB thickness | 0.60 mm |
| Board spacing along V-cut | 0 mm |
| Board spacing along a routed direction in a mixed panel | 1.6 or 2.0 mm |
| Panel dimensions | 70 × 70 mm minimum; 475 × 475 mm maximum |
| Groove angle | 25° |
| Minimum separation between V-cuts | 2 mm (3 mm recommended) |

### Mouse-bite panelization

| Parameter | Capability |
| --- | --- |
| Copper clearance from non-mouse-bite board edges | ≥ 0.20 mm |
| Non-mouse-bite edge dimensional tolerance | ±0.20 mm regular; ±0.10 mm high precision |
| Board spacing | 1.6 or 2.0 mm |
| Minimum tooling rail width | 3 mm |
| Tooling rail width for JLCPCB SMT assembly | 5 mm |
| Tooling hole diameter for JLCPCB SMT assembly | 2 mm |
| Fiducial diameter for JLCPCB SMT assembly | 1 mm |
| Fiducial center distance from panel edge | 3.85 mm |
| Recommended mouse-bite hole diameter | 0.50–0.80 mm |
| Recommended distance between mouse-bite holes | 0.20–0.30 mm |
| Minimum breakaway tab width | 4 mm |
| Minimum breakaway tab width with mouse bites | 5 mm |

Mouse-bite tabs leave serrated edges after separation.

### Panelization with spacing

- Minimum general board-to-board spacing: 2 mm. Use the process-specific spacing above for combinations of routing and V-scoring.

## 7. Optional HDI (4L only)

The HDI FAQ [3] confirms that 4L HDI fabrication is available. The general capabilities page [1] does not establish which lamination orders are available for every 4L stackup; confirm the selected stackup before ordering. Do not apply these limits to standard through-via boards.

| Parameter | Capability | Conditions |
| --- | --- | --- |
| Laser-drilled blind via diameter | 0.075–0.125 mm | Copper-filled; FAQ also lists processing up to 0.15 mm, subject to review |
| Mechanically drilled buried via diameter | 0.15–0.55 mm | Epoxy-filled and capped |
| Advanced minimum buried via diameter | 0.10 mm | Mechanically penetrated dielectric span ≤ 1.0 mm; aspect-ratio restrictions apply |
| Minimum track width / spacing | 3 / 3 mil | Extreme limit: 2.7 / 2.7 mil |
| Minimum PCB dimensions | 5 × 5 mm | |
| Maximum PCB dimensions | 576 × 469 mm on [1]; 560 × 460 mm on [3] | Published limits differ; confirm with JLCPCB |
| Base laminate | Nan Ya NP-175F TG170 or Shengyi S1000-2M TG170 | |
| Minimum finished thickness | 0.50 mm | HDI FAQ explicitly identifies this thickness as available for 4L |

## Verification notes

- The general rigid PCB page lists 0.4 mm among FR-4 thicknesses without assigning it specifically to 4L. The dedicated 4L page lists six standard options starting at 0.6 mm, so 0.4 mm is not included as a verified standard 4L thickness.
- The general page gives ±10% impedance tolerance; the 4L page qualifies it as ±10% at ≥ 50 Ω and ±5 Ω below 50 Ω.
- The multilayer trace/space values override the general table's 1 oz and 2 oz headline values.
- The general page's plated-slot row is inconsistent (0.35 mm for multilayer versus 0.50 mm for a pad-defined slot). Both limits are explicitly retained.
- The HDI pages disagree on maximum board dimensions and the upper laser-drilled hole diameter. The conflicting values are shown separately rather than treated as interchangeable.
- The generic 4.5 FR-4 dielectric constant applies to the two-layer board, not the 4L stackup, and is omitted.

## Sources

[1]: https://jlcpcb.com/capabilities/pcb-capabilities
[2]: https://jlcpcb.com/features/4-layer-pcb
[3]: https://jlcpcb.com/help/article/hdi-pcb-capabilities-faq

1. [JLCPCB — Rigid PCB Capabilities][1]
2. [JLCPCB — 4 Layer PCB Manufacturing][2]
3. [JLCPCB — HDI PCB Capabilities & FAQ][3]

All sources accessed 2026-12-24. Capability limits may depend on the exact order configuration; use the applicable order-form options and engineering review where required.
