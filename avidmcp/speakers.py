"""speaker labels (Phase 4): who is talking in an interview, the cast member or the interviewer.

The interviews are recorded calls with both voices on one track, and the transcripts carry no speaker names. For
each transcript segment the audio is cut into short windows, each window gets a voice embedding (a small local
model, sherpa-onnx), and the windows are split into two voices. The voice that talks most is the cast member.
Each segment is then labelled cast / interviewer / mixed (or unknown when it is too short to tell).

  speakers       stage plan (default) | start (detached, resumable) | status
  labels_for     the labels of one interview, for `pull`, `stringout` and `speech_search`: interviewer lines are
                 dropped there. Without labels those tools fall back to the old wording test.

Output: <speech_index>/<show>/speakers/<Interview>.json. Read-only for Avid; never touches a bin or the NAS.
Settings: speaker_embedding_model (path to a sherpa-onnx speaker embedding .onnx; needs `pip install sherpa-onnx
soundfile`). Limits: two voices are assumed (a third voice lands with whichever it sounds closer to); the first
audio stream only.

CLI:  python -m avidmcp.speakers <project> [--only REGEX] [--redo]
"""
import argparse, datetime as dt, hashlib, json, os, re, subprocess, sys, tempfile, time

from . import config, mediaindex, project as proj, pull as pullmod, store, tools
from .transcribe import best_media, _duration
from .transcripts import transcript_tracker, base_name, _config

WIN, HOP, MIN_WIN = 1.5, 0.75, 0.6       # seconds
CAST_AT, IV_AT = 0.7, 0.15                # share of a segment's windows in the cast voice. A transcript segment can
                                          # hold both voices (the cast's last words + the interviewer's reply): it is
                                          # only "iv" when next to none of it is the cast (the pilot show bite 21, 2026-11-22)
WAV_CACHE = os.path.expanduser("~/.binrunner/cache/speakers")
UNSAFE = ("not reliable", "only one voice", "check who")      # flags that keep labels from being used
LOG_DIR = os.path.expanduser("~/.binrunner/logs")
DEFAULT_MODEL = "~/.binrunner/models/speaker/3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx"


def _root(show):
    from . import speech
    return os.path.join(speech.ROOT, show, "speakers")


def _transcript_path(show, interview):
    return os.path.join(pullmod._transcript_dir(show), f"{interview}-transcript.timing.jsonl")


def _sig(path):
    """The labels belong to one exact transcript file: its size + content hash."""
    b = open(path, "rb").read()
    return f"{len(b)}:{hashlib.sha1(b).hexdigest()[:16]}"


def windows(segs):
    """[(segment index, start, end)]: every segment cut into WIN-second windows, HOP apart."""
    out = []
    for i, s in enumerate(segs):
        a, b = float(s["t_start"]), float(s["t_end"])
        if b - a < MIN_WIN:
            continue
        t = a
        while True:
            e = min(b, t + WIN)
            if e - t >= MIN_WIN:
                out.append((i, t, e))
            if e >= b:
                break
            t += HOP
    return out


def two_voices(E, restarts=8, seed=0):
    """Split unit vectors E (n x d) into two voices (spherical 2-means, best of a few starts).
    -> (labels 0/1, centroid cosine: near 1 = the two 'voices' are the same voice)."""
    import numpy as np
    E = E / (np.linalg.norm(E, axis=1, keepdims=True) + 1e-9)
    if len(E) < 2:
        return np.zeros(len(E), dtype=int), 1.0
    rng = np.random.default_rng(seed)
    best = None
    for _ in range(restarts):
        c = E[rng.choice(len(E), 2, replace=False)].copy()
        for _ in range(50):
            lab = np.argmax(E @ c.T, axis=1)
            nc = np.stack([E[lab == k].mean(0) if (lab == k).any() else c[k] for k in (0, 1)])
            nc /= np.linalg.norm(nc, axis=1, keepdims=True) + 1e-9
            if np.allclose(nc, c, atol=1e-5):
                break
            c = nc
        score = float((E @ c.T).max(1).mean())
        if best is None or score > best[0]:
            best = (score, lab.copy(), float(c[0] @ c[1]))
    return best[1], best[2]


def cast_shares(segs, wins, lab):
    """Per segment: the share of its windows in the cast voice (0..1), None when it is too short to tell.
    The voice with the most windows = cast."""
    import numpy as np
    lab = np.asarray(lab)
    cast = int(np.argmax(np.bincount(lab, minlength=2))) if len(lab) else 0
    per = {}
    for (i, _a, _b), l in zip(wins, lab):
        per.setdefault(i, []).append(1.0 if int(l) == cast else 0.0)
    return [round(sum(per[i]) / len(per[i]), 3) if per.get(i) else None for i in range(len(segs))]


def to_labels(shares):
    """'cast' | 'iv' | 'mixed' | None per segment, from the stored shares (so the cut-offs can change without
    listening again)."""
    return [None if x is None else "cast" if x >= CAST_AT else "iv" if x <= IV_AT else "mixed" for x in shares]


def label_segments(segs, wins, lab):
    return to_labels(cast_shares(segs, wins, lab))


def _wav(media):
    """16 kHz mono wav of the first audio stream, cached: reading it out of a 40 GB picture file takes minutes."""
    st = os.stat(media)
    key = hashlib.sha1(f"{media}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:20]
    out = os.path.join(WAV_CACHE, key + ".wav")
    if not os.path.exists(out):
        os.makedirs(WAV_CACHE, exist_ok=True)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", media, "-map", "0:a:0", "-ac", "1", "-ar", "16000",
                        "-c:a", "pcm_s16le", "-f", "wav", out + ".part"], check=True, timeout=3600)
        os.replace(out + ".part", out)
    return out


def _extractor():
    try:
        import sherpa_onnx
    except ImportError:
        raise RuntimeError("speaker labels need sherpa-onnx: pip install sherpa-onnx soundfile")
    model = os.path.expanduser(config.setting("speaker_embedding_model", DEFAULT_MODEL) or DEFAULT_MODEL)
    if not os.path.isfile(model):
        raise RuntimeError(f"speaker embedding model not found: {model} (setting speaker_embedding_model)")
    return sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=model, num_threads=4)), os.path.basename(model)


def label_file(media, segs, ex):
    """media file + its transcript segments -> (labels, stats)."""
    import numpy as np, soundfile as sf
    audio, sr = sf.read(_wav(media), dtype="float32")
    wins = [w for w in windows(segs) if int(w[2] * sr) <= len(audio) + sr]
    E = []
    for _i, a, b in wins:
        st = ex.create_stream()
        st.accept_waveform(sr, audio[int(a * sr):int(b * sr)])
        st.input_finished()
        E.append(np.asarray(ex.compute(st), dtype=np.float32))
    if not E:
        return [None] * len(segs), {"windows": 0, "flags": ["no speech windows"]}
    lab, cos = two_voices(np.stack(E))
    shares = cast_shares(segs, wins, lab)
    labels = to_labels(shares)
    Em = np.stack(E)
    Em = Em / (np.linalg.norm(Em, axis=1, keepdims=True) + 1e-9)
    major = int(np.argmax(np.bincount(lab, minlength=2)))
    cents = {}
    for name, k in (("cast", major), ("other", 1 - major)):
        if (lab == k).any():
            c = Em[lab == k].mean(0)
            cents[name] = [round(float(x), 4) for x in c / (np.linalg.norm(c) + 1e-9)]
    sizes = np.bincount(lab, minlength=2).tolist()
    minority = min(sizes) / max(1, sum(sizes))
    flags = []
    if cos > 0.6:
        flags.append(f"the two voices sound alike ({cos:.2f}): labels are not reliable")
    if minority < 0.02:
        flags.append("only one voice found")
    if minority > 0.4:
        flags.append(f"the second voice talks {minority:.0%} of the time: check who is the cast member")
    return shares, {"windows": len(wins), "voice_cosine": round(cos, 3), "second_voice_share": round(minority, 3),
                    "audio_s": round(len(audio) / sr, 1), "flags": flags, "centroids": cents,
                    "segments": {k: sum(1 for x in labels if x == v) for k, v in (("cast", "cast"), ("interviewer", "iv"), ("mixed", "mixed"), ("unknown", None))}}


def audio_twin(gens, lk, media, dur=_duration):
    """A small audio-only copy of the same recording: the managed A1 file of a full-length transcode, when its
    length matches `media` (within 0.2 s). Reading the audio out of a 40 GB picture file takes minutes; this
    takes seconds. None when there is no such copy."""
    want = dur(media)
    if not want:
        return None
    for g in gens:
        for m in g.get("media") or []:
            if m.get("kind") == "managed" and m.get("media_mob_id"):
                p = lk.get(mediaindex.umid_key(m["media_mob_id"]))
                if p and p != media and os.path.exists(p) and os.path.basename(p).upper().startswith("A01") and abs(dur(p) - want) <= 0.2:
                    return p
    return None


def cast_key(interview):
    """'Ann_Interview_3' and 'AnnInterview' -> 'ann': the interviews of one cast member."""
    return re.split(r"[_ ]?interview", interview, flags=re.I)[0].strip("_ ").lower()


def resolve(show, write=True):
    """The majority voice is the cast member, except in a short set-up call where the interviewer does the
    talking. A file flagged for that is settled by the cast member's OTHER interviews: whichever of its two
    voices matches their cast voice is the cast. A swap flips the stored shares. -> [what was decided]."""
    import numpy as np
    root = _root(show)
    recs = {}
    for f in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        if f.endswith(".json"):
            d = json.load(open(os.path.join(root, f)))
            if d.get("shares") is not None and len((d.get("stats") or {}).get("centroids") or {}) == 2:
                recs[f[:-5]] = d
    out = []
    for iv, d in recs.items():
        flags = d["stats"].get("flags", [])
        if not any("check who" in f for f in flags):
            continue
        sib = [k for k, x in recs.items() if k != iv and cast_key(k) == cast_key(iv) and not any(w in f for f in x["stats"].get("flags", []) for w in UNSAFE)]
        if not sib:
            out.append({"interview": iv, "decided": None, "why": "no other interview of this cast member to compare with"}); continue
        ref = np.mean([recs[k]["stats"]["centroids"]["cast"] for k in sib], axis=0)
        ref /= np.linalg.norm(ref) + 1e-9
        c, o = (float(np.dot(d["stats"]["centroids"][k], ref)) for k in ("cast", "other"))
        if abs(c - o) < 0.1:
            out.append({"interview": iv, "decided": None, "why": f"both voices are about as close to the cast voice ({c:.2f} vs {o:.2f})"}); continue
        keep = [f for f in flags if "check who" not in f]
        if o > c:
            d["shares"] = [None if x is None else round(1.0 - x, 3) for x in d["shares"]]
            d["stats"]["centroids"] = {"cast": d["stats"]["centroids"]["other"], "other": d["stats"]["centroids"]["cast"]}
            d["stats"]["swapped"] = True
            lab = to_labels(d["shares"])
            d["stats"]["segments"] = {k: sum(1 for x in lab if x == v) for k, v in (("cast", "cast"), ("interviewer", "iv"), ("mixed", "mixed"), ("unknown", None))}
            keep.append(f"the interviewer talks more than the cast member here: voices matched to {', '.join(sib[:3])}")
        else:
            keep.append(f"the cast member's voice confirmed against {', '.join(sib[:3])}")
        d["stats"]["flags"] = keep
        d.pop("labels", None)
        if write:
            tmp = os.path.join(root, iv + ".json.tmp")
            json.dump(d, open(tmp, "w"))
            os.replace(tmp, os.path.join(root, iv + ".json"))
        out.append({"interview": iv, "decided": "swapped" if o > c else "confirmed", "cast_voice_match": round(max(c, o), 2), "other": round(min(c, o), 2), "against": sib})
    _cache.clear()
    return out


def _interview_media(name):
    """{interview: (the media its transcript was made from, a small audio-only twin or None)}."""
    tt = transcript_tracker(name)
    cfg = _config(name)
    r = tools.read_bin(name, tt["bin"], kinds=["clip"], with_media=True, limit=10000)
    by = {}
    for it in r.get("items", []):
        by.setdefault(base_name(it["name"], cfg["generation_suffixes"]), []).append(it)
    lk = mediaindex.lookup()
    out = {}
    for iv, gens in by.items():
        m = best_media(gens, lk)
        out[iv] = (m, audio_twin(gens, lk, m) if m else None)
    return out


def _show(project):
    from . import speech
    return speech._show(project)


def plan(project, only=None, redo=False):
    show = _show(project)
    name = os.path.basename(proj.find_project(project).rstrip("/"))
    trs = pullmod.load_transcripts(show)
    try:
        media = _interview_media(show)              # the show's own project: a duplicate project adds bins with look-alike names
    except (LookupError, OSError):
        media = _interview_media(name)
    jobs, done, skipped = [], [], []
    for iv in sorted(trs):
        if only and not re.search(only, iv, re.I):
            continue
        cur = read(show, iv)
        if cur and "shares" in cur and not redo:
            done.append(iv); continue
        m, twin = media.get(iv) or (None, None)
        if not m:
            skipped.append({"interview": iv, "why": "no playable media on local disk"}); continue
        jobs.append({"interview": iv, "media": m, "listen": twin or m, "segments": len(trs[iv])})
    return {"ok": True, "stage": "plan", "show": show, "out": _root(show), "interviews": len(trs), "labelled": len(done),
            "to_label": len(jobs), "skipped": skipped, "jobs": jobs}


def read(show, interview):
    """The stored labels, only if they were made from the transcript as it is now."""
    p = os.path.join(_root(show), interview + ".json")
    tp = _transcript_path(show, interview)
    if not (os.path.exists(p) and os.path.exists(tp)):
        return None
    d = json.load(open(p))
    if d.get("transcript") != _sig(tp):
        return None
    if "shares" in d:
        d["labels"] = to_labels(d["shares"])
    return d


_cache = {}


def labels_for(show, interview):
    """Labels aligned with the interview's transcript segments, or None when there are none (or they are stale,
    or flagged unreliable)."""
    p = os.path.join(_root(show), interview + ".json")
    try:
        key = (p, os.stat(p).st_mtime)
    except OSError:
        return None
    if key not in _cache:
        d = read(show, interview)
        _cache[key] = None if not d or any(w in f for f in d["stats"].get("flags", []) for w in UNSAFE) else d["labels"]
    return _cache[key]


def run(project, only=None, redo=False):
    t0 = time.time()
    p = plan(project, only, redo)
    show = p["show"]
    os.makedirs(p["out"], exist_ok=True)
    ex, model = _extractor()
    trs = pullmod.load_transcripts(show)
    done, failed = [], []
    for i, j in enumerate(p["jobs"], 1):
        s0 = time.time()
        iv = j["interview"]
        print(f"[{i}/{len(p['jobs'])}] {iv} ({j['segments']} segments) <- {os.path.basename(j['listen'])}", flush=True)
        try:
            shares, stats = label_file(j["listen"], trs[iv], ex)
            rec = {"interview": iv, "made": dt.datetime.now().isoformat(timespec="seconds"), "media": j["media"], "listened_to": j["listen"], "model": model,
                   "transcript": _sig(_transcript_path(show, iv)), "stats": stats, "shares": shares}
            tmp = os.path.join(p["out"], iv + ".json.tmp")
            json.dump(rec, open(tmp, "w"))
            os.replace(tmp, os.path.join(p["out"], iv + ".json"))
            done.append({"interview": iv, **stats, "took_s": round(time.time() - s0, 1)})
            print("    " + json.dumps({k: v for k, v in stats.items() if k != "centroids"}), flush=True)
        except Exception as e:
            failed.append({"interview": iv, "error": f"{type(e).__name__}: {str(e)[:300]}"})
            print(f"    FAILED: {str(e)[:200]}", flush=True)
    settled = resolve(show)
    if settled:
        print("settled: " + json.dumps(settled), flush=True)
    for d in done:
        d.pop("centroids", None)
    store.log_run(store.connect(), "speakers", show, t0, not failed, f"{len(done)} interview(s) labelled, {len(failed)} failed", {"done": done, "failed": failed, "settled": settled})
    print(json.dumps({"done": len(done), "failed": len(failed), "took_s": round(time.time() - t0, 1)}), flush=True)
    return {"done": done, "failed": failed}


def status(project):
    show = _show(project)
    trs = pullmod.load_transcripts(show)
    rows = []
    for iv in sorted(trs):
        d = read(show, iv)
        rows.append({"interview": iv, "labelled": bool(d), **({"segments": d["stats"].get("segments"), "voice_cosine": d["stats"].get("voice_cosine"),
                                                                 "second_voice_share": d["stats"].get("second_voice_share"), "flags": d["stats"].get("flags")} if d else {})})
    return {"ok": True, "stage": "status", "show": show, "interviews": len(rows), "labelled": sum(r["labelled"] for r in rows),
            "flagged": [r["interview"] for r in rows if any(w in f for f in (r.get("flags") or []) for w in UNSAFE)],
            "swapped": [r["interview"] for r in rows if any("interviewer talks more" in f for f in (r.get("flags") or []))], "rows": rows}


def speakers(project, stage="plan", only=None, redo=False):
    if stage == "plan":
        p = plan(project, only, redo)
        return {**{k: v for k, v in p.items() if k != "jobs"}, "next": "stage='start' labels them in the background"}
    if stage == "start":
        p = plan(project, only, redo)
        if not p["jobs"]:
            return {**{k: v for k, v in p.items() if k != "jobs"}, "stage": "start", "started": False, "note": "nothing to label"}
        _extractor()                                # fail now, not in the background, if the model is missing
        os.makedirs(LOG_DIR, exist_ok=True)
        log = os.path.join(LOG_DIR, f"speakers_{p['show']}_{dt.datetime.now():%y%m%d-%H%M}.log")
        cmd = ["nice", "-n", "10", sys.executable, "-m", "avidmcp.speakers", project] + (["--only", only] if only else []) + (["--redo"] if redo else [])
        subprocess.Popen(cmd, stdout=open(log, "w"), stderr=subprocess.STDOUT, start_new_session=True,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        return {**{k: v for k, v in p.items() if k != "jobs"}, "stage": "start", "started": True, "log": log}
    if stage == "status":
        return status(project)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, start, status)"}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("project"); ap.add_argument("--only"); ap.add_argument("--redo", action="store_true")
    a = ap.parse_args()
    run(a.project, a.only, a.redo)
