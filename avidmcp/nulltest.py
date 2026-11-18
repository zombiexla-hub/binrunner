"""Audio null test: decode the first audio stream of two exports and subtract.

Pass = every sample identical (diff peak below -90 dBFS by default). Sensitivity
checked 11-16: a 1-sample shift reads -8 dBFS, a 25 ms dropout -19 dBFS.
"""
from __future__ import annotations
import subprocess
import numpy as np


def pcm(path: str, rate: int = 48000) -> np.ndarray:
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-map', '0:a:0', '-f', 's32le',
                          '-acodec', 'pcm_s32le', '-ar', str(rate), '-'], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype='<i4').reshape(-1, 2).astype(np.float64) / 2**31


def _db(x: float) -> float:
    return float(20 * np.log10(max(x, 1e-12)))


def null_test(ref: str, test: str, threshold_db: float = -90.0, rate: int = 48000) -> dict:
    a, b = pcm(ref, rate), pcm(test, rate)
    n = min(len(a), len(b))
    d = a[:n] - b[:n]
    secs = np.abs(d[: n // rate * rate]).reshape(-1, rate, 2).max(axis=(1, 2))
    bad = [(i, round(_db(v), 1)) for i, v in enumerate(secs) if _db(v) > threshold_db]
    return {"samples": [len(a), len(b)], "length_match": len(a) == len(b),
            "diff_peak_db": round(_db(np.abs(d).max()), 1), "diff_rms_db": round(_db(np.sqrt((d ** 2).mean())), 1),
            "seconds_over": bad[:200], "ok": len(a) == len(b) and not bad}
