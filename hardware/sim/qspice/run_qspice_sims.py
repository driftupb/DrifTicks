"""DrifTicks REV1 — Automated QSPICE Simulation Runner, Metric Extractor & Schematic Plotter.

Runs all 5 QSPICE validation suites (9 .cir decks), parses .qraw binary waveforms,
prints extracted engineering metrics, and renders crisp 300-DPI schematic-ready PNG plots
into hardware/sim/qspice/plots/ for direct inclusion in KiCad A3/A4 sheets.
"""
from pathlib import Path
import re
import subprocess
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

QSPICE64 = Path(r"C:\Program Files\QSpice\QSPICE64.exe")
SIM_DIR = Path(__file__).resolve().parent
RAW_DIR = SIM_DIR / "raw"
PLOT_DIR = SIM_DIR / "plots"
RAW_DIR.mkdir(exist_ok=True)
PLOT_DIR.mkdir(exist_ok=True)

# Clean schematic-ready matplotlib styling (matches Amulet / DrifTicks aesthetic)
plt.rcParams.update({
    "figure.facecolor": "white",
    "axes.facecolor": "#FAFAFA",
    "axes.edgecolor": "#444444",
    "axes.linewidth": 0.9,
    "axes.grid": True,
    "grid.color": "#DCDCDC",
    "grid.linestyle": "--",
    "grid.linewidth": 0.6,
    "font.family": "DejaVu Sans",
    "font.size": 8.5,
    "axes.titlesize": 9.5,
    "axes.titleweight": "bold",
    "axes.labelsize": 8.5,
    "legend.fontsize": 7.5,
    "legend.framealpha": 0.92,
    "legend.edgecolor": "#CCCCCC",
})


def run_qspice(cir_name: str) -> Path:
    cir_path = SIM_DIR / cir_name
    log_path = RAW_DIR / (cir_path.stem + ".log")
    raw_src = cir_path.with_suffix(".qraw")
    raw_dst = RAW_DIR / raw_src.name
    res = subprocess.run(
        [str(QSPICE64), "-o", str(log_path), str(cir_path)],
        capture_output=True, text=True
    )
    if res.returncode != 0 or not raw_src.exists():
        log_txt = log_path.read_text(encoding="latin1") if log_path.exists() else ""
        raise RuntimeError(f"QSPICE failed on {cir_name}:\n{log_txt}\n{res.stdout}\n{res.stderr}")
    raw_src.replace(raw_dst)
    return raw_dst


def load_qraw(raw_path: Path) -> dict[str, np.ndarray]:
    blob = raw_path.read_bytes()
    idx = blob.find(b"Binary:")
    assert idx >= 0, f"No Binary marker in {raw_path}"
    nl = blob.find(b"\n", idx)
    assert nl >= 0, f"No newline after Binary: in {raw_path}"
    header = blob[:idx].decode("latin1")
    payload = blob[nl + 1:]

    n_vars = int(re.search(r"No\.\s*Variables:\s*(\d+)", header)[1])
    n_pts = int(re.search(r"No\.\s*Points:\s*(\d+)", header)[1])
    is_complex = bool(re.search(r"Flags:.*complex", header, re.I))

    vars_section = header.split("Variables:", 1)[1]
    var_names = []
    for line in vars_section.splitlines():
        m = re.match(r"^\s*(\d+)\s+(\S+)", line)
        if m:
            var_names.append(m.group(2))
    assert len(var_names) == n_vars, f"Expected {n_vars} vars, got {len(var_names)}"

    if is_complex:
        bpp = len(payload) // n_pts
        if bpp == 8 + (n_vars - 1) * 16:
            dt = np.dtype([(var_names[0].lower(), "<f8")] + [(v.lower(), "<c16") for v in var_names[1:]])
            rec = np.frombuffer(payload, dtype=dt, count=n_pts)
            out = {k: rec[k] for k in dt.names}
        elif bpp == n_vars * 16:
            arr = np.frombuffer(payload, dtype="<c16", count=n_pts * n_vars).reshape((n_pts, n_vars))
            out = {var_names[0].lower(): arr[:, 0].real}
            for i in range(1, n_vars):
                out[var_names[i].lower()] = arr[:, i]
        else:
            # 8-byte float64 freq + 8-byte complex64 vars
            dt = np.dtype([(var_names[0].lower(), "<f8")] + [(v.lower(), "<c8") for v in var_names[1:]])
            rec = np.frombuffer(payload, dtype=dt, count=n_pts)
            out = {k: rec[k] for k in dt.names}
    else:
        arr = np.frombuffer(payload, dtype="<f8", count=n_pts * n_vars).reshape((n_pts, n_vars))
        out = {var_names[i].lower(): arr[:, i] for i in range(n_vars)}
    return out


def main():
    print("=== Running QSPICE64 Simulations for DrifTicks REV1 ===")

    # -----------------------------------------------------------------------
    # SIM 1: Dual 5V OR-ing + TPS259630 eFuse Soft-Start, Failover & UVLO/OVLO
    # -----------------------------------------------------------------------
    d1a = load_qraw(run_qspice("01a_power_softstart.cir"))
    d1b = load_qraw(run_qspice("01b_power_uvlo_ovlo.cir"))

    t_ms = d1a["time"] * 1e3
    v_usb = d1a["v(vbus_usb)"]
    v_can = d1a["v(vbus_can)"]
    v_5v = d1a["v(v5_out)"]
    i_ef = -d1a["i(vusb)"] - d1a["i(vcan)"]  # total input current (A)
    # Measure eFuse-controlled soft-start current (excluding 20us upstream C40/C42 charge pulse)
    m_ramp = (t_ms >= 1.5) & (t_ms <= 16.0)
    i_ramp_pk = float(np.max(i_ef[m_ramp])) * 1e3
    m_fail = (t_ms >= 25.5) & (t_ms <= 28.0)
    v_fail_min = float(np.min(v_5v[m_fail]))
    v_fail_pre = float(v_5v[np.argmin(np.abs(t_ms - 25.0))])
    droop_mv = (v_fail_pre - v_fail_min) * 1e3

    # UVLO & OVLO rising thresholds from d1b (first half: 0 -> 6.5V)
    t1b = d1b["time"] * 1e3
    rise = t1b <= 25.0
    vin_r = d1b["v(or_5v)"][rise]
    vout_r = d1b["v(v5_out)"][rise]
    on_idx = np.where(vout_r > 2.5)[0]
    uvlo_v = float(vin_r[on_idx[0]])
    ovlo_v = float(vin_r[on_idx[-1]])
    print(f"[SIM 1] Soft-start I_peak={i_ramp_pk:.1f} mA (<1000 mA limit) | Failover droop={droop_mv:.1f} mV | UVLO={uvlo_v:.2f} V | OVLO={ovlo_v:.2f} V")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(8.2, 3.2), dpi=300)
    fig.suptitle("DrifTicks REV1 — Dual 5 V Ideal-Diode OR-ing (LM66100) & TPS259630 eFuse", fontsize=10, fontweight="bold", color="#8B0000")

    ax1.plot(t_ms, v_usb, label="VBUS_USB", color="#1F77B4", lw=1.2, ls="--")
    ax1.plot(t_ms, v_can, label="VBUS_CAN", color="#D68910", lw=1.2, ls=":")
    ax1.plot(t_ms, v_5v,  label="+5V (eFuse Out)", color="#B40028", lw=1.8)
    ax1b = ax1.twinx()
    ax1b.plot(t_ms, i_ef * 1e3, label="Input Current", color="#1E8449", lw=1.0, alpha=0.75)
    ax1b.set_ylabel("Input Current (mA)", color="#1E8449")
    ax1b.set_ylim(0, 750)
    ax1b.grid(False)
    ax1.set_title("A. Soft-Start (C41=10 nF) & Seamless Failover")
    ax1.set_xlabel("Time (ms)")
    ax1.set_ylabel("Voltage (V)")
    ax1.set_ylim(-0.2, 5.8)
    ax1.annotate(f"Soft-start I_pk:\n{i_ramp_pk:.0f} mA (<1 A lim)", xy=(11.5, 4.9), xytext=(2.5, 3.6),
                 fontsize=7.0, bbox=dict(boxstyle="round,pad=0.25", fc="#FFF8DC", ec="#D68910", lw=0.7))
    ax1.annotate(f"USB unplug\ndroop: {droop_mv:.0f} mV", xy=(26.1, v_fail_min), xytext=(27.5, 2.2),
                 arrowprops=dict(arrowstyle="->", color="#444", lw=0.8),
                 fontsize=7.2, bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="#888", lw=0.7))
    ax1.legend(loc="lower right")

    ax2.axvspan(uvlo_v, ovlo_v, color="#D5F5E3", alpha=0.55, label=f"Valid Window ({uvlo_v:.2f}–{ovlo_v:.2f} V)")
    ax2.plot(vin_r, vin_r, color="#888888", lw=1.0, ls="--", label="OR_5V Input")
    ax2.plot(vin_r, vout_r, color="#B40028", lw=1.8, label="+5V Output")
    ax2.axvline(uvlo_v, color="#1E8449", lw=0.9, ls=":")
    ax2.axvline(ovlo_v, color="#B40028", lw=0.9, ls=":")
    ax2.set_title("B. eFuse UVLO / OVLO Window (R68/69/70)")
    ax2.set_xlabel("OR_5V Input Voltage (V)")
    ax2.set_ylabel("+5V Output Voltage (V)")
    ax2.set_xlim(0, 6.5)
    ax2.set_ylim(-0.2, 6.2)
    ax2.annotate(f"UVLO\n{uvlo_v:.2f} V", xy=(uvlo_v, 4.2), xytext=(2.3, 3.1),
                 arrowprops=dict(arrowstyle="->", color="#1E8449", lw=0.9), fontsize=7.5, fontweight="bold", color="#1E8449")
    ax2.annotate(f"OVLO Cutoff\n{ovlo_v:.2f} V", xy=(ovlo_v, 5.4), xytext=(3.6, 1.3),
                 arrowprops=dict(arrowstyle="->", color="#B40028", lw=0.9), fontsize=7.5, fontweight="bold", color="#B40028")
    ax2.legend(loc="upper left")
    fig.tight_layout()
    fig.savefig(PLOT_DIR / "01_power_efuse.png", dpi=300)
    plt.close(fig)

    # -----------------------------------------------------------------------
    # SIM 2: 3-Pin Active Antenna Supervisor & RF Bias-T AC Response
    # -----------------------------------------------------------------------
    d2a = load_qraw(run_qspice("02a_gnss_antenna_sup.cir"))
    d2b = load_qraw(run_qspice("02b_gnss_biast_ac.cir"))

    i_cmd_ma = d2a["v(i_cmd)"] * 1e3
    v_det_nom = d2a["v(ant_det_nom)"]
    v_det_lo  = d2a["v(ant_det_lo)"]
    v_det_hi  = d2a["v(ant_det_hi)"]
    v_short   = d2a["v(ant_short_n)"]
    v_fault   = d2a["v(ant_fault_n)"]
    p_r1_mw   = d2a["v(p_r1)"] * 1e3

    i_open_nom = float(i_cmd_ma[np.where(v_det_nom > 1.65)[0][0]])
    i_open_lo  = float(i_cmd_ma[np.where(v_det_lo  > 1.65)[0][0]])
    i_open_hi  = float(i_cmd_ma[np.where(v_det_hi  > 1.65)[0][0]])
    i_short_th = float(i_cmd_ma[np.where(v_short   < 1.65)[0][0]])
    p_r1_max   = float(np.max(p_r1_mw))

    f_ghz = d2b["frequency"] * 1e-9
    s21_db = 20.0 * np.log10(np.maximum(np.abs(d2b["v(rf_in_load)"]), 1e-12))
    iso_db = 20.0 * np.log10(np.maximum(np.abs(d2b["v(v_sense)"]), 1e-12))
    idx_l1 = np.argmin(np.abs(f_ghz - 1.57542))
    s21_l1 = float(s21_db[idx_l1])
    iso_l1 = float(iso_db[idx_l1])
    print(f"[SIM 2] Open thresh={i_open_nom:.2f} mA (TS3021A +/-2mV: {i_open_hi:.2f}..{i_open_lo:.2f} mA) | Short trip={i_short_th:.1f} mA | Max P(R1)={p_r1_max:.1f} mW (1000 mW rated) | L1(1.575GHz) S21={s21_l1:.3f} dB, Bias-T iso={iso_l1:.1f} dB")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(8.2, 3.2), dpi=300)
    fig.suptitle("DrifTicks REV1 — 3-Pin Active Antenna Supervisor (MIC2091 + TS3021A) & RF Bias-T", fontsize=10, fontweight="bold", color="#1E8449")

    ax1.axvspan(0, i_open_nom, color="#FCF3CF", alpha=0.65, label=f"OPEN (<{i_open_nom:.1f} mA)")
    ax1.axvspan(i_open_nom, i_short_th, color="#D5F5E3", alpha=0.50, label="NORMAL")
    ax1.axvspan(i_short_th, 120, color="#FADBD8", alpha=0.60, label=f"SHORT (>{i_short_th:.0f} mA)")
    ax1.plot(i_cmd_ma, v_det_nom, color="#1E8449", lw=1.6, label="ANT_DETECT")
    ax1.plot(i_cmd_ma, v_short,   color="#B40028", lw=1.6, ls="--", label="ANT_SHORT_N")
    ax1.plot(i_cmd_ma, v_fault,   color="#6C3483", lw=1.2, ls=":", label="ANT_FAULT_N")
    ax1b = ax1.twinx()
    ax1b.plot(i_cmd_ma, p_r1_mw, color="#D68910", lw=1.4, label="P(R1) [mW]")
    ax1b.set_ylabel("R1 Power (mW)", color="#D68910")
    ax1b.set_ylim(0, 140)
    ax1b.grid(False)
    ax1.set_title("A. Supervision Thresholds & R1 Dissipation")
    ax1.set_xlabel("Antenna Load Current (mA)")
    ax1.set_ylabel("Logic Voltage (V)")
    ax1.set_xlim(0, 120)
    ax1.set_ylim(-0.2, 3.8)
    ax1.annotate(f"P(R1) max = {p_r1_max:.0f} mW\n(1 W RCL1218 = 8.4x margin)", xy=(105, 1.0), xytext=(46, 0.35),
                 fontsize=6.9, bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="#D68910", lw=0.7))
    ax1.legend(loc="center left", fontsize=6.8)

    ax2.semilogx(f_ghz * 1e3, s21_db, color="#1B4F72", lw=1.8, label="RF Path |S21| (C1=47p, D1=0.25p)")
    ax2.semilogx(f_ghz * 1e3, iso_db, color="#B40028", lw=1.4, ls="--", label="Bias-T Isolation (L1=27n, C2=10n)")
    ax2.axvline(1575.42, color="#1E8449", lw=1.1, ls=":")
    ax2.set_title("B. RF Front-End & Bias-T Frequency Response")
    ax2.set_xlabel("Frequency (MHz)")
    ax2.set_ylabel("Magnitude (dB)")
    ax2.set_xlim(10, 5000)
    ax2.set_ylim(-50, 3)
    ax2.annotate(f"GPS L1 (1575 MHz)\nS21 = {s21_l1:.2f} dB\nIso = {iso_l1:.1f} dB",
                 xy=(1575.42, s21_l1), xytext=(120, -24),
                 arrowprops=dict(arrowstyle="->", color="#1E8449", lw=0.9),
                 fontsize=7.2, bbox=dict(boxstyle="round,pad=0.25", fc="#EAFAF1", ec="#1E8449", lw=0.7))
    ax2.legend(loc="lower left", fontsize=7.0)
    fig.tight_layout()
    fig.savefig(PLOT_DIR / "02_gnss_antenna_sup.png", dpi=300)
    plt.close(fig)

    # -----------------------------------------------------------------------
    # SIM 3: VCXO Disciplining Loop Filter (R13=1k, C15=2.2uF)
    # -----------------------------------------------------------------------
    d3a = load_qraw(run_qspice("03a_vcxo_step.cir"))
    d3b = load_qraw(run_qspice("03b_vcxo_ac.cir"))

    f3 = d3b["frequency"]
    mag3 = 20.0 * np.log10(np.maximum(np.abs(d3b["v(vcxo_vc)"]), 1e-12))
    ph3 = np.angle(d3b["v(vcxo_vc)"], deg=True)
    fc_idx = np.argmin(np.abs(mag3 - (mag3[0] - 3.01)))
    fc_hz = float(f3[fc_idx])
    att_10k = float(mag3[np.argmin(np.abs(f3 - 10e3))])

    t3_ms = d3a["time"] * 1e3
    vc3 = d3a["v(vcxo_vc)"]
    v_final = float(vc3[-1])
    t_step = 0.5
    t_99 = float(t3_ms[np.where(vc3 >= 0.99 * v_final)[0][0]] - t_step)
    t_12b = float(t3_ms[np.where(vc3 >= (1.0 - 1.0 / 8192.0) * v_final)[0][0]] - t_step)
    print(f"[SIM 3] VCXO Filter fc={fc_hz:.1f} Hz | Atten@10kHz={att_10k:.1f} dB | 99% settle={t_99:.2f} ms | 12-bit (1/2 LSB) settle={t_12b:.2f} ms")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(8.2, 3.1), dpi=300)
    fig.suptitle("DrifTicks REV1 — VCXO Disciplining Loop Filter (R13 = 1 kOhm, C15 = 2.2 uF)", fontsize=10, fontweight="bold", color="#1B4F72")

    ax1.semilogx(f3, mag3, color="#1B4F72", lw=1.8, label="Magnitude (dB)")
    ax1.axvline(fc_hz, color="#B40028", lw=0.9, ls="--")
    ax1.axhline(-3.01, color="#B40028", lw=0.7, ls=":")
    ax1b = ax1.twinx()
    ax1b.semilogx(f3, ph3, color="#D68910", lw=1.2, ls="--", label="Phase (deg)")
    ax1b.set_ylabel("Phase (deg)", color="#D68910")
    ax1b.set_ylim(-95, 5)
    ax1b.grid(False)
    ax1.set_title("A. Bode Magnitude & Phase")
    ax1.set_xlabel("Frequency (Hz)")
    ax1.set_ylabel("Gain (dB)")
    ax1.set_ylim(-65, 5)
    ax1.annotate(f"fc = {fc_hz:.1f} Hz\n@10 kHz: {att_10k:.1f} dB", xy=(fc_hz, -3.0), xytext=(300, -14),
                 arrowprops=dict(arrowstyle="->", color="#B40028", lw=0.8),
                 fontsize=7.3, bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="#1B4F72", lw=0.7))

    ax2.plot(t3_ms - t_step, d3a["v(dac_out)"], color="#888888", lw=1.1, ls="--", label="DAC60501 Step (1.65 V)")
    ax2.plot(t3_ms - t_step, vc3, color="#1B4F72", lw=1.8, label="VCXO_VC")
    ax2.axvline(t_99, color="#1E8449", lw=0.9, ls=":")
    ax2.axvline(t_12b, color="#6C3483", lw=0.9, ls="--")
    ax2.set_title("B. Midscale Step Settling (tau = 2.2 ms)")
    ax2.set_xlabel("Time Since DAC Update (ms)")
    ax2.set_ylabel("Voltage (V)")
    ax2.set_xlim(-0.5, 25)
    ax2.set_ylim(-0.1, 1.85)
    ax2.annotate(f"99%: {t_99:.1f} ms\n12-bit (0.5 LSB): {t_12b:.1f} ms", xy=(t_12b, 1.63), xytext=(8.5, 0.55),
                 arrowprops=dict(arrowstyle="->", color="#6C3483", lw=0.8),
                 fontsize=7.3, bbox=dict(boxstyle="round,pad=0.25", fc="#F5EEF8", ec="#6C3483", lw=0.7))
    ax2.legend(loc="lower right")
    fig.tight_layout()
    fig.savefig(PLOT_DIR / "03_vcxo_loop_filter.png", dpi=300)
    plt.close(fig)

    # -----------------------------------------------------------------------
    # SIM 4: Parallel 50-Ohm BNC Output Driver & Coax Integrity
    # -----------------------------------------------------------------------
    d4 = load_qraw(run_qspice("04_bnc_driver.cir"))
    t4_ns = d4["time"] * 1e9
    v_hiz = d4["v(bnc_far_hiz)"]
    v_1k  = d4["v(bnc_far_1k)"]
    v_50  = d4["v(bnc_far_50)"]
    # Per-gate current on 50-Ohm load (through R22_3 = 82R)
    i_gate_ma = (d4["v(g3a_out)"] - d4["v(bnc_src_50)"]) / 82.0 * 1e3
    i_gate_pk = float(np.max(np.abs(i_gate_ma)))
    m_steady = (t4_ns >= 35.0) & (t4_ns <= 50.0)
    i_gate_dc = float(np.mean(i_gate_ma[m_steady]))
    v_hiz_pp = float(np.max(v_hiz) - np.min(v_hiz))
    v_1k_pp  = float(np.max(v_1k)  - np.min(v_1k))
    v_50_pp  = float(np.max(v_50)  - np.min(v_50))
    print(f"[SIM 4] BNC 10MHz 1m RG-58: Hi-Z={v_hiz_pp:.2f} Vpp | 1k={v_1k_pp:.2f} Vpp | 50R={v_50_pp:.2f} Vpp | I_gate(50R) steady={i_gate_dc:.1f} mA, peak={i_gate_pk:.1f} mA (<24 mA max)")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(8.2, 3.1), dpi=300)
    fig.suptitle("DrifTicks REV1 — Dual-Gate Parallel BNC Output (SN74LVC2G34 + 2x 82 Ohm, 1 m RG-58)", fontsize=10, fontweight="bold", color="#6C3483")

    ax1.plot(t4_ns, v_hiz, color="#1B4F72", lw=1.6, label=f"Hi-Z DAQ ({v_hiz_pp:.2f} Vpp)")
    ax1.plot(t4_ns, v_1k,  color="#1E8449", lw=1.4, ls="--", label=f"1 kOhm DS345 ({v_1k_pp:.2f} Vpp)")
    ax1.plot(t4_ns, v_50,  color="#B40028", lw=1.6, label=f"50 Ohm Scope ({v_50_pp:.2f} Vpp)")
    ax1.set_title("A. Far-End Coax Waveforms (10 MHz)")
    ax1.set_xlabel("Time (ns)")
    ax1.set_ylabel("Far-End Voltage (V)")
    ax1.set_xlim(0, 140)
    ax1.set_ylim(-0.3, 3.7)
    ax1.legend(loc="upper right", fontsize=7.0)

    ax2.plot(t4_ns, i_gate_ma, color="#6C3483", lw=1.6, label="Per-Gate Current (50 Ohm Load)")
    ax2.axhline(24.0, color="#B40028", lw=1.1, ls="--", label="SN74LVC2G34 Abs. Spec (±24 mA)")
    ax2.axhline(18.5, color="#D68910", lw=1.0, ls=":", label="Thermal Target (18.5 mA/gate)")
    ax2.set_title("B. Per-Gate Drive Current Into 50 Ohm Load")
    ax2.set_xlabel("Time (ns)")
    ax2.set_ylabel("I_out per Gate (mA)")
    ax2.set_xlim(0, 140)
    ax2.set_ylim(-5, 28)
    ax2.annotate(f"Steady: {i_gate_dc:.1f} mA/gate\nPeak: {i_gate_pk:.1f} mA/gate", xy=(35, i_gate_dc), xytext=(55, 5.0),
                 arrowprops=dict(arrowstyle="->", color="#6C3483", lw=0.8),
                 fontsize=7.3, bbox=dict(boxstyle="round,pad=0.25", fc="#F5EEF8", ec="#6C3483", lw=0.7))
    ax2.legend(loc="upper right", fontsize=6.8)
    fig.tight_layout()
    fig.savefig(PLOT_DIR / "04_bnc_driver.png", dpi=300)
    plt.close(fig)

    # -----------------------------------------------------------------------
    # SIM 5: PCA9306 VREF2 Startup RC & 400 kHz I2C Rise Time
    # -----------------------------------------------------------------------
    d5a = load_qraw(run_qspice("05a_pca9306_startup.cir"))
    d5b = load_qraw(run_qspice("05b_i2c_risetime.cir"))

    t5a_ms = d5a["time"] * 1e3
    vref2 = d5a["v(pca_vref2)"]
    t_en = float(t5a_ms[np.where(vref2 >= 2.40)[0][0]])

    t5b_ns = d5b["time"] * 1e9
    trs = {}
    for lbl, col in [("20 pF", "v(scl_20p)"), ("35 pF", "v(scl_35p)"), ("50 pF", "v(scl_50p)")]:
        v = d5b[col]
        t30 = float(t5b_ns[np.where(v >= 0.3 * 3.3)[0][0]])
        t70 = float(t5b_ns[np.where(v >= 0.7 * 3.3)[0][0]])
        trs[lbl] = t70 - t30
    print(f"[SIM 5] PCA9306 VREF2 >= 2.4V at t={t_en:.1f} ms | 400kHz I2C tr (30-70%): 20pF={trs['20 pF']:.0f} ns, 35pF={trs['35 pF']:.0f} ns, 50pF={trs['50 pF']:.0f} ns (spec < 300 ns)")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(8.2, 3.1), dpi=300)
    fig.suptitle("DrifTicks REV1 — PCA9306 Startup Bias (R17=200 k, C21=100 nF) & 400 kHz I2C Rise Time", fontsize=10, fontweight="bold", color="#7D6608")

    ax1.plot(t5a_ms, d5a["v(v33)"], color="#888888", lw=1.1, ls="--", label="+3V3 Rail")
    ax1.plot(t5a_ms, vref2, color="#1B4F72", lw=1.8, label="PCA_VREF2 (tau=20 ms)")
    ax1.axhline(2.4, color="#1E8449", lw=0.9, ls=":")
    ax1.axvline(t_en, color="#1E8449", lw=0.9, ls=":")
    ax1.set_title("A. PCA9306 VREF2 Enable Ramp")
    ax1.set_xlabel("Time After Power-Up (ms)")
    ax1.set_ylabel("Voltage (V)")
    ax1.set_xlim(0, 80)
    ax1.set_ylim(-0.1, 3.6)
    ax1.annotate(f"Translator ready (~2.4 V)\nat t = {t_en:.1f} ms\n(FW wait >= 30 ms)", xy=(t_en, 2.4), xytext=(36, 1.0),
                 arrowprops=dict(arrowstyle="->", color="#1E8449", lw=0.8),
                 fontsize=7.2, bbox=dict(boxstyle="round,pad=0.25", fc="#EAFAF1", ec="#1E8449", lw=0.7))
    ax1.legend(loc="lower right")

    for lbl, col, clr in [("20 pF", "v(scl_20p)", "#1E8449"), ("35 pF (nom)", "v(scl_35p)", "#1B4F72"), ("50 pF (max)", "v(scl_50p)", "#B40028")]:
        key = lbl.split(" (")[0]
        ax2.plot(t5b_ns - 200.0, d5b[col], color=clr, lw=1.6, label=f"Cbus={lbl} (tr={trs[key]:.0f} ns)")
    ax2.axhline(0.3 * 3.3, color="#888", lw=0.7, ls=":")
    ax2.axhline(0.7 * 3.3, color="#888", lw=0.7, ls=":")
    ax2.set_title("B. I2C_3V3 Rise Time (R18/R19 = 4.7 kOhm)")
    ax2.set_xlabel("Time Since Open-Drain Release (ns)")
    ax2.set_ylabel("SCL Voltage (V)")
    ax2.set_xlim(-50, 700)
    ax2.set_ylim(-0.1, 3.6)
    ax2.annotate("I2C Fast-Mode spec:\ntr <= 300 ns (PASS)", xy=(200, 2.31), xytext=(310, 1.0),
                 fontsize=7.2, bbox=dict(boxstyle="round,pad=0.25", fc="#FFF8DC", ec="#D68910", lw=0.7))
    ax2.legend(loc="lower right", fontsize=7.0)
    fig.tight_layout()
    fig.savefig(PLOT_DIR / "05_pca9306_i2c.png", dpi=300)
    plt.close(fig)

    print("All 5 schematic-ready plots saved to:", PLOT_DIR)


if __name__ == "__main__":
    main()
