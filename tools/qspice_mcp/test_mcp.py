"""Fast offline unit & smoke tests for tools/qspice_mcp.

Creates synthetic binary `.qraw` files (real transient float64, float64+float32,
and complex AC sweep) and `.cir` netlists in a temp directory so all tests run
offline in <1 s even without invoking QSPICE64.exe.

Run from repo root:
    python -m tools.qspice_mcp.test_mcp
"""

from __future__ import annotations

import math
import tempfile
from pathlib import Path

import numpy as np

from tools.qspice_mcp.analysis import _apply_param_to_netlist
from tools.qspice_mcp.qraw import load_qraw
from tools.qspice_mcp.runner import parse_cir_metadata, summarize_log
from tools.qspice_mcp.server import (
    list_sims,
    mcp,
    measure_step,
    plot_waveforms,
    run_sim,
    summarize_qraw,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = REPO_ROOT / "hardware" / "sim" / "qspice"


def _write_tran_qraw(path: Path, tau: float = 1e-3, v_final: float = 5.0, float32_vars: bool = False) -> None:
    t = np.linspace(0.0, 10.0 * tau, 1001, dtype="<f8")
    vout = v_final * (1.0 - np.exp(-t / tau))
    i_load = vout / 100.0

    header = (
        "Title: RC Step Response\n"
        "Plotname: Transient Analysis\n"
        "Flags: real\n"
        "No. Variables: 3\n"
        f"No. Points: {t.size}\n"
        "Variables:\n"
        "\t0\ttime\ttime\n"
        "\t1\tv(vout)\tvoltage\n"
        "\t2\ti(rload)\tcurrent\n"
        "Binary:\n"
    ).encode("latin1")

    if float32_vars:
        dt = np.dtype([("t", "<f8"), ("v", "<f4"), ("i", "<f4")])
        arr = np.empty(t.size, dtype=dt)
        arr["t"] = t
        arr["v"] = vout.astype("<f4")
        arr["i"] = i_load.astype("<f4")
        payload = arr.tobytes()
    else:
        mat = np.column_stack([t, vout, i_load]).astype("<f8")
        payload = mat.tobytes()

    path.write_bytes(header + payload)


def _write_ac_qraw(path: Path, fc: float = 1e4) -> None:
    freq = np.logspace(1, 7, 601, dtype="<f8")
    h = (1.0 / (1.0 + 1j * (freq / fc))).astype("<c16")

    header = (
        "Title: First-Order Lowpass AC\n"
        "Plotname: AC Analysis\n"
        "Flags: complex\n"
        "No. Variables: 2\n"
        f"No. Points: {freq.size}\n"
        "Variables:\n"
        "\t0\tfrequency\tfrequency\n"
        "\t1\tv(out)\tvoltage\n"
        "Binary:\n"
    ).encode("latin1")

    dt = np.dtype([("f", "<f8"), ("v", "<c16")])
    arr = np.empty(freq.size, dtype=dt)
    arr["f"] = freq
    arr["v"] = h
    path.write_bytes(header + arr.tobytes())


def test_synthetic_qraw_and_analysis() -> None:
    assert mcp.name == "qspice"
    with tempfile.TemporaryDirectory(prefix="qspice_mcp_test_") as td:
        tmp = Path(td)

        # 1. Real float64 transient step: analytical 10-90% rise time = ln(9) * tau
        tau = 1e-3
        tran_path = tmp / "rc_step.qraw"
        _write_tran_qraw(tran_path, tau=tau, v_final=5.0, float32_vars=False)
        q = load_qraw(tran_path)
        assert q.analysis_type == "tran" and q.n_pts == 1001
        assert q.resolve_signal("vout") == "v(vout)"

        s = summarize_qraw(str(tran_path), signals=["vout", "i(rload)"])
        assert s["ok"] is True
        assert abs(s["metrics"]["v(vout)"]["final"] - 5.0) < 0.01

        step = measure_step(str(tran_path), "vout")
        assert step["ok"] is True and step["edge"] == "rising"
        expected_tr = math.log(9.0) * tau
        assert abs(step["rise_time_10_90_s"] - expected_tr) / expected_tr < 0.02
        assert step["overshoot_pct"] < 0.5

        png_lin = tmp / "tran.png"
        pl = plot_waveforms(str(tran_path), ["v(vout)", "i(rload)"], out_png=str(png_lin))
        assert pl["ok"] is True and pl["plot_type"] == "linear" and png_lin.is_file()

        # 2. Mixed float64 + float32 transient binary layout
        tran_f32 = tmp / "rc_step_f32.qraw"
        _write_tran_qraw(tran_f32, tau=tau, v_final=3.3, float32_vars=True)
        s32 = summarize_qraw(str(tran_f32), signals=["v(vout)"])
        assert s32["ok"] is True and abs(s32["metrics"]["v(vout)"]["final"] - 3.3) < 0.02

        # 3. Complex AC sweep: analytical -3 dB frequency == fc
        fc = 1e4
        ac_path = tmp / "lpf_ac.qraw"
        _write_ac_qraw(ac_path, fc=fc)
        ac_sum = summarize_qraw(str(ac_path), signals=["out"])
        assert ac_sum["ok"] is True and ac_sum["is_complex"] is True
        f3db = ac_sum["metrics"]["v(out)"]["minus_3db_freqs_hz"]
        assert f3db and abs(f3db[0] - fc) / fc < 0.02, f"Expected -3 dB near {fc}, got {f3db}"

        png_bode = tmp / "bode.png"
        pb = plot_waveforms(str(ac_path), ["v(out)"], out_png=str(png_bode))
        assert pb["ok"] is True and pb["plot_type"] == "bode" and png_bode.is_file()

        # 4. Netlist metadata, param sweep substitution modes, and log summarizer
        cir_path = tmp / "rc.cir"
        cir_text = "* RC Testbench\n.param RVAL=1k\nR1 in out {RVAL}\nC1 out 0 10n\n.tran 100u\n.end\n"
        cir_path.write_text(cir_text, encoding="utf-8")
        meta = parse_cir_metadata(cir_path)
        assert meta["title"] == "RC Testbench"
        assert ".tran" in meta["analyses"]
        assert "RVAL=1k" in meta["params"]

        mod1, mode1 = _apply_param_to_netlist(cir_text, "RVAL", "2.2k")
        assert mode1 == "param_update" and "RVAL=2.2k" in mod1
        mod2, mode2 = _apply_param_to_netlist(cir_text, "C1", "22n")
        assert mode2 == "component_value" and "C1 out 0 22n" in mod2
        mod3, mode3 = _apply_param_to_netlist("* t\nR1 a 0 {RX}\n.end\n", "RX", "4.7k")
        assert mode3 == "param_insert" and ".param RX=4.7k" in mod3

        ls = summarize_log("Warning: floating node n1\nTotal elapsed time: 0.123 seconds\n")
        assert ls["warning_count"] == 1 and ls["error_count"] == 0 and ls["elapsed"] == "0.123 seconds"

        # 5. Graceful error on missing netlist / unknown signal
        bad_sim = run_sim(str(tmp / "does_not_exist.cir"))
        assert bad_sim["ok"] is False and bad_sim["error"]
        bad_sig = summarize_qraw(str(tran_path), signals=["v(nonexistent)"])
        assert bad_sig["ok"] is False

    print("[PASS] Synthetic .qraw (tran f64/f32, AC Bode), step metrics, plots, .cir metadata & param sweep modes")


def test_real_sim_dir_listing() -> None:
    if not SIM_DIR.is_dir():
        print(f"[SKIP] Default sim dir not present: {SIM_DIR}")
        return
    res = list_sims(str(SIM_DIR))
    assert res["ok"] is True and res["count"] >= 1
    print(f"[PASS] list_sims({SIM_DIR.name}): {res['count']} .cir testbenches discovered")


def test_unit_offline() -> None:
    test_synthetic_qraw_and_analysis()
    test_real_sim_dir_listing()


def main() -> None:
    test_unit_offline()
    print("\nALL QSPICE_MCP CHECKS PASSED.")


if __name__ == "__main__":
    main()
