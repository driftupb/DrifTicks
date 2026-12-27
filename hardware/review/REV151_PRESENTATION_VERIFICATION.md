# DrifTicks REV1 — presentation revision 15.1

24 December 2026 | KiCad 10.0.6 | Presentation-only revision; prototype validation pending.

## Scope

The existing ten-sheet hierarchy was retained. The source of truth for electrical equivalence was the live revision immediately before this work, not the older rev100 or rev110 review exports. The updated ten native schematic files are in `hardware/DriftTicks-REV1/`. The project settings, PCB, human schematic, symbol library and library tables were not changed.

The companion PDF is `DrifTicks-REV1_rev151_multisheet.pdf`, exported from the updated live root sheet. It has eight A3 pages and two A4 pages (Ethernet and CAN/LEDs/mechanics). The original schematic files, scripts, baseline and verification exports are retained outside the repository in the redesign scratch directory.

## Presentation changes

| Page | Drawing organization |
|---|---|
| 1 | Cover with actual project logo, readable index, revision record and clickable navigation. |
| 2 | Native, editable timing-centric system flow diagram and startup dependency timeline. The horizontal axis is event order, not elapsed time. |
| 3 | Navigable project sheet objects, named boundary ports and grouped interface lines; distinct clock and supply paths. |
| 4 | Independent input OR-ing, shared eFuse and regulator sections; localized operating limits and power probe directory. |
| 5 | USB-C, STDC14 and MCU I/O/power sections, interface captions at the relevant pin groups and debug probe directory. |
| 6 | PHY/magnetics and RMII grouping, compact power-on strap table and reset/layout note. |
| 7 | RF, active antenna supervision and receiver interfaces kept together; localized notes, antenna state map and probe references. |
| 8 | Frequency synthesis and translated I2C sections, nominal clock-frequency and address tables, configuration notes. |
| 9 | Matching two-by-two BNC channel sections on A3; static load estimates and bench/layout notes. |
| 10 | Separate CAN-FD, indicators, mounting holes and ground probe-return sections. |

The graphical treatment uses proportional documentation typography, muted neutral section frames, a consistent heading hierarchy, and purpose-specific annotation colors. Existing circuit symbol lettering and the established signal/netclass colors remain native KiCad graphics. No new sheet-pin endpoints were created: page 3 shows references to the existing global-label interconnect rather than introducing a second electrical connection mechanism. Existing sheet links remain present in the plotted PDF.

## Electrical verification

| Check | Result |
|---|---:|
| Netlist component references, baseline / final | 288 / 288 |
| Named nets, baseline / final | 177 / 177 |
| Net-to-terminal memberships, baseline / final | 715 / 715 |
| Component field/property differences (including value, footprint, MPN and datasheet) | 0 |
| Net names or net membership differences | 0 |
| Symbol property values and assembly flags (including DNP / in BOM / on board) | 0 changes |
| CSV BOM | Byte-identical |
| ERC errors / unwaived warnings / exclusions reported | 0 / 0 / 0 |
| Reported symbol-wire, symbol-symbol and ground-wire collisions | 0 |
| Four-way junctions / unsplit four-way junctions | 11 / 0 |

BOM SHA-256, baseline and final:

`BBBE4E1CA284694CC197FE34E04DCF26810A3AE26501F4E10327091228C8162E`

The KiCad ERC report was produced with `--severity-all --format json`; project policy was kept unchanged. Four check categories were previously ignored and remain ignored: `single_global_label`, `four_way_junction`, `simulation_model_issue`, `footprint_filter`. Four-way junction geometry was checked independently using segment endpoints; all eleven are split. `audit_schematic` ran on the seven electrical sheets. The three documentation/navigation sheets have no circuit symbols or wires to check.

Independent local same-name label stubs replace selected long wires where needed to separate functional groups (power OR_5V, MCU debug/USB, clock-control routing). No net or sheet-pin names were changed; the exported component and net membership comparisons confirm equivalence. The final live files were also byte-compared with the verified staged files. Protected PCB, human schematic, project and library files were SHA-256 checked before and after the installation.

## Document verification

All ten pages were exported and rasterized with PyMuPDF, compared visually to relevant Amulet reference pages, and reviewed at enlarged crops for the architecture diagrams, MCU, power, GNSS, clock and BNC circuits. Placement and annotation revisions were iterated before promotion. The ten live PDF page rasters were pixel-identical to the reviewed staged PDF; the cover and project architecture pages contain four and fourteen link annotations, respectively. Drawing conventions are informed by Amulet pages 3, 5, 8, 14 and 18, without recreating that project's graphic identity or circuit designs.

Technical annotations were derived from the existing drawings, `docs/internal/DrifTicks-design-checkpoint.md`, `hardware/review/REV100_VERIFICATION.md`, and project datasheets/manuals (including LAN8742A, DAC60501, CDCE913, MAX-M10M-20B). The start-up lanes show dependencies rather than scope captures. Clock and antenna-state entries describe the intended configuration; the output-load numbers are ideal DC estimates for two parallel 82-ohm paths at 3.3 V, not guarantees of loaded output swing or driver performance. Verify hardware behavior, firmware configuration, timing, antenna supervision and signal integrity during prototype testing.

No new board render or connector photograph is shown: a verified final mechanical assembly was not available. Some pre-existing nonconnecting wire crossings and native circuit lettering were retained where rerouting would add complexity. This review establishes drawing and netlist equivalence, not electrical or mechanical qualification of the hardware.
