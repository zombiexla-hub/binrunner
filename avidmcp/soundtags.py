"""sound tags (Phase 4, 2026-12-17): is a transcript line spoken, sung or music? Sung lyrics are not bites.

Every line of every transcript speech_search reads (interviews + footage) gets three numbers from a local AudioSet
classifier (AST, MIT/ast-finetuned-audioset-10-10-0.4593): speech, singing (singing / choir / rapping) and music.
Done once per transcript and stored; speech_search then leaves out lines that are sung (`sung` below) unless asked.
Side use: 'music under dialogue' for the music registry.

  sound_tags   stage plan | start (detached, resumable) | status
  tags_for     per-line {"speech", "singing", "music"} for one source, or None.

Output: <speech_index>/<show>/sound/<stem>.json, tied to the transcript's size + hash. Read-only for Avid.
Needs: transformers + torch (the [picture] extra). CLI: python -m avidmcp.soundtags <project> [--only REGEX] [--redo]
"""
import argparse, datetime as dt, hashlib, json, os, re, subprocess, sys, time

from . import config, pull as pullmod, speakers as spk, speech, store

MODEL = "MIT/ast-finetuned-audioset-10-10-0.4593"
SING = ("Singing", "Choir", "Male singing", "Female singing", "Child singing", "Rapping", "Humming", "Yodeling")
SPEAK = ("Speech", "Conversation", "Narration, monologue", "Male speech, man speaking", "Female speech, woman speaking")
MAX_S, MIN_S, BATCH = 10.0, 0.5, 16
VERSION = 1


def sung_at():
    return float(config.setting("speech_sung_at", 0.30))


def sung(tag):
    """A line is sung when (a) singing reaches `speech_sung_at` and is not outweighed by plain speech, or (b) the
    words sit in music with next to no plain speech (rap and pop vocals often score as music, not singing:
    "If it don't fit me, I ain't trying my luck" = singing 0.19, music 0.58, speech 0.09).
    (b) stops at `speech_lyric_speech_below` (0.15; it was 0.3 until 2026-12-18). From there up to 0.3 the three
    numbers do not tell talk over a music bed from a record's own vocals: by ear, dialogue over music scored
    0.24 / 0.02 / 0.57 (speech / singing / music) and a rap intro on a record 0.24 / 0.07 / 0.62. Those lines are
    `over_music`: kept, marked, never left out, because a hidden bite costs more than a lyric in the list."""
    if not tag:
        return False
    if tag["singing"] >= sung_at() and tag["singing"] >= 0.6 * tag["speech"]:
        return True
    return tag["music"] >= _music_at() and tag["speech"] < float(config.setting("speech_lyric_speech_below", 0.15))


def _music_at():
    return float(config.setting("speech_lyric_music_at", 0.5))


def over_music(tag):
    """Words over music that may be talk or a record's vocals: not `sung`, music at the lyric level, little plain speech."""
    return bool(tag) and not sung(tag) and tag["music"] >= _music_at() and tag["speech"] < 0.3


def _sig(path):
    b = open(path, "rb").read()
    return f"{len(b)}:{hashlib.sha1(b).hexdigest()[:16]}"


def _root(show):
    return os.path.join(speech._dir(show), "sound")


def _sources(show):
    """[(stem, kind, transcript path, media)] for everything speech_search reads."""
    idx = speech.load_index(show)["sources"]
    out = []
    tdir = pullmod._transcript_dir(show)
    for iv in sorted(pullmod.load_transcripts(show)):
        d = spk.read(show, iv)
        media = (d or {}).get("listened_to") or (idx.get(iv) or {}).get("key")
        out.append((iv, "interview", os.path.join(tdir, f"{iv}-transcript.timing.jsonl"), media))
    for stem, r in sorted(idx.items()):
        if r.get("kind") != "footage" or r.get("unplayable"):
            continue
        p = os.path.join(speech._dir(show), f"{stem}-transcript.timing.jsonl")
        if os.path.exists(p):
            out.append((stem, "footage", p, r.get("media") or r.get("key")))
    return out


def _path(show, stem):
    return os.path.join(_root(show), stem + ".json")


def plan(project, only=None, redo=False):
    show = speech._show(project)
    jobs = []
    for stem, kind, tp, media in _sources(show):
        if only and not re.search(only, stem, re.I):
            continue
        if not media or not os.path.exists(media):
            continue
        p = _path(show, stem)
        if not redo and os.path.exists(p):
            try:
                d = json.load(open(p))
                if d.get("transcript") == _sig(tp) and d.get("v") == VERSION:
                    continue
            except Exception:
                pass
        jobs.append({"stem": stem, "kind": kind, "transcript": tp, "media": media})
    return {"ok": True, "show": show, "jobs": jobs}


class Tagger:
    def __init__(self):
        import torch
        from transformers import ASTFeatureExtractor, ASTForAudioClassification
        self.torch = torch
        self.dev = "mps" if torch.backends.mps.is_available() else "cpu"
        self.fe = ASTFeatureExtractor.from_pretrained(MODEL)
        self.m = ASTForAudioClassification.from_pretrained(MODEL).to(self.dev).eval()
        lab = {v: k for k, v in self.m.config.id2label.items()}
        self.sing = [lab[x] for x in SING if x in lab]
        self.speak = [lab[x] for x in SPEAK if x in lab]
        self.music = [lab["Music"]]

    def __call__(self, clips):
        out = []
        for i in range(0, len(clips), BATCH):
            f = self.fe(clips[i:i + BATCH], sampling_rate=16000, return_tensors="pt")
            with self.torch.no_grad():
                p = self.torch.sigmoid(self.m(**{k: v.to(self.dev) for k, v in f.items()}).logits).cpu().numpy()
            for row in p:
                out.append({"speech": round(float(row[self.speak].max()), 3), "singing": round(float(row[self.sing].max()), 3),
                            "music": round(float(row[self.music].max()), 3)})
        return out


def tag_source(job, tagger):
    import soundfile as sf
    audio, sr = sf.read(spk._wav(job["media"]), dtype="float32")
    segs = [json.loads(l) for l in open(job["transcript"]) if l.strip()]
    clips, where = [], []
    for i, s in enumerate(segs):
        a, b = float(s["t_start"]), float(s["t_end"])
        if b - a > MAX_S:                                  # long line: its middle 10 s
            m = (a + b) / 2; a, b = m - MAX_S / 2, m + MAX_S / 2
        x = audio[max(0, int(a * sr)):min(len(audio), int(b * sr))]
        if len(x) >= int(MIN_S * sr):
            clips.append(x); where.append(i)
    tags = [None] * len(segs)
    for i, t in zip(where, tagger(clips) if clips else []):
        tags[i] = t
    return segs, tags


def run(project, only=None, redo=False):
    t0 = time.time()
    p = plan(project, only, redo)
    show = p["show"]
    os.makedirs(_root(show), exist_ok=True)
    tagger = Tagger()
    done, failed, n_sung = 0, [], 0
    for k, j in enumerate(p["jobs"], 1):
        try:
            segs, tags = tag_source(j, tagger)
            ns = sum(1 for t in tags if t and sung(t))
            n_sung += ns
            rec = {"source": j["stem"], "kind": j["kind"], "media": j["media"], "model": MODEL, "v": VERSION,
                   "made": dt.datetime.now().isoformat(timespec="seconds"), "transcript": _sig(j["transcript"]), "tags": tags}
            tmp = _path(show, j["stem"]) + ".tmp"
            json.dump(rec, open(tmp, "w"))
            os.replace(tmp, _path(show, j["stem"]))
            done += 1
            if ns or k % 25 == 0:
                print(f"[{k}/{len(p['jobs'])}] {j['stem'][:60]}: {len(segs)} lines, {ns} sung", flush=True)
        except Exception as e:
            failed.append({"source": j["stem"], "error": f"{type(e).__name__}: {str(e)[:200]}"})
            print(f"[{k}/{len(p['jobs'])}] {j['stem'][:60]} FAILED: {str(e)[:160]}", flush=True)
    store.log_run(store.connect(), "sound_tags", show, t0, not failed, f"{done} source(s) tagged, {n_sung} sung line(s), {len(failed)} failed",
                  {"failed": failed})
    print(json.dumps({"done": done, "sung_lines": n_sung, "failed": len(failed), "took_s": round(time.time() - t0, 1)}), flush=True)
    return {"done": done, "failed": failed}


_cache = {}


def tags_for(show, stem, n=None):
    p = _path(show, stem)
    try:
        key = (p, os.stat(p).st_mtime)
    except OSError:
        return None
    if key not in _cache:
        try:
            _cache[key] = json.load(open(p)).get("tags")
        except Exception:
            _cache[key] = None
    t = _cache[key]
    return t if t is not None and (n is None or len(t) == n) else None


def status(project):
    show = speech._show(project)
    src = _sources(show)
    have = [s for s, *_ in src if os.path.exists(_path(show, s))]
    return {"ok": True, "show": show, "sources": len(src), "tagged": len(have)}


def sound_tags(project, stage="plan", only=None, redo=False):
    if stage == "plan":
        p = plan(project, only, redo)
        return {"ok": True, "show": p["show"], "to_tag": len(p["jobs"]), "next": "stage='start' tags them in the background"}
    if stage == "start":
        p = plan(project, only, redo)
        if not p["jobs"]:
            return {"ok": True, "stage": "start", "started": False, "note": "nothing to tag"}
        os.makedirs(spk.LOG_DIR, exist_ok=True)
        log = os.path.join(spk.LOG_DIR, f"soundtags_{p['show']}_{dt.datetime.now():%y%m%d-%H%M}.log")
        cmd = ["nice", "-n", "10", sys.executable, "-m", "avidmcp.soundtags", project] + (["--only", only] if only else []) + (["--redo"] if redo else [])
        subprocess.Popen(cmd, stdout=open(log, "w"), stderr=subprocess.STDOUT, start_new_session=True,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        return {"ok": True, "stage": "start", "started": True, "log": log, "sources": len(p["jobs"])}
    if stage == "status":
        return status(project)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, start, status)"}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("project"); ap.add_argument("--only"); ap.add_argument("--redo", action="store_true")
    a = ap.parse_args()
    run(a.project, a.only, a.redo)
