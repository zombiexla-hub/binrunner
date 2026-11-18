"""Original + instrumental pairing with a sync CONFIDENCE GATE (R0: reads audio, never writes).

Lesson from 2026-10-14: Avid's Waveform Analysis returns an offset even when two clips share no
audio. So a pair is only "ready to group" when the measurement is strong AND consistent:
  1. global cross-correlation  -> offset + normalized peak (ncc) + peak-to-sidelobe ratio (psr)
  2. the same offset re-measured in 3 windows (early / middle / late) -> drift check
Different song edits (radio vs album, extended intro) show up as drift or a weak peak.

Offset sign: an event at time t in the instrumental happens at t + offset_s in the original.
  offset_s < 0  -> the instrumental has |offset| of EXTRA lead-in (trim its head / slip it earlier)
  offset_s > 0  -> the original has the extra lead-in
  offset_s == 0 -> starts line up; a source-timecode group is already in sync.

Calibration (the pilot show MUSIC bin, 2026-11-02):
  true pairs   ncc 0.28-0.92, every window ncc >= 0.22, drift 0-17.5 ms, psr 1.37-2.36
  false pairs  ncc 0.014-0.015, window ncc <= 0.043, drift 17-18 s,     psr 1.01-1.15
Music repeats every beat, so psr stays low even for a perfect match: ncc + window agreement
carry the decision (10x margin over false pairs); psr is informational.
"""
import os, re, subprocess
import numpy as np

SR = 4000            # analysis rate (Hz): keeps drums/bass/chords, cheap FFTs
MIN_NCC = 0.15       # global normalized peak (Pearson at the best lag); false pairs ~0.015
MIN_WIN_NCC = 0.12   # every drift window must also match; false pairs <= 0.043
# psr (peak / best competing peak outside ±0.25 s) is REPORTED, not gated: a perfect match on
# strongly periodic music scored 1.17, inside the false-pair band (1.01-1.15).
MAX_DRIFT_S = 0.04   # windows must agree within one 25 fps frame
WIN_S, SEARCH_S = 20.0, 15.0

_INSTR = re.compile(r"\binstrumental\b|\binst\b|\bkaraoke\b|\bbacking track\b", re.I)


def norm_title(name):
    s = os.path.splitext(name)[0] if re.search(r"\.(wav|mp3|m4a|aif+|mov|mp4)$", name, re.I) else name
    s = re.sub(r"^\s*\d{1,2}\s*-\s*", "", s)                         # "07 - "
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", s)                        # (Instrumental) [Explicit]
    s = re.sub(r"(official|instrumental|inst|karaoke|lyric video|hq|with backing vocals)", " ", s, flags=re.I)
    s = re.sub(r"\s\d+$", "", s.strip())                               # trailing " 4"
    if " - " in s:                                                     # "Artist - Title" -> Title
        s = s.split(" - ", 1)[1]
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def is_instrumental(name):
    return bool(_INSTR.search(name))


def find_pairs(items):
    """items: [{name, ...}] audio clips -> [(original_item, [instrumental_items])], plus orphans."""
    origs, insts = {}, []
    for it in items:
        (insts.append(it) if is_instrumental(it["name"]) else origs.setdefault(norm_title(it["name"]), []).append(it))
    pairs, orphans = {}, []
    for it in insts:
        key = norm_title(it["name"])
        hit = origs.get(key)
        if hit:
            pairs.setdefault(hit[0]["name"], (hit[0], []))[1].append(it)
        else:
            orphans.append(it["name"])
    return list(pairs.values()), orphans


def decode(path, sr=SR):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
                       capture_output=True, timeout=120)
    if r.returncode:
        raise RuntimeError(f"ffmpeg failed on {path}: {r.stderr[:200]!r}")
    x = np.frombuffer(r.stdout, dtype=np.float32).astype(np.float64)
    x -= x.mean()
    return x


def _xcorr(a, b):
    """Full cross-correlation via FFT; returns (lags, c) with lag = shift of b relative to a."""
    n = len(a) + len(b) - 1
    nfft = 1 << (n - 1).bit_length()
    c = np.fft.irfft(np.fft.rfft(a, nfft) * np.conj(np.fft.rfft(b, nfft)), nfft)
    c = np.concatenate([c[-(len(b) - 1):], c[:len(a)]])
    lags = np.arange(-(len(b) - 1), len(a))
    return lags, c


def _measure(a, b, sr=SR):
    lags, c = _xcorr(a, b)
    i = int(np.argmax(c))
    peak = c[i]
    guard = int(0.25 * sr)
    side = np.concatenate([c[:max(0, i - guard)], c[i + guard:]])
    psr = float(peak / max(np.max(side), 1e-12)) if side.size else float("inf")
    lag = int(lags[i])  # a[t + lag] ~ b[t]  -> b's content appears lag samples into a
    # Pearson at that lag over the overlap
    if lag >= 0:
        aa, bb = a[lag:lag + len(b)], b[:max(0, len(a) - lag)]
    else:
        aa, bb = a[:len(b) + lag], b[-lag:-lag + len(a)]
    m = min(len(aa), len(bb))
    aa, bb = aa[:m], bb[:m]
    ncc = float(np.dot(aa, bb) / (np.linalg.norm(aa) * np.linalg.norm(bb) + 1e-12)) if m else 0.0
    return lag, ncc, psr


def _window_lag(a, b, start_s, sr=SR):
    """Find where the window b[start:start+WIN] sits in a (search ±SEARCH_S around the same time)."""
    s, w, r = int(start_s * sr), int(WIN_S * sr), int(SEARCH_S * sr)
    seg = b[s:s + w]
    lo, hi = max(0, s - r), min(len(a), s + w + r)
    if len(seg) < w // 2 or hi - lo < len(seg):
        return None
    lag, ncc, psr = _measure(a[lo:hi], seg, sr)
    return (lo + lag - s) / sr, ncc, psr


def check_pair(orig_path, inst_path, edit_rate=25.0):
    a, b = decode(orig_path), decode(inst_path)
    lag, ncc, psr = _measure(a, b)
    dur = min(len(a), len(b)) / SR
    wins = []
    for frac in (0.12, 0.5, 0.82):
        st = max(0.0, frac * dur - WIN_S / 2)
        r = _window_lag(a, b, st)
        if r:
            wins.append({"at_s": round(st, 1), "offset_s": round(r[0], 4), "ncc": round(r[1], 3), "psr": round(r[2], 2)})
    offs = [w["offset_s"] for w in wins]
    drift = (max(offs) - min(offs)) if len(offs) >= 2 else None
    offset_s = lag / SR
    reasons = []
    if ncc < MIN_NCC:
        reasons.append(f"weak match (ncc {ncc:.2f} < {MIN_NCC})")
    weak_w = [w["at_s"] for w in wins if w["ncc"] < MIN_WIN_NCC]
    if weak_w:
        reasons.append(f"weak match in window(s) at {weak_w} s")
    if drift is None:
        reasons.append("too short for the drift check")
    elif drift > MAX_DRIFT_S:
        reasons.append(f"drift {drift * 1000:.0f} ms across the song (different edit?)")
    elif offs and abs(np.median(offs) - offset_s) > MAX_DRIFT_S:
        reasons.append("windows disagree with the global offset")
    return {
        "verdict": "READY" if not reasons else "REVIEW",
        "reasons": reasons,
        "offset_s": round(offset_s, 4),
        "offset_frames": round(offset_s * edit_rate, 2),
        "ncc": round(ncc, 3), "psr": round(psr, 2),
        "drift_ms": None if drift is None else round(drift * 1000, 1),
        "windows": wins,
        "len_orig_s": round(len(a) / SR, 2), "len_inst_s": round(len(b) / SR, 2),
    }


def audio_path(item, mxf_lookup):
    """Best playable audio for a bin item: managed MXF (what Avid plays) first, then the source file."""
    from .mediaindex import umid_key
    for m in item.get("media", []):
        if m.get("kind") == "managed" and m.get("media_mob_id"):
            p = mxf_lookup.get(umid_key(m["media_mob_id"]))
            if p and os.path.exists(p):
                return p, "managed"
    for m in item.get("media", []):
        if m.get("path") and os.path.exists(m["path"]):
            return m["path"], m.get("kind", "file")
    return None, None
