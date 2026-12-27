# DrifTicks REV1 — revision 15.2 clearance and grid correction

24 December 2026 | KiCad 10.0.6 | Presentation correction of revision 15.1.

## Changes

- Retained the saved BNC power-unit placement above the signal lines, eliminating the reported supply-pin/input-wire crossings on all four channels. Standardized the unit reference/value placement.
- Corrected the LAN8742A symbol body and top power-pin lettering in both the project symbol library and the embedded schematic. The top body edge moves 2.54 mm; the top pin strokes and lettering are shorter. Pin names, pin numbers, electrical types, anchor coordinates, component properties and footprints are unchanged. Cleared CLK_50M_PHY from R50 text and C33 from the upper body edge.
- Cleared TP10, R78/TP11, R1, R17, TP45/R20, U15 and TP51–54 text; the four status LED reference/value pairs are aligned below the circuit instead of overlapping the LED bodies.
- Reconnected the OR_5V wire between power sections, the common 1.8 V bypass and VREF1/pull-up rails, the 3.3 V translated-I2C pull-up pair, and the PHY strap/pull-up bank. Section edges are interrupted where the OR_5V wire passes. Kept separated same-name MCU/debug/USB connections where continuous routes would cross functional sections.
- Added thirteen unprefixed patterns in `net_settings.netclass_patterns` to match 33 actual global-net names that previously fell through to Default. Preserved the existing hierarchical/local patterns, class definitions, widths and colors, and all other project settings. These are intended netclass assignments, not new net names or electrical connections. No arbitrary class was assigned to unrelated, previously unclassified nets.
- Snapped all top-level graphic rectangle corners, polyline vertices, text/image anchors, and sheet box positions/sizes/captions to 50 mil (1.27 mm). Checked 934 coordinate pairs: 114 rectangle, 372 polyline, 411 text, 36 sheet and one image pair; zero off-grid.
- Removed a stray 0.0508 mm isolated wire already present in the saved baseline, which had caused one unconnected-endpoint ERC warning. No net-to-pin membership changed.

## Verification

| Check | Result |
|---|---:|
| Components (baseline / final) | 288 / 288 |
| Nets (baseline / final) | 177 / 177 |
| Net-to-pin memberships (baseline / final) | 715 / 715 |
| Component property / assembly-flag differences | 0 |
| Net name / pin membership differences | 0 |
| BOM CSV | Byte-identical |
| ERC violations (baseline / final) | 1 / 0 |
| Four-way junctions / unsplit | 11 / 0 |
| Symbol-wire, ground-wire, symbol-symbol collisions reported by project audit | 0 |
| Additional pin-stroke/wire and unintended pin-stroke/pin-stroke intersections | 0 |
| Significant plotted-text/text overlap candidates | 0 |
| Text/wire candidates for inspected reference and value fields | 0 |
| Off-grid graphic coordinate pairs | 0 of 934 |

BOM SHA-256: `BBBE4E1CA284694CC197FE34E04DCF26810A3AE26501F4E10327091228C8162E` (identical to rev15.1).

The previous audit's body-box check alone was insufficient for the reported lettering and pin-stroke issues. The supplementary audit evaluates actual symbol-unit pin strokes against orthogonal wire segments and other pin strokes; intentional stacked anchors are not classified as unwanted crossings. Plotted-text bounding boxes are screened for overlaps and field/wire intersections. Remaining foreign-body bounding-box candidates were reviewed as intentional pin names or a triangle-box false positive. This is a geometric and visual screen, not proof against every possible glyph-level overlap in every editor zoom/theme. The original project ERC ignore policy remains unchanged; the existing four-way-junction rule is additionally checked independently.

All ten pages were rendered, visually reviewed, and dense affected regions examined at greater magnification. Every live PDF page raster matches the staged reviewed output. The installed ten schematics, project settings file and custom symbol library match the staged files byte-for-byte; the PCB, human schematic, and library tables were protected and unchanged. The updated PDF is `DrifTicks-REV1_rev152_multisheet.pdf`.

Original saved files, netlist and BOM baseline, scripts, cropped visual evidence and verification exports are in the separate `DrifTicks-cleanup-20261224` scratch directory. The previous revision's scratch directory was not altered.
