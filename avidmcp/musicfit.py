"""Find clean music edits: cut a song to a length without anyone hearing the join.

An edit joins two bass hits. It is clean when the music around the first hit sounds like the music around the second
one (the 2 s before and the 2 s after, each compared band by band): the song is at the same place in a repeat, so the
ear follows it across. Both hits must also sit at nearly the same spot inside their frame, or the beat stumbles.
A jump skips ahead, a loop goes back and plays a phrase again. The song keeps its own top and its own ending.

Needs ffmpeg to decode; the rest is numpy. Nothing here touches Avid.
"""
import subprocess

import numpy as np

SR = 11025
WINDOW_S = 2.0          # what is compared on each side of a join
MIN_PIECE_S = 2.5       # no shorter piece of music between two edits
MIN_TOP_S = 3.0         # the song plays this long before the first edit
MIN_TAIL_S = 3.0        # and this long after the last one
PHASE_TOL = 0.3         # of a frame, between the two hits of a join
CLEAN = 0.88            # alike from here up: the join passes unheard
BY_EAR = 0.70           # on the beat and in a similar passage, but someone has to listen to it
MAX_JOINS = 2500        # joins looked at when two edits are combined
EDIT_COST = 0.03        # what one more edit costs in the ranking


def decode(path, sr=SR, channels=1):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", str(channels), "-ar", str(sr), "-f", "f32le", "-"],
                       capture_output=True)
    if r.returncode or not r.stdout:
        raise RuntimeError(f"ffmpeg could not read the sound of {path}: {r.stderr.decode(errors='replace').strip()[-200:]}")
    x = np.frombuffer(r.stdout, np.float32)
    return x if channels == 1 else x[:len(x) // channels * channels].reshape(-1, channels)


def _spectrum(x, n, hop):
    """Magnitude spectrum frame by frame, in blocks so a long song does not fill the memory."""
    count = 1 + (len(x) - n) // hop
    w = np.hanning(n).astype(np.float32)
    view = np.lib.stride_tricks.sliding_window_view(x, n)[::hop][:count]
    for i in range(0, count, 2048):
        yield np.abs(np.fft.rfft(view[i:i + 2048] * w, axis=1))


def hits_in(x, sr=SR, lo=35, hi=140, n=1024, hop=128, min_gap=0.18):
    """(times in seconds, strengths) of the hits in a band, the bass drum by default: rises above what is usual
    around them."""
    if len(x) < n * 4:
        return np.array([]), np.array([])
    f = np.fft.rfftfreq(n, 1 / sr)
    m = (f >= lo) & (f <= hi)
    band = np.concatenate([s[:, m].sum(axis=1) for s in _spectrum(x, n, hop)])
    if band.max() <= 0:
        return np.array([]), np.array([])
    e = np.log1p(30 * band / band.max())
    d = np.maximum(0, np.diff(e, prepend=e[0]))
    dt = hop / sr
    win = int(1.0 / dt)
    c1, c2 = np.concatenate([[0], np.cumsum(d)]), np.concatenate([[0], np.cumsum(d * d)])
    out = []
    for i in range(2, len(d) - 2):
        if d[i] <= 0.02 or d[i] < d[i - 1] or d[i] < d[i + 1]:
            continue
        a, b = max(0, i - win), min(len(d), i + win)
        mean = (c1[b] - c1[a]) / (b - a)
        std = np.sqrt(max(0.0, (c2[b] - c2[a]) / (b - a) - mean * mean))
        if d[i] <= 1.6 * mean + 0.25 * std:
            continue
        if out and (i - out[-1]) * dt < min_gap:
            if d[i] > d[out[-1]]:
                out[-1] = i
        else:
            out.append(i)
    return np.array([i * dt for i in out]), np.array([float(d[i]) for i in out])


def _features(x, sr=SR, n=2048, hop=256, bands=48):
    f = np.fft.rfftfreq(n, 1 / sr)
    edges = np.geomspace(40, sr / 2 * 0.95, bands + 1)
    groups = [(f >= a) & (f < b) for a, b in zip(edges[:-1], edges[1:])]
    rows = [np.stack([(s[:, g] ** 2).sum(axis=1) for g in groups], axis=1) for s in _spectrum(x, n, hop)]
    m = np.concatenate(rows)
    return np.log1p(1e4 * m / (m.max() + 1e-12)).astype(np.float32), hop / sr


def _alike(feat, dt, times):
    """Matrix of how alike the music is around every pair of times: the worse of before and after, -1 .. 1."""
    w = int(WINDOW_S / dt)
    at = (times / dt).astype(int)
    ok = (at - w >= 0) & (at + w < len(feat))

    def rows(shift):
        m = np.zeros((len(times), w * feat.shape[1]), np.float32)
        for k in np.where(ok)[0]:
            v = feat[at[k] + shift:at[k] + shift + w].ravel()
            v = v - v.mean()
            m[k] = v / (np.linalg.norm(v) + 1e-9)
        return m
    before, after = rows(-w), rows(0)
    s = np.minimum(before @ before.T, after @ after.T)
    s[~ok, :] = -1
    s[:, ~ok] = -1
    return s


def _pulse(x):
    """The song's rhythm: how much new sound arrives in each step of 256 samples."""
    feat, _ = _features(x)
    return [round(float(v), 4) for v in np.maximum(0, np.diff(feat, axis=0, prepend=feat[:1])).mean(axis=1)]


def _edit_points(x, hits, strength):
    """Where an edit may fall: the stronger bass hits, plus the strongest attacks in the rest of the sound (a song
    without a drum kit still has chords and plucks to cut on)."""
    points = list(hits[strength >= np.median(strength)]) if len(hits) else []
    for lo, hi in ((140, 1000), (1000, 5000)):
        t, v = hits_in(x, lo=lo, hi=hi)
        points += list(t[np.argsort(-v)[:250]])
    out = []
    for p in sorted(points):
        if not out or p - out[-1] >= 0.03:
            out.append(p)
    return np.array(out)


def analyse(path, fps):
    """What the song offers: where it starts and ends, its bass hits, and every clean join (a, b, alike):
    play up to a, go on from b. Times in seconds; a and b fall on the same spot of their frames at `fps`."""
    x = decode(path)
    if len(x) < SR * 8:
        raise ValueError("the music is shorter than 8 seconds: nothing to edit")
    k = SR // 10
    rms = np.sqrt(np.maximum(0, np.convolve(x.astype(np.float64) ** 2, np.ones(k) / k, mode="same")))
    loud = np.where(rms > 0.01 * rms.max())[0]
    if rms.max() <= 0 or not len(loud):
        raise ValueError("the music is silent")
    end = float(min(len(x) / SR, loud[-1] / SR + 0.75))
    hits, strength = hits_in(x)
    joins = []
    strong = _edit_points(x, hits, strength)
    if len(strong):
        feat, dt = _features(x)
        s = _alike(feat, dt, strong)
        frame = strong * fps
        phase = frame - np.floor(frame)
        for i, j in zip(*np.where(s >= BY_EAR)):
            a, b = strong[i], strong[j]
            if abs(phase[i] - phase[j]) > PHASE_TOL or a < MIN_TOP_S or end - b < MIN_TAIL_S:
                continue
            if b > a + 4 or (1.4 <= a - b and b >= MIN_TOP_S):
                joins.append((float(a), float(b), float(s[i, j])))
    return {"duration": len(x) / SR, "start": float(loud[0] / SR), "end": end, "hits": [float(h) for h in hits],
            "strength": [float(v) for v in strength], "joins": joins,
            "points": [round(float(p), 4) for p in strong], "pulse": _pulse(x)}


def fit(song, target, tolerance, min_alike=CLEAN, top=3):
    """The best edits that bring the song to `target` seconds, give or take `tolerance`: a list, best first, of
    {"pieces": [(in, out)], "edits": [...], "length", "alike"}. Empty when nothing clean fits. Fewer edits win unless
    the extra one sounds clearly better."""
    end = song["end"]
    lo, hi = target - tolerance, target + tolerance
    off = lambda length: 0.02 * abs(length - target) / max(tolerance, 1e-6)
    out = []

    def add(score, pieces, edits):
        length = sum(b - a for a, b in pieces)
        out.append({"pieces": pieces, "length": round(length, 3), "alike": round(min([e["alike"] for e in edits], default=1.0), 3),
                    "edits": edits, "_score": score})
    edit = lambda a, b, v: {"kind": "jump" if b > a else "loop", "out": round(a, 3), "in": round(b, 3), "alike": round(v, 3)}
    if lo <= end <= hi:
        add(1.0 - off(end), [(0.0, end)], [])
    joins = sorted((j for j in song["joins"] if j[2] >= min_alike), key=lambda j: -j[2])
    for a, b, v in joins:
        length = end + a - b
        if lo <= length <= hi:
            add(v - EDIT_COST - off(length), [(0.0, a), (b, end)], [edit(a, b, v)])
    short = joins[:MAX_JOINS]
    if short:
        a, b, v = (np.array(c) for c in zip(*short))
        length = end + (a - b)[:, None] + (a - b)[None, :]
        good = (length >= lo) & (length <= hi) & (a[None, :] >= b[:, None] + MIN_PIECE_S)
        score = np.minimum(v[:, None], v[None, :]) - 2 * EDIT_COST - 0.02 * np.abs(length - target) / max(tolerance, 1e-6)
        score[~good] = -9
        for k in np.argsort(-score, axis=None)[:200]:
            i, j = np.unravel_index(k, score.shape)
            if score[i, j] <= -9:
                break
            add(float(score[i, j]), [(0.0, float(a[i])), (float(b[i]), float(a[j])), (float(b[j]), end)],
                [edit(a[i], b[i], float(v[i])), edit(a[j], b[j], float(v[j]))])
    out.sort(key=lambda p: -p["_score"])
    picked = []
    for p in out:                                    # the runners-up should be other edits, not the same one a beat later
        if all(len(p["pieces"]) != len(q["pieces"]) or max(abs(u - w) for x, y in zip(p["pieces"], q["pieces"]) for u, w in zip(x, y)) > 4
               for q in picked):
            picked.append(p)
        if len(picked) == top:
            break
    for p in picked:
        p.pop("_score")
    return picked


def blend(song, target, tolerance):
    """For a song that never repeats itself at the length asked for: its top, then a one-second dissolve into its own
    ending, placed where the beat of the two lines up best and landing on a hit. Works on nearly any song; a listener
    can notice the change of passage, so it is always one to listen to."""
    end = song["end"]
    if end <= target or target < 8:
        return None
    pulse, dt = np.array(song["pulse"]), 256 / SR
    w = int(WINDOW_S / dt)
    best = None
    for b in song["points"]:
        for a in np.arange(max(MIN_TOP_S, target - tolerance - (end - b)), target + tolerance - (end - b), dt):
            tail = end - b
            if tail < max(MIN_TAIL_S, target * 0.2) or a < target * 0.3 or b - a < 2:
                continue
            i, j = int(a / dt), int(b / dt)
            if i - w < 0 or j - w < 0 or i + w > len(pulse) or j + w > len(pulse):
                continue
            u, v = pulse[i - w:i + w], pulse[j - w:j + w]
            u, v = u - u.mean(), v - v.mean()
            beat = float((u * v).sum() / (np.linalg.norm(u) * np.linalg.norm(v) + 1e-9))
            score = beat - 0.05 * abs(a + tail - target) / max(tolerance, 1e-6)
            if best is None or score > best[0]:
                best = (score, float(a), float(b), beat)
    if best is None:
        return None
    _, a, b, beat = best
    return {"pieces": [(0.0, a), (b, end)], "length": round(a + end - b, 3), "alike": round(beat, 3), "dissolve_s": 1.0,
            "edits": [{"kind": "dissolve", "out": round(a, 3), "in": round(b, 3), "alike": round(beat, 3)}]}


def near(song, target, reach=20.0, min_alike=CLEAN):
    """Lengths around `target` that do have a clean edit, nearest first: what to offer when nothing fits."""
    found = []
    for step in range(1, int(reach) + 1):
        for t in (target - step, target + step):
            if t >= 8:
                for p in fit(song, t, 0.5, min_alike, top=1):
                    if all(abs(p["length"] - q) > 1.5 for q in found):
                        found.append(p["length"])
        if len(found) >= 3:
            break
    return [round(v, 1) for v in found[:3]]


def fade_out(song, target):
    """The song from its top, faded out at `target`: no edit, no ending of its own."""
    if song["end"] < target:
        return None
    return {"pieces": [(0.0, float(target))], "length": round(float(target), 3), "alike": 1.0, "edits": [], "fade": True}


def frames(plan, fps, dissolve=2, limit=None):
    """The plan in frames: [{"in", "len", "dissolve"}], pieces back to back. Out points and in points sit on the frame of
    their hit; `limit` is the clip's own length. The dissolve into a piece ends on the cut, so its first hit is clean and
    the piece needs that much music before its in point."""
    out = []
    last = len(plan["pieces"]) - 1
    d = max(1, int(round(plan["dissolve_s"] * fps))) if plan.get("dissolve_s") else dissolve
    for k, (a, b) in enumerate(plan["pieces"]):
        fa = 0 if k == 0 and a == 0 else int(a * fps)
        fb = int(round(b * fps)) if k == last else int(b * fps)
        if limit is not None:
            fb = min(fb, limit)
        if fb - fa <= d or (k and fa < d):
            raise ValueError("a piece of the plan is too short for the dissolve")
        out.append({"in": fa, "len": fb - fa, "dissolve": d if k else 0})
    return out


def render(path, pieces, fps, out_wav, fade=0):
    """The edit as a WAV, cut on the same frames as the Avid sequence, to listen to before anything is built."""
    import wave
    sr = 48000
    x = decode(path, sr, 2)
    at = lambda f: int(round(f / fps * sr))
    parts = [x[at(p["in"]):at(p["in"] + p["len"])].copy() for p in pieces]
    for k in range(1, len(parts)):
        d = at(pieces[k]["dissolve"])
        if d:
            ramp = np.linspace(0, 1, d, endpoint=False, dtype=np.float32)[:, None]
            i = at(pieces[k]["in"])
            parts[k - 1][-d:] = parts[k - 1][-d:] * (1 - ramp) + x[i - d:i] * ramp
    y = np.concatenate(parts)
    if fade:
        n = min(at(fade), len(y))
        y[-n:] *= np.linspace(1, 0, n, dtype=np.float32)[:, None]
    with wave.open(out_wav, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    return len(y) / sr
