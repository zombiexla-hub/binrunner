"""voice split (Phase 4, 2026-12-17): cut transcript lines that hold BOTH voices into cast / interviewer pieces.

`speakers` labels whole transcript lines (7 to 10 s). A line where the cast member finishes and the interviewer
starts (or crew set-up talk runs into an answer) is 'mixed', and `pull` / `speech_search` could only fall back to a
wording test there, so interviewer and crew words got through (Delia_Interview 00:01:24). Here each mixed line is
listened to again: whisper.cpp gives DTW word times, short voice windows are compared with the interview's two stored
voice prints (cast / other), each word takes the voice it sits in, and the line is cut where the voice changes.

  split      stage plan | start (detached, resumable) | status
  view       (segments, labels) for one interview with every split line replaced by its pieces. Used by pull and
             speech_search; an interview with no split yet is returned unchanged.

Output: added to <speech_index>/<show>/speakers/<Interview>.json as "split": {line index: [pieces]}, tied to the
same transcript signature. Read-only for Avid. Needs what `speakers` and `paper_cut_in` need (sherpa-onnx, whisper.cpp).
CLI:  python -m avidmcp.voicesplit <project> [--only REGEX] [--redo]
"""
import argparse, datetime as dt, json, os, re, subprocess, sys, time

from . import config, pull as pullmod, speakers as spk, store

SWIN, SHOP, SMIN = 1.0, 0.25, 0.5     # seconds: voice windows inside one line (shorter than speakers' 1.5 s)
PAD = 0.3                              # seconds listened to either side of the line
MIN_RUN = 3                            # a voice run shorter than this many words joins its neighbours
VERSION = 1   # bump to re-split everything after a rule change


def word_spans(words, t0, t_end):
    """outclean.words gives each word's END (DTW, seconds in the window). Start = the previous word's end."""
    out, prev = [], 0.0
    for w in words:
        e = float(w["end"])
        out.append({"start": t0 + prev, "end": t0 + e, "text": w["text"]})
        prev = e
    return [w for w in out if w["end"] > w["start"] - 1e-3 and w["start"] < t_end + PAD]


def voice_track(audio, sr, a, b, cast, other, ex):
    """[(centre time, cast-ness)] over [a, b]: cos(window, cast print) - cos(window, other print)."""
    import numpy as np
    out, t = [], a
    while t + SMIN <= b:
        e = min(b, t + SWIN)
        st = ex.create_stream()
        st.accept_waveform(sr, audio[int(t * sr):int(e * sr)])
        st.input_finished()
        v = np.asarray(ex.compute(st), dtype=np.float32)
        v /= np.linalg.norm(v) + 1e-9
        out.append(((t + e) / 2, float(v @ cast - v @ other)))
        if e >= b:
            break
        t += SHOP
    return out


def assign(words, track):
    """Each word -> 'cast' | 'iv' from the voice windows around it; smoothed; short runs absorbed."""
    if not words or not track:
        return []
    vs = []
    for w in words:
        near = [s for c, s in track if w["start"] - 0.25 <= c <= w["end"] + 0.25]
        if not near:
            c0 = (w["start"] + w["end"]) / 2
            near = [min(track, key=lambda x: abs(x[0] - c0))[1]]
        vs.append(sum(near) / len(near))
    sm = [sorted(vs[max(0, i - 1):i + 2])[len(vs[max(0, i - 1):i + 2]) // 2] for i in range(len(vs))]   # median of 3
    lab = ["cast" if x >= 0 else "iv" for x in sm]
    changed = True
    while changed:                                   # absorb runs under MIN_RUN words into the longer neighbour run
        changed = False
        runs = _runs(lab)
        if len(runs) < 2:
            break
        for k, (v, i, j) in enumerate(runs):
            if j - i < MIN_RUN:
                left = runs[k - 1] if k else None
                right = runs[k + 1] if k + 1 < len(runs) else None
                nb = max([r for r in (left, right) if r], key=lambda r: r[2] - r[1])
                for x in range(i, j):
                    lab[x] = nb[0]
                changed = True
                break
    return lab


def _runs(lab):
    out, i = [], 0
    while i < len(lab):
        j = i
        while j < len(lab) and lab[j] == lab[i]:
            j += 1
        out.append((lab[i], i, j))
        i = j
    return out


def pieces(words, lab):
    return [{"t_start": round(words[i]["start"], 3), "t_end": round(words[j - 1]["end"], 3),
             "text": " ".join(w["text"] for w in words[i:j]), "voice": v} for v, i, j in _runs(lab)]


def split_line(media, seg, audio, sr, cast, other, ex, listener):
    a, b = float(seg["t_start"]), float(seg["t_end"])
    t0 = max(0.0, a - PAD)
    _db, ws = listener.window(media, t0, (b + PAD) - t0)
    # a word belongs to this line when its middle is inside it: the padding must not pull in the neighbour's last or
    # first word (Lorna 26:10 "pie." from the line before, 2026-12-17)
    words = [w for w in word_spans(ws, t0, b) if a - 0.05 <= (w["start"] + w["end"]) / 2 <= b + 0.05]
    if len(words) < 2:
        return None
    track = voice_track(audio, sr, max(0.0, a - 0.2), min(len(audio) / sr, b + 0.2), cast, other, ex)
    lab = assign(words, track)
    return pieces(words, lab) if lab else None


def prints_from_shares(segs, shares, audio, sr, ex, per_side=40):
    """Voice prints (cast, other) for a record made before prints were stored: the mean voice of lines the
    speakers run already called all-cast (share >= 0.95) or all-interviewer (share <= 0.05)."""
    import numpy as np
    out = []
    for want in (lambda x: x is not None and x >= 0.95, lambda x: x is not None and x <= 0.05):
        idx = [i for i, x in enumerate(shares) if want(x)]
        step = max(1, len(idx) // per_side)
        E = []
        for i in idx[::step][:per_side]:
            a, b = float(segs[i]["t_start"]), float(segs[i]["t_end"])
            if b - a < 1.0 or int(b * sr) > len(audio):
                continue
            st = ex.create_stream()
            st.accept_waveform(sr, audio[int(a * sr):int(min(b, a + 4.0) * sr)])
            st.input_finished()
            v = np.asarray(ex.compute(st), dtype=np.float32)
            E.append(v / (np.linalg.norm(v) + 1e-9))
        if len(E) < 3:
            return None
        c = np.mean(E, axis=0)
        out.append(c / (np.linalg.norm(c) + 1e-9))
    return out


# ---------- set-up guard: the camera / light / sound talk before the interview starts ----------
SETUP_WORDS = re.compile(r"\b(camera|cameras|lights?|lighting|mic|mics|microphone|hear me|see me|angle|framing|frame|"
                         r"headphones|air ?pods|recording|recorded|rolling|lens|screen|wi-?fi|connection|audio|volume|"
                         r"background|behind you|tilt|pivot|focus|eye level|froze|frozen|zoom|unmute|muted?)\b", re.I)
START_LINE = re.compile(r"(let'?s (just )?(get started|start|begin|dive in|jump in)|first question|tell (me|us) (a little )?"
                        r"(bit )?about (yourself|you)|introduce yourself|(say|state|spell) (and spell )?your (first and last )?name|"
                        r"what'?s your name|get (it )?started|tell(ing)? (me|us) your name|your name,? (and )?where)", re.I)
SETUP_FIRST_S, SETUP_GAP_S, START_WITHIN_S = 60.0, 45.0, 60.0


def setup_end(segs):
    """Seconds where the set-up talk ends (0 = none). Set-up = crew words in the first minute, continuing while the
    next crew-word line is within 45 s; a start line ("let's start easy, what's your name") within a minute after
    moves the end up to it. the pilot show: Delia_Interview (whole call), Priya 35 s, Mari ~2 min, Lena ~1.5 min;
    Vera_Interview_3 (a 'camera' at 4:38 in an answer) has none."""
    hits = [s for s in segs if SETUP_WORDS.search(s.get("text") or "")]
    if not hits or float(hits[0]["t_start"]) > SETUP_FIRST_S:
        return 0.0
    end, n = float(hits[0]["t_end"]), 1
    for s in hits[1:]:
        if float(s["t_start"]) - end > SETUP_GAP_S:
            break
        end, n = max(end, float(s["t_end"])), n + 1
    nxt = next((s for s in segs if float(s["t_start"]) >= end - 10 and START_LINE.search(s.get("text") or "")), None)
    started = nxt is not None and float(nxt["t_start"]) - end <= START_WITHIN_S
    if n < 2 and not started:            # one crew word alone is not set-up ("that light in her eye", Vera_3 0:37)
        return 0.0
    if started:
        return max(end, float(nxt["t_start"]))
    for k, s in enumerate(segs):         # finish the sentence the set-up talk was in ("...move your camera" / "to your right.")
        if float(s["t_end"]) <= end + 0.01 and k + 1 < len(segs):
            nx = segs[k + 1]
            if (float(s["t_end"]) >= end - 0.01 and float(nx["t_start"]) - float(s["t_end"]) < 1.0
                    and not re.search(r"[.?!]['\"]?$", (s.get("text") or "").strip())):
                end = float(nx["t_end"])
    return end


def _rec_path(show, iv):
    return os.path.join(spk._root(show), iv + ".json")


def plan(project, only=None, redo=False):
    show = spk._show(project)
    jobs = []
    for iv in sorted(pullmod.load_transcripts(show)):
        if only and not re.search(only, iv, re.I):
            continue
        d = spk.read(show, iv)
        if not d:
            continue
        mixed = [i for i, l in enumerate(d["labels"]) if l == "mixed"]
        have = d.get("split") or {}
        if not redo and d.get("split_v") == VERSION and all(str(i) in have for i in mixed):
            continue
        if mixed:
            jobs.append({"interview": iv, "mixed": len(mixed), "listen": d["listened_to"]})
    return {"ok": True, "show": show, "jobs": jobs, "lines": sum(j["mixed"] for j in jobs)}


def run(project, only=None, redo=False):
    import numpy as np, soundfile as sf
    from .papercutin import _listener
    t0 = time.time()
    p = plan(project, only, redo)
    show = p["show"]
    ex, _model = spk._extractor()
    listener = _listener(show)
    trs = pullmod.load_transcripts(show)
    done, failed = [], []
    for n, j in enumerate(p["jobs"], 1):
        iv = j["interview"]
        s0 = time.time()
        print(f"[{n}/{len(p['jobs'])}] {iv}: {j['mixed']} mixed line(s)", flush=True)
        try:
            d = spk.read(show, iv)
            audio, sr = sf.read(spk._wav(j["listen"]), dtype="float32")
            segs = trs[iv]
            cents = d["stats"].get("centroids") or {}
            if len(cents) == 2:
                cast, other = (np.asarray(cents[k], dtype=np.float32) for k in ("cast", "other"))
                prints = "stored"
            else:
                pr = prints_from_shares(segs, d["shares"], audio, sr, ex)
                if pr is None:
                    raise RuntimeError("too few all-cast / all-interviewer lines to make voice prints")
                cast, other = pr
                prints = "from labelled lines"
            sep = float(cast @ other)
            split = {} if redo else dict(d.get("split") or {})
            for i, l in enumerate(d["labels"]):
                if l != "mixed" or str(i) in split:
                    continue
                pcs = split_line(j["listen"], segs[i], audio, sr, cast, other, ex, listener)
                split[str(i)] = pcs or []
            raw = json.load(open(_rec_path(show, iv)))
            raw["split"], raw["split_v"], raw["split_made"] = split, VERSION, dt.datetime.now().isoformat(timespec="seconds")
            raw["split_prints"] = {"source": prints, "cast_other_cosine": round(sep, 3)}
            tmp = _rec_path(show, iv) + ".tmp"
            json.dump(raw, open(tmp, "w"))
            os.replace(tmp, _rec_path(show, iv))
            np_ = sum(len(v) for v in split.values())
            done.append({"interview": iv, "lines": len(split), "pieces": np_, "prints": prints, "cast_other_cosine": round(sep, 3),
                         "took_s": round(time.time() - s0, 1)})
            print("    " + json.dumps(done[-1]), flush=True)
        except Exception as e:
            failed.append({"interview": iv, "error": f"{type(e).__name__}: {str(e)[:300]}"})
            print(f"    FAILED: {str(e)[:200]}", flush=True)
    spk._cache.clear()
    store.log_run(store.connect(), "voicesplit", show, t0, not failed, f"{len(done)} interview(s) split, {len(failed)} failed",
                  {"done": done, "failed": failed})
    print(json.dumps({"done": len(done), "failed": len(failed), "took_s": round(time.time() - t0, 1)}), flush=True)
    return {"done": done, "failed": failed}


_vcache = {}


def _on(key):
    return str(config.setting(key, "on")).lower() not in ("off", "0", "false", "no")


def view(show, interview, segs, include_setup=False):
    """(segments, labels): split lines replaced by their pieces ('cast' / 'iv'), and lines inside the set-up talk
    labelled 'setup' (left out like the interviewer unless include_setup). Unsplit or unlabelled: as stored."""
    labels = pullmod.speaker_labels(show, interview, len(segs))
    split = {}
    if labels and _on("speech_voice_split"):
        p = _rec_path(show, interview)
        try:
            key = (p, os.stat(p).st_mtime, len(segs))
            if key not in _vcache:
                _vcache[key] = json.load(open(p)).get("split") or {}
            split = _vcache[key]
        except OSError:
            split = {}
    s2, l2 = [], []
    for i, s in enumerate(segs):
        lab = labels[i] if labels else None
        pcs = split.get(str(i)) if lab == "mixed" else None
        if pcs:
            for pc in pcs:
                s2.append({"t_start": pc["t_start"], "t_end": pc["t_end"], "text": pc["text"], "src_i": i, "split": True})
                l2.append(pc["voice"])
        else:
            s2.append({**s, "src_i": i}); l2.append(lab)
    if not include_setup and _on("speech_setup_guard"):
        cut = setup_end(segs)
        if cut:
            l2 = ["setup" if float(s["t_end"]) <= cut + 0.5 else l for s, l in zip(s2, l2)]
    if not labels and not any(l == "setup" for l in l2):
        return s2, labels
    return s2, l2


def status(project):
    show = spk._show(project)
    rows = []
    for iv in sorted(pullmod.load_transcripts(show)):
        d = spk.read(show, iv)
        if not d:
            continue
        mixed = sum(1 for l in d["labels"] if l == "mixed")
        sp = d.get("split") or {}
        rows.append({"interview": iv, "mixed": mixed, "split": len(sp), "pieces": sum(len(v) for v in sp.values())})
    return {"ok": True, "show": show, "rows": rows, "mixed": sum(r["mixed"] for r in rows), "split": sum(r["split"] for r in rows)}


def voice_split(project, stage="plan", only=None, redo=False):
    if stage == "plan":
        p = plan(project, only, redo)
        return {**{k: v for k, v in p.items() if k != "jobs"}, "interviews": [j["interview"] for j in p["jobs"]],
                "next": "stage='start' splits them in the background"}
    if stage == "start":
        p = plan(project, only, redo)
        if not p["jobs"]:
            return {"ok": True, "stage": "start", "started": False, "note": "nothing to split"}
        os.makedirs(spk.LOG_DIR, exist_ok=True)
        log = os.path.join(spk.LOG_DIR, f"voicesplit_{p['show']}_{dt.datetime.now():%y%m%d-%H%M}.log")
        cmd = ["nice", "-n", "10", sys.executable, "-m", "avidmcp.voicesplit", project] + (["--only", only] if only else []) + (["--redo"] if redo else [])
        subprocess.Popen(cmd, stdout=open(log, "w"), stderr=subprocess.STDOUT, start_new_session=True,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        return {"ok": True, "stage": "start", "started": True, "log": log, "lines": p["lines"]}
    if stage == "status":
        return status(project)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, start, status)"}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("project"); ap.add_argument("--only"); ap.add_argument("--redo", action="store_true")
    a = ap.parse_args()
    run(a.project, a.only, a.redo)
