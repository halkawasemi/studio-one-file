# -*- coding: utf-8 -*-
"""listen_compare.py -- Layer-1 objective comparison of two WAV renders (T-167).

Compares a candidate WAV against a reference WAV using only objective
measurements, entirely on the local machine (audio never leaves the PC):

  - duration / sample rate / channels
  - sample peak (dBFS)
  - integrated loudness and true peak (ffmpeg loudnorm, EBU R128 based)
  - per-block (5 s) RMS curve difference
  - per-block spectral band balance difference (4 bands, FFT of mono mix)
  - per-block stereo correlation difference

Verdict thresholds are the constants below; they are starting values to be
tuned with real cases. Blocks where the reference is below the activity
floor are excluded from the curve/band/correlation differences so silence
does not dominate the comparison.

Usage:
    python listen_compare.py REFERENCE.wav CANDIDATE.wav [--json OUT.json]
Exit code: 0 = MATCH, 1 = DIFFERENT, 2 = error.
"""

import glob
import json
import math
import subprocess
import sys
import wave

try:
    import numpy as np
except Exception:
    # Any import failure (missing, broken install, ...) is a startup
    # error (exit 2), never a DIFFERENT verdict (exit 1).
    # _entry() checks for np is None.
    np = None

BLOCK_SECONDS = 5.0
ACTIVITY_FLOOR_DB = -60.0          # reference block RMS above this counts as active
TH_LUFS = 0.5                      # integrated loudness difference (LU)
TH_TRUE_PEAK = 0.5                 # true peak difference (dB)
TH_BLOCK_RMS_MEAN = 0.5            # mean |block RMS diff| over active blocks (dB)
TH_BLOCK_RMS_MAX = 1.5             # max |block RMS diff| over active blocks (dB)
TH_BAND_MEAN = 1.0                 # mean |band level diff| over active blocks (dB)
TH_CORR_MEAN = 0.05                # mean |stereo correlation diff| over active blocks
BANDS = [(20, 120), (120, 1000), (1000, 6000), (6000, 16000)]
EPS = 1e-12


def find_ffmpeg():
    import os
    import shutil

    found = shutil.which("ffmpeg")
    if found:
        return found
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        pats = glob.glob(
            os.path.join(
                local_app_data,
                "Microsoft",
                "WinGet",
                "Packages",
                "Gyan.FFmpeg_*",
                "ffmpeg-*-full_build",
                "bin",
                "ffmpeg.exe",
            )
        )
        if pats:
            return pats[0]
    return "ffmpeg"


def loudnorm(ffmpeg, path):
    """Return (integrated LUFS, true peak dB) via ffmpeg loudnorm analysis."""
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", "-i", path,
         "-vn", "-af", "loudnorm=print_format=json", "-f", "null", "-"],
        capture_output=True, timeout=1200,
    )
    text = proc.stderr.decode("utf-8", errors="replace")
    start = text.rfind("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise RuntimeError("loudnorm JSON not found in ffmpeg output")
    data = json.loads(text[start:end + 1])
    return float(data["input_i"]), float(data["input_tp"])


def read_wav(path):
    """Return (sample_rate, float64 array shape (frames, channels) in [-1, 1))."""
    with wave.open(path, "rb") as w:
        rate = w.getframerate()
        channels = w.getnchannels()
        width = w.getsampwidth()
        frames = w.getnframes()
        raw = w.readframes(frames)
    if width == 3:
        b = np.frombuffer(raw, dtype=np.uint8)
        b = b[: (len(b) // 3) * 3].reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v >= (1 << 23), v - (1 << 24), v).astype(np.float64) / float(1 << 23)
    elif width == 2:
        v = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
    elif width == 4:
        v = np.frombuffer(raw, dtype=np.int32).astype(np.float64) / float(1 << 31)
    else:
        raise RuntimeError("unsupported sample width: %d bytes" % width)
    v = v[: (len(v) // channels) * channels].reshape(-1, channels)
    return rate, v


def block_analysis(rate, samples):
    """Per-block RMS (mono), band levels (mono), stereo correlation."""
    mono = samples.mean(axis=1)
    block = int(rate * BLOCK_SECONDS)
    nblocks = int(math.ceil(len(mono) / block))
    rms_db, corr, band_db = [], [], []
    freqs = None
    for i in range(nblocks):
        seg = mono[i * block:(i + 1) * block]
        if len(seg) == 0:
            rms_db.append(-120.0)
            corr.append(1.0)
            band_db.append([-120.0] * len(BANDS))
            continue
        rms = float(np.sqrt(np.mean(seg ** 2)))
        rms_db.append(20.0 * math.log10(rms + EPS))
        if samples.shape[1] >= 2:
            seg2 = samples[i * block:(i + 1) * block]
            l, r = seg2[:, 0], seg2[:, 1]
            denom = float(np.sqrt(np.mean(l ** 2) * np.mean(r ** 2)))
            corr.append(float(np.mean(l * r) / denom) if denom > EPS else 1.0)
        else:
            corr.append(1.0)
        spec = np.fft.rfft(seg * np.hanning(len(seg)))
        if freqs is None or len(freqs) != len(spec):
            freqs = np.fft.rfftfreq(len(seg), d=1.0 / rate)
        power = (np.abs(spec) ** 2)
        levels = []
        for lo, hi in BANDS:
            mask = (freqs >= lo) & (freqs < hi)
            p = float(power[mask].sum()) if mask.any() else 0.0
            levels.append(10.0 * math.log10(p / (len(seg) ** 2) + EPS))
        band_db.append(levels)
    return {
        "rms_db": rms_db,
        "corr": corr,
        "band_db": band_db,
        "nblocks": nblocks,
    }


def measure(ffmpeg, path):
    rate, samples = read_wav(path)
    lufs, true_peak = loudnorm(ffmpeg, path)
    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    return {
        "path": path,
        "rate": rate,
        "channels": int(samples.shape[1]),
        "duration": len(samples) / float(rate),
        "sample_peak_db": 20.0 * math.log10(peak + EPS),
        "lufs": lufs,
        "true_peak_db": true_peak,
        "blocks": block_analysis(rate, samples),
    }


def compare(ref, cand):
    rb, cb = ref["blocks"], cand["blocks"]
    n = min(rb["nblocks"], cb["nblocks"])
    active = [i for i in range(n) if rb["rms_db"][i] > ACTIVITY_FLOOR_DB]
    diffs = {
        "duration": cand["duration"] - ref["duration"],
        "lufs": cand["lufs"] - ref["lufs"],
        "true_peak_db": cand["true_peak_db"] - ref["true_peak_db"],
        "sample_peak_db": cand["sample_peak_db"] - ref["sample_peak_db"],
    }
    block_rows = []
    for i in active:
        block_rows.append({
            "index": i,
            "start_s": i * BLOCK_SECONDS,
            "rms_diff": cb["rms_db"][i] - rb["rms_db"][i],
            "band_diff": [cb["band_db"][i][k] - rb["band_db"][i][k]
                          for k in range(len(BANDS))],
            "corr_diff": cb["corr"][i] - rb["corr"][i],
        })
    if block_rows:
        rms_abs = [abs(r["rms_diff"]) for r in block_rows]
        diffs["block_rms_mean_abs"] = float(np.mean(rms_abs))
        diffs["block_rms_max_abs"] = float(np.max(rms_abs))
        diffs["band_mean_abs"] = [
            float(np.mean([abs(r["band_diff"][k]) for r in block_rows]))
            for k in range(len(BANDS))
        ]
        diffs["corr_mean_abs"] = float(np.mean([abs(r["corr_diff"]) for r in block_rows]))
        worst = sorted(block_rows, key=lambda r: -abs(r["rms_diff"]))[:3]
        diffs["worst_blocks"] = [
            {"start_s": r["start_s"], "rms_diff": r["rms_diff"]} for r in worst
        ]
    else:
        diffs["block_rms_mean_abs"] = 0.0
        diffs["block_rms_max_abs"] = 0.0
        diffs["band_mean_abs"] = [0.0] * len(BANDS)
        diffs["corr_mean_abs"] = 0.0
        diffs["worst_blocks"] = []
    diffs["active_blocks"] = len(block_rows)
    diffs["total_blocks"] = n

    failures = []
    if abs(diffs["lufs"]) > TH_LUFS:
        failures.append("integrated loudness differs by %+.2f LU (threshold %.2f)"
                        % (diffs["lufs"], TH_LUFS))
    if abs(diffs["true_peak_db"]) > TH_TRUE_PEAK:
        failures.append("true peak differs by %+.2f dB (threshold %.2f)"
                        % (diffs["true_peak_db"], TH_TRUE_PEAK))
    if diffs["block_rms_mean_abs"] > TH_BLOCK_RMS_MEAN:
        failures.append("block RMS mean |diff| %.2f dB (threshold %.2f)"
                        % (diffs["block_rms_mean_abs"], TH_BLOCK_RMS_MEAN))
    if diffs["block_rms_max_abs"] > TH_BLOCK_RMS_MAX:
        failures.append("block RMS max |diff| %.2f dB (threshold %.2f)"
                        % (diffs["block_rms_max_abs"], TH_BLOCK_RMS_MAX))
    for k, bd in enumerate(diffs["band_mean_abs"]):
        if bd > TH_BAND_MEAN:
            failures.append("band %d-%d Hz mean |diff| %.2f dB (threshold %.2f)"
                            % (BANDS[k][0], BANDS[k][1], bd, TH_BAND_MEAN))
    if diffs["corr_mean_abs"] > TH_CORR_MEAN:
        failures.append("stereo correlation mean |diff| %.3f (threshold %.2f)"
                        % (diffs["corr_mean_abs"], TH_CORR_MEAN))
    return diffs, failures


def fmt_measure(m):
    return (
        "  duration %.2f s, %d Hz, %d ch\n"
        "  sample peak %.2f dBFS, true peak %.2f dBTP, integrated %.2f LUFS"
        % (m["duration"], m["rate"], m["channels"],
           m["sample_peak_db"], m["true_peak_db"], m["lufs"])
    )


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2
    ref_path, cand_path = argv[1], argv[2]
    json_out = None
    if "--json" in argv:
        json_out = argv[argv.index("--json") + 1]
    ffmpeg = find_ffmpeg()
    try:
        ref = measure(ffmpeg, ref_path)
        cand = measure(ffmpeg, cand_path)
    except Exception as exc:  # noqa: BLE001
        print("ERROR: %s" % exc)
        return 2
    diffs, failures = compare(ref, cand)
    lines = []
    lines.append("REFERENCE: %s" % ref_path)
    lines.append(fmt_measure(ref))
    lines.append("CANDIDATE: %s" % cand_path)
    lines.append(fmt_measure(cand))
    lines.append(
        "DIFFS: LUFS %+.2f, true peak %+.2f dB, sample peak %+.2f dB, duration %+.2f s"
        % (diffs["lufs"], diffs["true_peak_db"], diffs["sample_peak_db"], diffs["duration"]))
    lines.append(
        "BLOCKS: %d active / %d total; RMS mean |diff| %.2f dB, max %.2f dB; "
        "band mean |diff| %s dB; corr mean |diff| %.3f"
        % (diffs["active_blocks"], diffs["total_blocks"],
           diffs["block_rms_mean_abs"], diffs["block_rms_max_abs"],
           "/".join("%.2f" % b for b in diffs["band_mean_abs"]),
           diffs["corr_mean_abs"]))
    for w in diffs["worst_blocks"]:
        lines.append("  worst block at %.0f s: RMS diff %+.2f dB" % (w["start_s"], w["rms_diff"]))
    if failures:
        lines.append("VERDICT: DIFFERENT")
        for f in failures:
            lines.append("  - %s" % f)
    else:
        lines.append("VERDICT: MATCH")
    report = "\n".join(lines)
    print(report)
    if json_out:
        payload = {
            "reference": {k: v for k, v in ref.items() if k != "blocks"},
            "candidate": {k: v for k, v in cand.items() if k != "blocks"},
            "diffs": diffs,
            "failures": failures,
            "verdict": "DIFFERENT" if failures else "MATCH",
        }
        with open(json_out, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
    return 1 if failures else 0


def _entry():
    if np is None:
        print("ERROR: numpy could not be imported "
              "(see requirements.txt)")
        return 2
    try:
        return main(sys.argv)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        # Any unexpected crash is an error (exit 2); exit 1 is
        # reserved for a completed comparison that found differences.
        print("ERROR: %s" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(_entry())

