# DrifTicks

GNSS-disciplined laboratory timebase and acquisition timing generator developed at DRIFT.

*All the ticks, none of the drift.*

## Motivation

DrifTicks is intended to synchronize multiple data acquisition nodes and laboratory instruments to a common timebase. While our original application is acquisition timing for a vibration sensing setup (usually at 10 kS/s), we're designing it with other projects and laboratory setups in mind, without making it an expensive piece of equipment.

In our use case, the various ADCs and acquisition nodes need to sample at the same known instant and associate their samples with an absolute Unix time.

Something as simple as NTP could have worked for the network-connected nodes, but things would have become a bit murkier for the others. We'd also still have to make sure that the nodes actually take their samples at the same time, rather than just agree on what time it is.

This led to the decision to build a common hardware sampling clock and a single source of truth for the timestamps.

DrifTicks is designed as a standalone instrument so that it can also be used as a 10 MHz frequency reference for other laboratory setups. Alongside the 10 MHz output, the plan is to have buffered 1 PPS and configurable-frequency outputs, as well as a dedicated trigger channel for starting or stopping acquisitions.

## Operating principle

A VCXO (voltage-controlled crystal oscillator) is a crystal oscillator whose frequency can be adjusted slightly through a control voltage. In our case, we're working with a nominal frequency of 10 MHz and a tuning range on the order of a kilohertz.

If we provide this voltage with a DAC (digital-to-analog converter), we can use a microcontroller to adjust the frequency of the resulting clock while it's running. This lets us build a feedback loop around another reference signal, in our case the pulse-per-second (PPS) output of a GNSS module.

The idea is to generate our own PPS from the local oscillator and compare it with the PPS from the GNSS module. If our PPS is gradually arriving earlier, the local clock is running too fast; if it's gradually arriving later, it's running too slowly. By measuring the error with the microcontroller's hardware timers and adjusting the DAC, we can steer the oscillator towards both the correct frequency and the desired phase.

This is effectively a digital phase-locked loop. We let the local clock run continuously and make small frequency corrections rather than resetting it on every GNSS pulse. That way, short-term variations in the incoming PPS don't immediately translate into jumps in the sampling clock.

The nice part is that we only need one adjustable oscillator. We can take the 10 MHz reference directly from the VCXO and derive the sampling clock and our local PPS from the same timebase. Counting every 100th cycle gives us 100 kHz, every 1,000th gives us 10 kHz, and every 10,000,000th gives us our local PPS.

We'll also use a clock synthesizer to generate the reference clocks needed by the microcontroller and Ethernet interface. We can either count the raw oscillator edges using external timer inputs or use the synthesized 100 MHz timer clock, which has an integer frequency relationship with the oscillator. The latter gives us finer counter resolution and avoids synchronizing the raw 10 MHz input into the timer clock domain. We're leaving provisions to try both on the same board. In either case, we'll start the dividers in hardware and measure the actual phase relationship at the outputs.

As for absolute time, a PPS tells us when a second begins, but it doesn't tell us *which* second it is. The GNSS module provides that information separately. By associating a Unix timestamp with a known PPS edge and sharing it over Ethernet, we can reconstruct the timestamps of subsequent samples from their indices in the sampling clock, regardless of when the time message actually arrives.

If we temporarily lose GNSS reception, the local oscillator can carry on running with its last frequency correction. This is called holdover. How long we can trust the timestamps in this state depends on how much the oscillator drifts, particularly with temperature. Since we're using a VCXO without temperature compensation for now, this is something we'll need to measure.

## Design goals

- Know when a sample was taken to within 0.1 ms (100 µs) of absolute Unix time while timing is valid.
- Sample simultaneously at multiple nodes over cables up to approximately 2 m, with a provisional relative skew target of 10 ns.
- Provide a GNSS-disciplined 10 MHz instrument reference, a configurable sampling clock (initially targeting 100 kHz), a regenerated 1 PPS and a hardware trigger output.
- Distribute the timing signals through buffered coaxial outputs and communicate absolute time and synchronization status over Ethernet.
- Keep the clock running through temporary loss of GNSS reception and report when its time can no longer be trusted within the specified uncertainty.
- Keep the board compact and the cost below €50.

## Current status

Hardware design is at **REV 16.0** (`hardware/DriftTicks-REV1/`), built around an **STM32H725ZET6** (LQFP144), u-blox MAX-M10M-20B GNSS receiver, Renesas 10 MHz VCXO + TI DAC60501, TI CDCE913 clock synthesizer, Microchip LAN8742A Ethernet PHY, TCAN1472 CAN-FD transceiver, USB-C + STDC14 debug, and four buffered 50 Ω BNC outputs. The project has a complete 10-sheet hierarchical KiCad schematic and a routed 100 × 100 mm 4-layer PCB awaiting final hardware sign-off.

Firmware bring-up (beyond the initial CubeMX `.ioc` scaffold) and mechanical enclosure design are intentionally deferred until hardware sign-off. The acquisition hardware itself is a separate project; timing accuracy, output skew, jitter, and holdover performance will be characterized on the assembled prototype.

See the [REV 16.0 migration audit](hardware/review/REV160_H725_MIGRATION.md) for current MCU, power-tree, and BOM details, and the historical [design checkpoint](docs/internal/DrifTicks-design-checkpoint.md) for the original architecture rationale and component trade-offs.
