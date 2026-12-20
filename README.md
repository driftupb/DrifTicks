# DrifTicks

GNSS-disciplined laboratory timebase and acquisition timing generator developed at DRIFT.

*All the ticks, none of the drift.*

## Motivation

DrifTicks is intended to synchronize multiple data acquisition nodes and laboratory instruments to a common timebase. The initial application is vibration testing, where a signal generator drives a shaker through a power amplifier while several acquisition nodes record the sensor responses.

The acquisition nodes should sample at the same known instant and associate their samples with absolute Unix time. Network-based clock synchronization could satisfy the timestamp requirement, but distributing a common hardware sampling clock avoids relying on independent clocks and software scheduling to determine the sampling instant.

The timing board is designed as a standalone instrument so that it can also be used as a 10 MHz frequency reference for other laboratory setups.

## Design goals

- Absolute sample timestamps referenced to Unix time, with an accuracy target of 100 µs.
- Simultaneous sampling across acquisition nodes, with a provisional relative timing skew target of 10 ns over cable lengths of up to approximately 2 m.
- A GNSS-disciplined 10 MHz reference output for laboratory instruments.
- A phase-coherent, configurable sampling clock, initially operating at 100 kHz.
- A regenerated 1 PPS output and a hardware trigger for starting synchronized experiments at a known time.
- Distribution of absolute time and synchronization status alongside the timing signals.
- Continuous clock generation during temporary GNSS loss, with holdover status and timing uncertainty reported to the acquisition system.
- Low cost, compact hardware and output drivers suitable for cable distribution.

## Operating principle

A microcontroller disciplines a voltage-controlled, temperature-compensated crystal oscillator (VCTCXO) through a DAC. A digital phase-locked loop compares the locally generated 1 PPS signal with the GNSS reference and adjusts the oscillator frequency to reduce the phase error.

The 10 MHz reference, sampling clock and local 1 PPS are derived from the same oscillator. Their phase relationship is established during acquisition of lock and maintained by continuous clock division, without resetting the dividers at every GNSS pulse.

The sampling clock is distributed directly to the acquisition nodes in a star topology. The absolute time associated with a PPS edge is sent separately over a data interface, allowing sample timestamps to be reconstructed from their indices without relying on packet arrival times.

## Project scope and status

DrifTicks covers the master timing source and clock distribution. The acquisition nodes, analog front ends and measurement software are separate projects.

The board is currently at the design stage. Absolute timestamp accuracy, output skew, jitter and holdover performance remain to be verified on hardware. The timestamp accuracy target applies while timing is valid; holdover limits and the conditions for declaring time invalid will be established during testing.
