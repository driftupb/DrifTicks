> **Historical Checkpoint (21 December 2026):** This document captures the initial DrifTicks architecture study and component trade-offs prior to schematic entry.
> MCU selection (`STM32H725ZET6`), power tree, BOM, and PCB layout have since been superseded by REV 16.0.
> For the current hardware baseline, see [`hardware/review/REV160_H725_MIGRATION.md`](../../hardware/review/REV160_H725_MIGRATION.md).

# DrifTicks — design checkpoint

21 December 2026

*All the ticks, none of the drift.*

We started out looking for a cheap GNSS-disciplined 10 MHz reference and ended up working out most of the timing architecture for DrifTicks. This is a checkpoint before we start drawing the schematic, so we have somewhere to return to when we need to remember why we picked a particular part or ruled another one out.

We've settled on five main components, including the DAC. The first board will have provisions to compare two timer clocking modes and to characterize the oscillator control circuit. Clock distribution, output drivers, Ethernet PHY, power tree and final pin allocation are still to be worked out. The [README](../../README.md) is the shorter introduction to what we're trying to build.

## 1. What we're trying to build

DrifTicks started with a timing problem in our lab at DRIFT. We needed a way to make several acquisition nodes sample at the same known instant, and we wanted to know what that instant was in absolute Unix time.

Our original setup is for vibration sensing (usually at 10 kS/s). An SRS DS345 signal generator drives a DynElec shaker through a TIRA BAA 120 power amplifier. The DAQ nodes we're planning to build will use MCP33131D ADCs with THS4551 analog front ends. We're keeping the timing board separate from the DAQ hardware so we can reuse it elsewhere.

What we'd like to end up with:

- Sample simultaneously at multiple nodes, with the sampling instant known relative to absolute Unix time to within 0.1 ms (100 µs) while timing is valid.
- Distribute a common, configurable hardware sampling clock over cables up to approximately 2 m, initially targeting 100 kHz. We're aiming for 10 ns of relative sampling skew as a stretch target.
- Provide a GNSS-disciplined 10 MHz reference that can also drive the DS345 external timebase input.
- Generate a local 1 PPS and support a hardware trigger for starting or stopping experiments.
- Transmit absolute time, the identity of the corresponding hardware timing edge, and timing validity over Ethernet.
- Keep generating clocks during temporary GNSS loss, and report when absolute timing is no longer within the specified uncertainty.
- Keep the timing board compact, with a target cost below €50. Use SMD components and fit as many suitable right-angle BNC outputs as we can along an approximately 100 mm board edge, subject to connector spacing and the driver circuit.

There are really two different timing problems here. We want to know when a sample was taken to within 100 µs relative to UTC/Unix time, and we want the ADCs to take their samples as close to one another as possible. If the master clock is a little early, all the nodes can still sample together; they just won't be doing it at quite the time we think they are. Conversely, a good absolute timestamp doesn't necessarily mean all the ADCs sampled at the same instant.

We could probably have used NTP-style clock synchronization over Ethernet and let the nodes time their own samples with hardware timers. That might have met the original timestamp requirement, but we'd still be dealing with independent sampling clocks, especially on nodes which aren't on the network. By distributing the clock instead, we get a common, observable sampling edge and, while we're at it, a 10 MHz laboratory reference we can use for other experiments.

## 2. What the board looks like so far

```text
 GNSS antenna
      │
 u-blox MAX-M10M-20B
      ├── GNSS 1 PPS ─────► STM32 hardware input capture
      └── UART time/status ► STM32 epoch and validity

                   ┌──────────────────────────────────────────┐
                   │ STM32C593RET6                            │
                   │ PPS capture / PI control / Ethernet MAC │
                   └───┬──────────────────────────────────────┘
                       │ DAC code
                       ▼
                DAC60501M + passive RC filter
                       │ Vc
                       ▼
              Renesas XLH53V010.000000I
                    10 MHz VCXO
                       │
              On-board clock distribution (TBD)
                       │
                       ├──► Reference driver ──► 10 MHz BNC
                       │
                       ├──► STM32 timer A (optional ETR link)
                       │       └──► Configurable divider
                       │              └──► Output drivers ──► Sampling BNCs
                       │
                       ├──► STM32 timer B (optional ETR link)
                       │       └──► Local PPS divider
                       │              ├──► STM32 phase comparison / PI
                       │              └──► Output driver ──► 1 PPS BNC
                       │
                       └──► 3.3 V → 1.8 V translator ──► CDCE913
                                  Y1: 25 MHz ──► STM32 HSE → PSI → 100 MHz timer clock
                                  Y2: 50 MHz ──► STM32 RMII_REF_CLK
                                  Y3: 50 MHz ──► Ethernet PHY REF_CLK

 STM32 I2C ──┬──► DAC60501M (3.3 V bus)
             └──► 3.3 V ↔ 1.8 V I2C translator ──► CDCE913 configuration
 STM32 RMII ◄──► Ethernet PHY ◄──► Ethernet (Unix time, status)
 STM32 hardware compare ──► Output driver ──► Trigger BNC
```

The GNSS module gives us the long-term time reference, and the VCXO gives us a clock that runs continuously at nominally 10 MHz. We can count its edges directly with the STM32's external-clock timers, or count the synthesized 100 MHz timer clock derived from the same oscillator. A review of the design made the second option worth trying: an ETR input is synchronized to the internal timer clock anyway. We'll route the raw clock to both ETR inputs through optional links, but start by testing the internal-clock mode as well. The 10 MHz reference output always comes directly from the VCXO through its own buffer.

### Timing chain

```text
                       10 MHz VCXO
                            │
                   On-board clock fanout
                            │
          ┌─────────────────┼──────────────────────┐
          │                 │                      │
     Output buffer      Optional ETR links      1.8 V CLKIN buffer
          │                 │                      │
    10 MHz BNC             │                  CDCE913 PLL
                            │                  100 MHz VCO
                            │                      │
                            │               ┌──────┴──────┐
                            │              ÷4             ÷2
                            │              25 MHz         50 MHz
                            │                  │          RMII MAC/PHY
                            │             HSE → PSI ×4
                            │                  │
                            │              100 MHz timer clock
                            │                  │
                            └──────┬───────────┘
                          Select counter clock
                     10 MHz ETR or 100 MHz internal
                                   │
                     ┌─────────────┴─────────────┐
                     │                           │
                 Sampling divider              PPS divider
                ÷100 / ÷1,000 ETR           ÷10,000,000 ETR
                ÷1,000 / ÷10,000 int.        ÷100,000,000 int.
                     │                           │
                 Sampling BNCs               Local PPS BNC
                                                 │
                                       Hardware phase comparison
                                 GNSS PPS ─────► │
                                                 ▼
                                           STM32 PI loop
                                                 │
                                       DAC60501M + passive RC
                                                 │ Vc
                                                 └────► 10 MHz VCXO
```

The division ratios differ between the two modes, but both use a single master oscillator. The internal timer path depends on the PSI tracking the reference without cycle slips; the raw ETR path depends on reliable synchronization and counting of the incoming edges. Neither path bypasses the timer kernel clock for generating GPIO edges. We'll compare phase, jitter and startup repeatability rather than assume that either is better at the connectors.

## 3. How we ended up with this architecture

### Dedicated DPLL or a loop of our own?

The first idea was to find a GNSS module and a dedicated DPLL that could lock a MHz-range oscillator to a 1 Hz input. As it turned out, finding inexpensive clock multipliers that accept MHz-range inputs was much easier than finding inexpensive DPLLs that accept PPS. The telecom-oriented timing ICs we looked at offered considerably more functionality than we needed and would have been hard to justify on a €50 board.

This is where the DIY GPSDO designs we looked at were useful. They tend to boil down to a hardware counter or phase detector, an adjustable oscillator and a fairly slow feedback loop. There's plenty to learn from their approach to frequency measurement, PI control, startup, filtering and holdover. We don't necessarily need to carry over the two-layer, through-hole implementation, though. Our requirements are more limited and we can make use of newer SMD parts.

So instead of finding a chip to do the entire job, we're using the STM32 to implement the DPLL. The timers measure phase and generate clock edges in hardware, firmware calculates the correction, and the DAC sets the voltage on the oscillator. We aren't going to be toggling a GPIO in an interrupt for every sample.

### Why not take 10 MHz directly from GNSS?

One rather tempting feature of the MAX-M10M-20B is that we can configure its timepulse output anywhere from 0.25 Hz to 10 MHz [1]. In principle, we could just take a 10 MHz clock straight out of the GNSS module and skip a good part of the circuit we've been discussing.

The reason we're keeping the oscillator is that we want a clock that behaves well between GNSS pulses and carries on running if we lose reception. A narrow-band feedback loop lets the VCXO deal with the short-term timing while GNSS corrects its long-term drift. Simply configuring a 10 MHz timepulse doesn't give us an instrument-grade short-term stability specification, a deterministic phase relationship across receiver states or a useful holdover guarantee. There's also just one TIMEPULSE pin on the MAX-M10M-20B, and we'd rather use it for the 1 PPS reference.

For our purposes, the GNSS PPS itself is a good starting point. The data sheet gives a timepulse accuracy of 30 ns RMS and 60 ns at the 99% level [1]. That's well below our 100 µs absolute-time requirement under valid reception conditions, although it isn't a hard worst-case bound.

### One oscillator or two?

At one point we considered putting two DAC-and-oscillator pairs on the board: one for 10 MHz and another for 100 kHz, with both loops locked to the same PPS. We'd have two tuning curves and two control loops to deal with, and we'd have to get both clocks into phase separately.

We can make this much simpler if we remember that the frequencies we want already divide into one another:

- 10 MHz = 100 × 100 kHz.
- 100 kHz = 100,000 × 1 Hz.

If both timers count the same clock derived from the VCXO, there's no independent oscillator drift between them. The original plan was to count the raw 10 MHz clock. With a 100 MHz synthesized timer clock the divisors are ten times larger. A 100 kHz sampling clock is a division by 100, a 10 kHz clock is a division by 1,000, and a 1 PPS is a division by 10,000,000. We can align the counters during acquisition and then let them run continuously. When the sampling divisor divides the number of counter ticks per second exactly, a sampling edge can coincide with every local PPS once we've established the phase relationship. Other integer divisors still give us a clock derived from the same timebase, but won't necessarily have an edge on every PPS. We also need to account for actual timer and output-driver delays. The separate 100 MHz kernel clock remains useful for finer phase measurements and, if needed, trigger scheduling.

## 4. Microcontroller and clock synthesis

### Choosing the MCU

| Option | Reason for considering it | Decision |
|---|---|---|
| STM32G431 | Good timers, input capture, hardware output compare, analog peripherals and a conventional clock tree. A reasonable choice for a standalone GPSDO. | Would have been a good fit without Ethernet. We'd need an external network controller, complicating hardware timestamping. |
| STM32H563 | Ethernet MAC, higher performance and a conventional programmable PLL. More freedom in clock synthesis. | Approximately four times the price of the C593RE when we checked. We'd be paying for performance we don't need. Still a fallback if we run into problems with the C5 clock tree. |
| STM32C593RE | Ethernet MAC with IEEE 1588 timestamping, hardware timers, Cortex-M33 with FPU, 512 KB flash and 256 KB RAM. Available in a 64-pin LQFP. | Our current pick, STM32C593RET6 [2][3]. |

For this board, we're much more interested in the timer peripherals than how quickly the CPU runs code. The C593 also has the Ethernet MAC and hardware timestamping we'll need if we decide to use PTP later on. That doesn't mean it has a complete Ethernet interface on its own: we still need the PHY, magnetics and software.

### The catch with the STM32C5

The C5 is a little different from the STM32s we were expecting to use. Instead of the usual freely configurable PLL, it has a programmable-speed internal oscillator (PSI), and we only get a particular set of supported reference frequencies. On the HSE side these are 8, 16, 24, 25, 32, 48 and 50 MHz [3][4]. A 10 MHz external clock is within the electrical frequency range of HSE, but that doesn't make it a valid PSI reference for the clock we want.

This is why the 100 MHz PSI setting is particularly convenient. With a 25 or 50 MHz reference, its nominal frequency is exactly 100 MHz, whereas the higher PSI settings have different nominal frequencies with those references than with an 8 MHz-family reference. We don't need any more CPU speed, and 100 MHz is useful for synchronizing the external timer inputs and measuring phase with a nominal 10 ns counter resolution.

Could we just feed the 10 MHz oscillator into an external timer input? Yes. That was our first plan for the sampling clock and local PPS, and we're retaining it as a hardware option. In external clock mode 2, the timer counter can count edges on its ETR input while still using a separate trigger for synchronization/start/reset [4]. The CDCE913 is still needed to get suitable HSE and RMII reference frequencies from the oscillator. It also lets us derive the timer kernel clocks from the same oscillator rather than an unrelated reference. The external counting path and the internal kernel clock are two different things: one sets which edges the counter counts, the other clocks the timer logic and input synchronization. At 100 MHz an ETR edge near the synchronizer's sampling boundary can be observed one kernel tick (10 ns) earlier or later as the relative phase changes. This is a reason to compare the internal clock mode, not a 10 ns error between copies of a common sampling output.

Another way around the HSE problem would have been to change the entire design to a 25 MHz controlled oscillator. We'd be able to feed HSE directly, derive the RMII clock by multiplication, and still generate 10 MHz by multiplying 25 MHz up to 100 MHz and dividing by 10. There's nothing about a 25 MHz reference that would prevent us from locking that 10 MHz signal to PPS. We'd just have a PLL or timer between the oscillator and the 10 MHz instrument output. Once we found an inexpensive 10 MHz VCXO, we preferred to keep that output direct.

### External PLL options

| Part | Relevant behavior | Decision |
|---|---|---|
| Renesas ICS552A-01 [5] | Multiplier with selectable ×5 and multiple buffered outputs. Can make 50 MHz from 10 MHz. | Its specified PLL input range starts at 10.0 MHz, so a VCXO tuned below nominal has no guaranteed input margin. The 3.3 V duty-cycle specification of 40–60% is wider than the intended STM32 HSE duty-cycle limit of 45–55%. |
| TI CDCS504-Q1 [6] | 3.3 V clock buffer with selectable ×1 or ×4 multiplication. A 10 MHz input can produce 40 MHz. | 40 MHz is not a supported PSI reference frequency, and the part does not directly generate the required 50 MHz RMII reference. |
| TI CDCE913 [7] | Programmable PLL, one input, three independently routed outputs, and a broad MHz-range input specification. | Our current pick: we can produce both frequencies from 10 MHz, with some input-frequency margin. |

For the CDCE913 we'd start with the following configuration:

| Parameter | Nominal setting |
|---|---:|
| Input | 10 MHz |
| PLL feedback ratio | N/M = 10/1 |
| PLL calculation fields | P = 1, Q = 20, R = 0 |
| VCO | 100 MHz |
| Pdiv1 and Y1 | ÷4 → 25 MHz, STM32 HSE |
| Pdiv2 and Y2 | ÷2 → 50 MHz, RMII reference |
| Y3 mux (M3) | Select Pdiv2 → second 50 MHz output |
| Spread-spectrum modulation | Disabled |

This puts us comfortably inside the CDCE913's 8–160 MHz external clock input range in PLL mode and its 80–230 MHz VCO range. There's a small detail worth keeping in mind for Y2 and Y3: both should come from the same divider. The data sheet specifies a maximum output skew of 60 ps at 50 MHz when the outputs are derived from the same divider and have equal loading [7]. We can't apply that number to the 25 MHz path, or to the delays through the STM32 and the rest of the board.

There is a slight annoyance with the supply voltages. The CDCE913 runs its core at 1.8 V and can run VDDOUT at 3.3 V, but CLKIN has a recommended input range of 0–1.9 V. We'll have to translate the oscillator's 3.3 V output to 1.8 V before feeding it into the chip. Even at 10 MHz we need to pay attention to edge rate, duty cycle and loading. The stated 45–55% output duty cycle applies to a particular VCO/divider condition, so we'll also want to verify it on the divided outputs we're actually using, against the STM32 and PHY requirements.

We'll use an ordinary unidirectional 3.3 V-tolerant clock buffer powered at 1.8 V for CLKIN (SN74LVC1G34 is a candidate). The I2C pins are different: the CDCE913 data sheet allows SDA/SCL up to 3.6 V [7]. Even so, we decided to include a bidirectional I2C level translator (PCA9306 or discrete MOSFETs are candidates) with separate 3.3 V and 1.8 V pull-ups. The review mentioned communication problems with 3.3 V pull-ups, but we haven't located the specific forum reports. The translator is a conservative design choice, not a claim that the data sheet forbids 3.3 V I2C. Optional bypass links must not connect competing pull-up rails or active drivers.

One thing this means for bring-up is that we can't rely on the CDCE913 already having the correct configuration when the STM32 starts. We can boot from HSI, set up the clock synthesizer over I2C, enable and verify HSE in external-clock bypass mode, then switch to PSI at 100 MHz. Alternatively, we could program the CDCE913's EEPROM during production. Doing that requires holding CLKIN low throughout the EEPROM write, so we'd need to provide a way to do that in circuit. In bypass mode, the active 25 MHz clock goes to OSC_IN and OSC_OUT stays unconnected [4].

The CDCE913 can actually act as a VCXO itself when used with a suitable crystal. That might be a way of getting the component count down in a later revision, but we'd have to choose and characterize a pullable resonator and we'd be taking our master reference through the synthesizer. That's a different approach from the one we've settled on here.

## 5. Finding an oscillator

We initially wanted a 10 MHz VCTCXO with a CMOS-level output, which sounds fairly straightforward until we start looking at the parts that are actually in stock and at their prices. There were occasions where we found something that looked right on the distributor's site, only to find that it didn't have a control input or that the version we wanted wasn't available at 10 MHz. It's worth being clear about the different types of oscillator we were looking for:

| Oscillator type | Use in DrifTicks | Tradeoff |
|---|---|---|
| Passive quartz crystal (such as an STM32 HSE crystal) | Requires an external oscillator amplifier and load network. Voltage-controlled pulling would require a separately designed oscillator. | Cheap, but more analog design and characterization. Not the current solution. |
| Fixed XO | Local free-running clock or a reference for a separate phase-adjustable synthesizer. | Cannot be disciplined directly by the proposed DAC loop. |
| TCXO | Better free-running temperature stability. | Does not necessarily have any voltage-control input. |
| VCXO | Direct voltage control of frequency with an adjustable pull range. | Temperature variation and aging must be corrected by the loop; holdover is weaker when the temperature changes. Chosen. |
| VCTCXO | Combines voltage control with temperature compensation. | Better starting point for holdover and reduced temperature-related correction; affordable stocked 10 MHz CMOS parts were hard to find. Not selected for this checkpoint. |
| OCXO | Oven reduces resonator temperature variation and can improve holdover and short-term stability, depending on the part. | Cost, power and warm-up are unattractive for the first compact board. |
| MEMS VCXO / DCXO | Can replace an adjustable quartz oscillator; digital control can eliminate the external DAC. | Viable fallback, but it changes the tuning interface if digital. Compare actual tuning, jitter, close-in phase noise and stock rather than assuming MEMS is inherently better or worse. |

### Some of the parts we came across

- Fox FT2MH [8]: small CMOS TCXO covering 9.6–60 MHz. Its pin 1 is an inhibit/enable input, not a continuous frequency-control input. The term continuous voltage in the data sheet refers to the supply-voltage option. It is not a VCTCXO.
- Abracon ASEM [9]: compact programmable MEMS XO with CMOS output. Factory-programmable frequency is not the same as a live frequency-control input. This device does not provide the tuning interface needed for the loop.
- SiTime SiT3807 and SiT3907 [10][11]: analog-controlled MEMS oscillator and digitally controlled MEMS oscillator, respectively. The SiT3907 can steer the frequency over a one-wire tri-level interface without an external DAC; its specified tuning resolution depends on pull range. The analog VCXO option preserves the architecture. Both remain alternatives if availability or measured behavior of the quartz part is unsuitable.
- SiTime SiT3521 was also considered, but its differential output is not the simple single-ended CMOS interface sought for this design.

We were initially filtering for LVCMOS outputs, but the distributor's distinction between CMOS, HCMOS and LVCMOS isn't enough to tell us whether a part will work. We need to look at the supply voltage, VOH/VOL against the receiver's VIH/VIL, the allowed input swing, output load, edge rate and duty cycle. We could also use a clipped-sine or differential output with a suitable receiver or squaring stage, although there's not much reason to take on that extra circuitry if a single-ended CMOS part is available.

### The part we settled on: Renesas XLH53V010.000000I

Eventually we found the Renesas XLH53V010.000000I at Mouser for roughly €2. It's a 10 MHz, 3.3 V, single-ended quartz-based PLL VCXO in a 5.0 × 3.2 mm SMD package [12][13], which gets us much closer to what we originally wanted.

There is an interesting difference between this part and the little two-pad crystals we're used to putting across an STM32's HSE pins. The crystal itself is a passive resonator and needs an amplifier and a load network to oscillate. The Renesas part contains a quartz resonator and the active oscillator/synthesis circuitry; we just supply power and a control voltage, and get a clock out. Renesas doesn't tell us the internal tuning implementation or the frequency of the crystal itself.

| Parameter | Data sheet / design value |
|---|---|
| Frequency | 10 MHz nominal |
| Supply | 3.3 V ±5% |
| Output | LVCMOS (listed as HCMOS by Mouser) |
| Absolute pull range (APR) | ±50 ppm |
| Typical tuning gain | 85 ppm/V over 0.5 V to VDD |
| Nominal frequency gain at 10 MHz | 850 Hz/V |
| Tuning linearity | Better than ±10% |
| Temperature range | −40 to +85 °C |
| Output load | 15 pF |
| Duty cycle | 47–53% at 10 MHz |
| Rise/fall time | 3 ns maximum, specified load |
| Startup | 10 ms maximum |

The ±50 ppm APR (absolute pull range) figure tells us how much room we have to correct the frequency about nominal after accounting for the oscillator tolerances. It doesn't mean the oscillator runs to ±50 ppm accuracy without feedback, and it doesn't tell us how much it'll drift during holdover. We also don't have temperature compensation on this part.

We need to be a little careful with the phase-noise figures as well. The data sheet gives a typical integrated phase jitter of 750 fs for a 125 MHz, 3.3 V LVCMOS output, measured from 12 kHz to 20 MHz. We can't simply take that as a guaranteed jitter figure for our 10 MHz oscillator, nor as a bound on its close-in phase noise.

The external connections are fairly simple:

| Pin | Function |
|---|---|
| 1 | Vc, analog frequency control |
| 2 | Enable/disable, internally pulled high |
| 3 | GND |
| 4 | 10 MHz output |
| 5 | NC for this single-ended variant |
| 6 | VDD |

We'll need the recommended 10 nF bypass capacitor close to pins 6 and 3, along with whatever additional supply filtering and decoupling we decide on. There are no external load capacitors like the ones on a passive HSE crystal. The specified 15 pF output load is a logic-load condition, though, not an invitation to drive a 50 Ω coax directly.

### Do we need temperature compensation?

Do we really need the TC part of VCTCXO if we're already adjusting the frequency while the board is running? For slow temperature changes and aging, the feedback loop should do the correction as long as GNSS is valid and we're within the pull range. Where it won't help us as much is with faster changes in frequency and the periods when we don't have GNSS. Temperature compensation would do some of this work before the loop had to intervene.

Since this is going to spend most of its time in the lab rather than on one of our vehicles, it seems reasonable to start with a cheap VCXO and try to give it a reasonably stable thermal environment. We even discussed thermally coupling the board to a chunk of aluminum. That could slow down temperature changes, though it isn't quite the same as a temperature-compensated oscillator. We also don't want the oscillator riding the temperature changes of the MCU or a regulator. For now we would rather place the VCXO away from the MCU, regulators and PHY and shield it from drafts than couple the entire board to an aluminum block. A nearby temperature sensor and an oscillator-local thermal shield are worth considering. We can compare thermal arrangements once we have measured temperature sensitivity.

If we find that short-term stability or holdover is actually a problem for our application, we can come back to the VCTCXO or OCXO options.

## 6. How we'll measure and control the clock

The control loop needs a way of finding out how far apart the GNSS PPS and our locally generated PPS are. In external-clock mode we can start by capturing the GNSS PPS on another channel of that same externally clocked timer and comparing the capture value with the count at which we generate the local rising edge. This gives us a nominal resolution of 100 ns per count. We'd interpret the difference modulo 10,000,000 counts and handle the wrap around the local PPS boundary. If we want finer measurements, we can capture both PPS edges using a separate internally clocked timer at nominally 100 MHz (10 ns per count), with the corresponding local PPS routed to its capture input. In either case we'd use hardware timestamps rather than rely on when interrupts get serviced. The precise capture routing and timer allocation still need to be verified.

If our oscillator is 1 ppm off at 10 MHz, that's a frequency difference of 10 Hz, or about 1 µs of time error accumulating every second. We can observe this in the change in phase error from one PPS to the next. A proportional-integral (PI) controller can use that error to decide how much to change the DAC code. The loop should be slow enough that we're not constantly steering the oscillator in response to noise on the GNSS pulses. We still need to work out the gains, the filtering and the acquisition-of-lock strategy using the actual oscillator response and capture measurements.

We'll have to do some initial alignment of the local PPS and the sampling clock to get their edges where we want them. Once we're locked, however, there's no reason to reset our dividers every time another GNSS pulse comes in. We'd be putting the incoming PPS noise straight onto our sampling clock, and could even end up with a missing or extra sampling edge. Instead, we can let the clocks run and correct the frequency gradually. Hardware output compare/PWM, synchronized timers and hardware triggering will take care of the output edges.

We can use two STM32 timers, with counter prescalers of zero, in either external-clock mode (10 MHz VCXO input) or internal-clock mode (nominal 100 MHz timer kernel clock). With rising-edge counting and an unprescaled ETR path, the output period is (ARR + 1) VCXO cycles. TIM2 and TIM5 are candidate 32-bit timers [3][4]; we'll need to confirm which pins and synchronization connections are available alongside RMII before assigning them.

| Function | Example timer | Counter clock | ARR | CCR (illustrative) |
|---|---|---|---:|---|
| Regenerated 1 PPS | TIM2, 32-bit | External 10 MHz VCXO | 9,999,999 | 100,000 (10 ms high) |
| Configurable CNVST, 100 kHz example | TIM5, 32-bit | External 10 MHz VCXO | 99 | 50 (50% duty) |
| Configurable CNVST, 10 kHz example | Same sampling timer | External 10 MHz VCXO | 999 | 500 (50% duty) |
| GNSS PPS phase capture | Additional channel on PPS timer | External 10 MHz VCXO | PPS timer period | Input capture |
| Finer phase capture (optional) | Separate capture timer | Internal 100 MHz | Free-running | Capture GNSS and local PPS |
| Scheduled experiment trigger | Suitable synchronized compare channel | TBD (10 MHz or 100 MHz) | — | Application dependent |

We can configure the sampling frequency by changing the divisor, rather than changing the VCXO or synthesizer configuration. A few useful options:

| Nominal frequency | VCXO division ratio | ARR |
|---|---:|---:|
| 1 kHz | 10,000 | 9,999 |
| 10 kHz | 1,000 | 999 |
| 50 kHz | 200 | 199 |
| 100 kHz | 100 | 99 |
| 1 MHz | 10 | 9 |

For internal clocking, multiply each division ratio by ten and set ARR to that ratio minus one: 99,999,999 for PPS, 999 for 100 kHz and 9,999 for 10 kHz. A capture channel on the 100 MHz PPS timer then gives nominal 10 ns resolution without a separate timer.

The table shows integer division, not a promise that every rate is supported by the completed output-driver and ADC interface. For a requested frequency that isn't an exact integer divisor of the selected counter clock, we'd have to choose a nearby achievable frequency or implement a different division scheme. Frequency changes should take effect at a defined boundary without a malformed pulse; if we want each sampling edge to have a known relation to PPS after reconfiguration, we'll need to establish that phase again.

These values are just a starting point; we've checked candidate alternate functions in the data sheet, but haven't validated the configuration in CubeMX2. We'll need to verify the external input frequency limits, timer interconnections, APB/kernel clock ratios, capture synchronizer latency, external clock polarity/filter/prescaler settings and alternate-function pins. In particular, the timer logic still synchronizes external input edges with its internal clock, so the kernel clock rate and input synchronization matter even when the counter is clocked externally. We also need to handle counter rollover: a free-running 32-bit counter clocked at 10 MHz rolls over in about 429.50 s; at 100 MHz it rolls over in about 42.95 s. If we use a 16-bit timer at 100 MHz for finer phase capture, it rolls over every 655.36 µs, so we need to account for that and handle large offsets during acquisition. We've put down a 50% duty cycle for CNVST as an example, but the pulse that arrives at the ADC will need to meet its actual CNVST timing limits.

Because both output dividers derive their clock from the VCXO, locking the local PPS steers the oscillator. The 10 MHz reference and sampling signal share the timebase, although the internal timer mode also relies on the synthesized clocks tracking it. We still need to synchronize the two timers at initialization, confirm no edges are missed or double-counted, and characterize the delay between the raw VCXO edge, the counter-generated outputs and the connectors. A 100 ns counter tick is not the same as a 100 ns relative skew between DAQ channels: those channels receive copies of the same sampling output. Their relative skew is determined by the fanout, cables and receivers.

### Pin allocation and timer synchronization

A first pass through the STM32C593 LQFP64 alternate-function table [3] suggests that RMII and both ETR paths can fit. This is a proposed allocation, not an exported CubeMX2 pinout.

| Function | Proposed pin(s) |
|---|---|
| RMII REF_CLK, MDIO, MDC | PA1, PA2, PC1 |
| RMII CRS_DV, RXD0, RXD1 | PA7, PC4, PC5 |
| RMII TX_EN, TXD0, TXD1 | PB13, PB12, PB15 |
| TIM2_ETR, TIM5_ETR | PA0, PA4 |
| GNSS PPS capture, TIM2_CH3 | PB10 |
| Local PPS, TIM2_CH1 | PA15 |
| Sampling clock, TIM5_CH4 | PA8 |
| Experiment trigger, TIM3_CH1 | PC6 |
| GNSS USART1 TX/RX | PA9, PA10 |
| I2C1 SCL/SDA | PB8, PB9 |
| HSE bypass | PH0 / OSC_IN |
| SWD and SWO | PA13, PA14, PB3 |

The C593 also has an internal 12-bit DAC on PA4, which conflicts with the proposed TIM5_ETR. We can provide mutually exclusive links from PA4 and the external DAC to Vc, with the raw 10 MHz ETR link unpopulated when PA4 is an analog output. Alternatively, TIM5_ETR can use PA9 if we remap USART1. We'll check this in CubeMX2 before committing to the layout.

We need to start the timers using a hardware master/slave trigger (ITR), rather than sequential software writes. Check which ITR mappings and trigger modes are available for TIM2, TIM5 and TIM3, and measure the relative startup phase. We'll need to verify both counter-clock modes, the actual APB/timer kernel clocks, PPS capture/output compare on the same timer, trigger scheduling, HSE/PSI configuration, RMII, PHY and GNSS reset GPIOs, debugging and remaining pins. We haven't run CubeMX2 or generated an .ioc file yet.

## 7. Getting absolute time to the nodes

As useful as a PPS is, it doesn't tell us which second has just begun. That's where the GNSS module's serial interface comes in. We need to choose the appropriate u-blox time messages and work out which pulse they refer to. The time at which a UART message arrives isn't itself the time of the PPS edge. UBX-TIM-TP is a candidate for associating the next pulse with its time and quantization error; verify the exact message semantics and validity flags against the M10 firmware protocol. Suppress unlocked timepulses or explicitly reject them in the loop. The MAX-M10M TIMEPULSE pin is connected internally to SAFEBOOT_N through 1 kΩ [1], so the MCU capture input must not pull the line low at power-up. Check power sequencing and use a high-impedance input with no pull-down.

Once we've associated a Unix second with one of our local PPS edges, we can send that association, an edge sequence/index and the timing validity over Ethernet. The DAQ nodes have the hardware PPS and sampling clock available to them, so they can either count the edges in hardware or start their counters at a scheduled event. That gives them enough information to associate their sample indices with the master epoch.

For instance, if we define the first 100 kHz sampling edge to coincide with the local PPS for Unix second T, the nominal timestamp of sample k is

```text
t[k] = T + k / 100,000 seconds
```

Of course, that depends on getting the edge association right, counting continuously and having a valid disciplined clock. For the actual sampling instant we also need to account for fixed channel delays and conversion aperture delay where necessary. We'll have to decide how to handle leap seconds and make our UTC-to-Unix convention explicit.

Another nice thing about the C593 is its IEEE 1588-capable MAC [3], which gives us the option to implement PTP if we need it in other projects. We don't need full PTP just to send the epoch and validity messages. And although the 50 MHz RMII reference comes from our master oscillator, that alone doesn't set the epoch or discipline the Ethernet timestamp counter. If we do implement PTP, we'll need to select its kernel clock and synchronize its time registers with the rest of the board.

We had the Microchip LAN8720A in mind as a possible PHY, as it supports an externally supplied 50 MHz RMII reference [14]. We haven't settled on it yet, nor have we worked out the straps, RMII timing, magnetics or connector. Hold its reset low until the 50 MHz reference is stable and check strap latching against the selected PHY data sheet. An RMII reference derived from the VCXO also inherits its frequency offset. The LAN8720A specifies ±50 ppm for the external reference [14]; a railed DAC or acquisition transient could exceed that, so we'll clamp the tuning range in firmware and consider a separately selectable 50 MHz source for both MAC and PHY if we need network access during a timing fault.

We'll also need a way to communicate how much we trust the clock. In firmware we should distinguish between startup/acquisition, locked operation, holdover and invalid absolute timing, keeping track of phase error, whether we've hit the end of the DAC's control range, GNSS time validity, how long it's been since the last valid PPS and a conservative time-uncertainty estimate.

During holdover we could simply keep the DAC at its last setting, but that doesn't stop the frequency from changing with temperature. As an example, even a residual error of 1 ppm is enough to accumulate 100 µs of time error in 100 s. That's just to give us a feel for the holdover budget, not a prediction of how the selected oscillator will perform.

## 8. Working out the DAC and control voltage

The initial candidate was TI's DAC80501, a 16-bit single-channel voltage-output DAC with an internal 2.5 V reference and SPI/I2C control [15]. At €9 it was rather expensive next to our €2 oscillator. We don't need a DAC that can produce an accurate absolute voltage; the feedback loop can correct static gain and offset errors. We need usable tuning range, monotonic small steps and a quiet control voltage.

With the oscillator's typical gain of 850 Hz/V and a 2.5 V DAC full-scale range, the ideal steps are:

| Resolution | Voltage step | Frequency step | Relative frequency step |
|---|---:|---:|---:|
| 12-bit | 610 µV | 0.519 Hz | 51.9 ppb |
| 14-bit | 153 µV | 0.130 Hz | 13.0 ppb |
| 16-bit | 38.1 µV | 0.0324 Hz | 3.24 ppb |

A 12-bit step corresponds to about 52 ns of accumulated time error per second if the oscillator is one step off frequency. This is small compared with the original 100 µs absolute-time requirement, but quantization can still affect the phase loop's limit cycle. A common sampling output's relative channel skew is a separate issue. The figures use typical oscillator gain and an ideal DAC; they aren't predictions of closed-loop accuracy.

### The parts we looked at

| DAC | Resolution | Reference | Interface | Typical code-change glitch | Decision |
|---|---:|---|---|---:|---|
| MCP4725 [18] | 12-bit | VDD | I2C | 45 nV·s | Cheap and has EEPROM for startup, but supply noise couples directly to its reference. |
| MCP4921 [19] | 12-bit | External | SPI | 45 nV·s | Buffered, selectable gain; needs a separate reference. |
| DAC60501 [20] | 12-bit | Internal 2.5 V or external | I2C/SPI | 4 nV·s | Selected at €3.50. |
| DAC70501 [20] | 14-bit | Same | I2C/SPI | 4 nV·s | €5.50; pin-compatible upgrade. |
| DAC8551 [21] | 16-bit | External | SPI | 0.1 nV·s | €6 before adding a reference; excellent glitch specification, but more circuitry. |
| DAC80501 [20] | 16-bit | Same as DAC60501 | I2C/SPI | 4 nV·s | €9; pin-compatible upgrade if required. |

The glitch figures are typical values under each manufacturer's test conditions, not directly measured comparisons. Using 850 Hz/V and treating the impulse area as a small control-voltage disturbance, 45 nV·s corresponds to about 3.8 ps of equivalent time displacement at 10 MHz. This is an idealized isolated-glitch estimate, not a phase-noise or jitter specification. A 100 µV voltage deviation corresponds to about 8.5 ppb at typical gain, so we are more interested in low-frequency noise and repeated control corrections than in the glitch number alone. The DACx0501 family specifies ±1 LSB INL and DNL under the stated test conditions. Its internal reference drift is at most 10 ppm/°C for the 12- and 14-bit versions and 5 ppm/°C for the 16-bit version [20]. The data sheet also gives typical output noise of 14 µV peak-to-peak over 0.1–10 Hz and 23 µV RMS over 100 kHz, with an external 2.5 V reference and 5.5 V supply. We still need to measure noise in our 3.3 V configuration.

We've settled on the DAC60501M. Use a VSSOP-10 footprint (verify the exact ordering suffix and availability), with I2C on the 3.3 V side of the CDCE913 bus translator. The DAC70501M and DAC80501M in the matching package have the same pinout. We can replace the part if we find that DAC resolution is limiting the GPSDO; the firmware code scaling and configuration need to match the fitted device. Check I2C addressing and the SPI2C pin strap.

### No op-amp for now

We originally worked through an offset/gain stage to map 0–2.5 V onto 0.5–3.3 V, using an OPA333 as a possible amplifier [16]. It would give Vc = 0.5 V + 1.12 × VDAC, but in practice a 3.3 V amplifier cannot be assumed to reach its positive rail under load. A chopper amplifier also introduces switching artifacts which can modulate the oscillator. The controller doesn't need its low DC offset.

The DAC already has a buffered voltage output, so we'll start with a passive RC filter and no op-amp.

```text
 External DAC ── optional link ──┐
                                 ├── series R ──┬── Vc / test point
 STM32 DAC ───── optional link ──┘              C
                                                │
                                               GND
```

Populate only one DAC link. Provide a way to disconnect the control voltage for external injection and characterize the RC filter; check VCXO control-input leakage and DAC capacitive-load stability before sizing R and C. The filter bandwidth and PI gains need to be chosen together.

At 3.3 V supply, configure the internal reference divider (REF-DIV = 1, divide by two) and buffer gain (BUFF-GAIN = 1, ×2) for 0–2.5 V full scale. At reset the default divider setting can cause REF-ALARM because the 2.5 V reference lacks headroom, forcing the output to zero. The M variant initializes the DAC code to midscale, but the control voltage is not guaranteed to start at midscale until the reference configuration is valid. Boot on HSI, configure the DAC, check the alarm, apply a characterized initial code and keep timing validity false until acquisition succeeds.

The oscillator specifies its tuning interval as 0.5 V to VDD [12]. Within the 0.5–2.5 V direct-drive interval, its typical gain suggests a span of 1,700 Hz (170 ppm). It doesn't guarantee that nominal 10 MHz is reachable across all tolerances and temperatures within the reduced voltage range. The full-range APR specification cannot simply be carried over. Sweep Vc in the specified interval, measure f(Vc) and temperature dependence, identify the nominal code and control margin, and limit the PI integrator and DAC code accordingly. Also check power sequencing so that Vc is not driven above the oscillator's supply.

We can try the STM32's internal 12-bit DAC as a no-extra-BOM baseline. Its nominal step with a 3.3 V reference is 806 µV (68.5 ppb at typical VCXO gain); its supply/reference noise and output range need to be measured. Keep the external DAC as the selected population because we can isolate its reference from the MCU's digital supply activity.

## 9. Getting the clocks onto cables

The oscillator and STM32 can both drive logic inputs on a PCB, but that isn't the same thing as driving a number of terminated coax cables. We'll need either a suitable fanout buffer or separate drivers, with a known termination scheme for each output.

The plan for now is to put right-angle BNCs in a row and distribute the sampling clock in a star, with similar cable lengths. Even though we're only talking about 100 kHz, it's the fast CNVST rising edge that matters to the ADC, so we still need to treat the cables as transmission lines. At a velocity factor of about 0.66, a metre of coax introduces roughly 5 ns of propagation delay. Two metres will therefore shift the edge by about 10 ns. We can deal with a fixed delay shared by all the channels; it's the differences in cable length, driver skew, receiver thresholds and ADC aperture that will affect how simultaneously the ADCs sample. Matching the cables is a good start, but on its own doesn't guarantee the 10 ns skew target.

With 50 Ω coax we could use a series termination at the source with a high-impedance receiver, or a 50 Ω termination at the far end. If we try to drive 3.3 V directly into 50 Ω, we're looking at 66 mA at the high level, so we need to pick the driver for the actual load and account for the heat it produces. This is one reason not to simply split a logic output between several terminated cables.

The DS345 is a slightly different case from the DAQ nodes. Its external timebase input is 1 kΩ and wants a signal above 1 V peak-to-peak, within ±2 ppm of 10 MHz (or a supported subharmonic) [17]. Its input shield is tied to earth ground. We need to be sure we're reading the specifications for the input here, not the separate 10 MHz output, which expects a 50 Ω load. A buffered square wave is the initial plan; if we want a sine output we can look at filtering it later. Before connecting the generator we'll check the levels, its ability to acquire the reference, the ground return and the waveform on the cable.

For the sampling outputs, a low-skew multi-output clock buffer (CDCLVC1106/1108 is a candidate) with independent source-series resistors and high-impedance DAQ receivers is worth trying. Choose the resistors to bring driver output impedance plus series resistance close to 50 Ω, rather than assuming a particular resistance before the driver and cable are chosen. The 10 MHz reference should have a driver that supports the intended load, including an optional 50 Ω instrument input if we choose to support it. An RF isolation transformer is worth investigating for the earth-referenced DS345; AC coupling alone does not isolate a coax shield. The actual drivers, ESD protection, number of connectors, output-enable scheme and matched-channel routing are still open.

## 10. Where we've got to

| Block | Current part / approach | Status |
|---|---|---|
| GNSS | u-blox MAX-M10M-20B | Selected provisionally |
| Microcontroller | STM32C593RET6 | Selected provisionally |
| Master oscillator | Renesas XLH53V010.000000I | Selected provisionally, approximately €2 at the price seen |
| Clock synthesis | TI CDCE913 | Selected provisionally |
| DAC and reference | TI DAC60501M, 12-bit, internal 2.5 V reference, VSSOP-10 | Selected, €3.50 |
| Vc conditioning | Direct DAC drive through passive RC; no op-amp | Selected approach; RC values open |
| Clock-level translation | 3.3 V to 1.8 V, unidirectional buffer | SN74LVC1G34 candidate |
| I2C translation | 3.3 V to 1.8 V, separate pull-ups | Adopted; PCA9306 candidate |
| Timer clocking | Internal 100 MHz and optional raw 10 MHz ETR links | Compare on the first board |
| Ethernet PHY | LAN8720A considered | Open |
| On-board clock fanout / BNC drivers | Raw 10 MHz to optional timer inputs, translator and reference driver; separate cable-output channels with defined termination | Open |
| Supplies | 3.3 V and 1.8 V required; additional analog rail possible | Open |
| GNSS antenna/RF circuit, temperature sensor, connectors, passives | To be selected | Open |

We haven't priced the whole BOM yet. The prices we found while looking at parts are indicative only, and we still don't know whether everything, including the PCB and assembly, will fit within €50.

Before we finish the schematic, we still need to:

1. Confirm DAC60501M package, I2C addressing, startup behavior, passive filter and usable control range.
2. Select the CDCE913 clock input translator and work out the unmultiplied 10 MHz distribution and fanout, oscillator load and supply decoupling.
3. Validate the candidate STM32 pinout in CubeMX2, including both timer-clock modes, internal DAC option, PPS capture, synchronized timer initialization, trigger routing and RMII/PTP clock configuration.
4. Select clock distribution drivers and termination based on the DAQ receiver and DS345 load cases.
5. Finalize the PHY, GNSS antenna circuit, supplies and thermal layout. Check cost and BNC count.

Once we have a board, we'll start by measuring how the VCXO frequency changes with control voltage and temperature, and how much pull range we actually have. We'll also check the synthesized 25 MHz and 50 MHz clocks, compare both raw-ETR and internal-clock modes, and look at the relation between the local PPS and sampling edges each time the clocks start or relock. We'll test changing the sampling divisor and confirm that no extra or shortened pulses are generated.

From there we can tune the DPLL and measure the GNSS-to-local PPS phase error, the stability of the 10 MHz reference, the skew at the actual ADC inputs and how quickly timing uncertainty grows when GNSS is lost. We'll also need to test that our Ethernet time messages still refer to the correct PPS after a restart, when packets are lost, and when GNSS reception goes away.

Until we've done those measurements, the 100 µs absolute timestamp requirement, 10 ns relative skew target and usable holdover duration are still things we need to verify, rather than results we can claim.

### Provisions for the first board

We'd rather keep a few extra resistor footprints than commit to every clocking and filtering assumption before we have hardware.

| Location | Provision |
|---|---|
| Raw 10 MHz to TIM2/TIM5 | Separate 0 Ω / DNP links, short branches; check oscillator fanout loading |
| Clock synthesizer outputs | Source-series resistor footprints |
| RMII 50 MHz | Optional alternative source, selected for both PHY and MAC; never connect two drivers |
| DAC and internal DAC to Vc | Mutually exclusive links, RC footprints, DAC and Vc test points, external injection |
| I2C translator | Optional mutually exclusive bypass, selectable pull-ups |
| GNSS PPS | Series resistor / isolation and accessible test point |
| VCXO supply | 0 Ω / ferrite footprint and local decoupling |
| BNC drivers | Individual termination resistors and connector-side measurements |

Keep probe pads and selectable routes short, especially at HSE and RMII. Don't populate bypasses across different supply domains without checking their electrical compatibility.

### Notes from the sanity checks

The Mitxela Precision Clock Mk IV was suggested as a documented example [22]. It's useful to read for timing firmware and PPS handling, but it doesn't establish the disciplined, phase-locked 10 MHz output we're designing here. Another reviewer asked whether correcting the oscillator once per second would add phase noise and suggested a PLL at 10 MHz instead. A 1 Hz update rate does not mean a 1 Hz loop bandwidth, nor does a frequency correction instantaneously reset the oscillator phase. The PI loop should be narrow-band and its response to periodic corrections needs to be measured. We don't have a separate GNSS 10 MHz output and PPS on the MAX-M10M, so a direct MHz-rate PLL would change the reference architecture.

The automated design review raised useful points about ETR synchronization, thermal layout, DAC headroom and noise, I2C levels, PHY reset and pin conflicts, GNSS startup and PPS validity, and coax termination. We've incorporated the applicable design changes above. Some observations (in particular the reported TI forum I2C failures and exact PSI-versus-ETR phase steps) still need independent verification or hardware testing. None of these reviews substitutes for a CubeMX2 configuration or measurements on the assembled board.

## References

These are the data sheets and product documents we referred to while working through the component choices. We've kept the document revisions and original attachment names so we can easily find the relevant information again.

1. u-blox, *MAX-M10M-20B data sheet*, UBXDOC-963802114-13063, R05, performance and pin definition (attached `MAX_M10M_20B_DataSheet_UBXDOC_963802114_13063.pdf`).
2. STMicroelectronics, [STM32C593RE product page](https://www.st.com/en/microcontrollers-microprocessors/stm32c593re.html).
3. STMicroelectronics, [STM32C59xxx data sheet](https://www.st.com/resource/en/datasheet/stm32c593re.pdf), DS15136 Rev 1, February 2026, clock characteristics, timers and Ethernet.
4. STMicroelectronics, [RM0522 — STM32C5 series reference manual](https://www.st.com/resource/en/reference_manual/rm0522-stm32c5-series-armbased-32bit-mcus-stmicroelectronics.pdf), RCC and PSI frequency settings, HSE and timer sections.
5. Renesas, *ICS552A-01 Oscillator, Multiplier, and Buffer with 8 Outputs*, 7 June 2024 (attached `REN_552A-01_DST_20240607.pdf`).
6. Texas Instruments, *CDCS504-Q1 Clock Buffer and Clock Multiplier*, SCAS951, April 2017 (attached `cdcs504-q1.pdf`).
7. Texas Instruments, *CDCE(L)913 Flexible Low Power LVCMOS Clock Generator*, SCAS849I, August 2024 revision, sections 5, 7 and 8 (attached `cdce913.pdf`).
8. Fox Electronics, *FT2MH Continuous Voltage SMD TCXO*, 20 November 2023 revision (attached `FT2MH.pdf`).
9. Abracon, *ASEM series Plastic SMD MEMS Clock Oscillator* (attached `ASEM.pdf`).
10. SiTime, [SiT3807 voltage-controlled MEMS oscillator](https://www.sitime.com/products/oscillators/specialty-oscillators/vcxo-and-dcxo/sit3807).
11. SiTime, [SiT3907 digitally controlled oscillator data sheet](https://www.sitime.com/support/resource-library/datasheets/sit3907-datasheet).
12. Renesas, *XL Family of Low Phase Noise Quartz-based PLL Oscillators*, 2 March 2022, VCXO ordering information and electrical characteristics (attached `REN_XL_Crystal_Oscillators_Datasheet_DST_20220302.pdf`).
13. Mouser Europe, [XLH53V010.000000I listing](https://eu.mouser.com/en/ProductDetail/Renesas-Electronics/XLH53V010.000000I?qs=itIaUkCn8qA8OBB22chmsQ%3D%3D).
14. Microchip, [LAN8720A/LAN8720Ai data sheet](https://ww1.microchip.com/downloads/en/devicedoc/00002165b.pdf), DS00002165B, RMII reference clock modes.
15. Texas Instruments, [DAC80501 product and data sheet](https://www.ti.com/product/DAC80501).
16. Texas Instruments, [OPA333 product and data sheet](https://www.ti.com/product/OPA333).
17. Stanford Research Systems, [DS345 operating manual](https://www.thinksrs.com/downloads/pdfs/manuals/DS345m.pdf), timebase input and auxiliary outputs.

18. Microchip, *MCP4725 12-Bit Digital-to-Analog Converter with EEPROM Memory*, DS20002039F, 2023 (attached `MCP4725_12_Bit_Digital_to_Analog_Converter_with_EEPROM_Memory_DS20002039.pdf`).
19. Microchip, *MCP4901/4911/4921 8/10/12-Bit Voltage Output Digital-to-Analog Converter with SPI Interface*, DS22248A, 2010 (attached `22248a.pdf`).
20. Texas Instruments, *DACx0501 16-Bit, 14-Bit, and 12-Bit, 1-LSB INL, Voltage-Output DACs With Precision Internal Reference*, SBAS794E, August 2023 revision (attached `dac60501.pdf` and `dac70501.pdf`), sections 5–8.
21. Texas Instruments, *DAC8551 16-Bit, Ultralow-Glitch, Voltage-Output Digital-to-Analog Converter*, SLAS429E, June 2017 revision (attached `dac8551.pdf`).
22. Mitxela, [Precision Clock Mk IV](https://mitxela.com/projects/precision_clock_mk_iv), project documentation.
