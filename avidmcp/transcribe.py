"""transcribe (Night AE, class R1/Prep): every interview the transcript tracker says is missing or late gets
transcribed overnight with Marker Studio's own engine (whisper.cpp large-v3-turbo + VAD, ms_filemode), straight
from the media drive. Output = Marker Studio's normal pair, named after the INTERVIEW (not the media file):
    ~/Movies/Marker Studio/<project>/<Interview>-transcript.md + .timing.jsonl
so transcript_tracker sees it the next morning and `pull` can search it.

Never touches Avid, a bin or the NAS. One interview at a time, nice'd; resumable (an interview whose
.timing.jsonl exists is skipped); a failure on one interview never stops the rest. Receipt in the store.

CLI (runs detached from the MCP tool):  python -m avidmcp.transcribe <project> [--only REGEX] [--dry]
"""
import argparse, datetime as dt, importlib.util, json, os, re, subprocess, sys, time

from . import config, mediaindex, paths, project as proj, store, tools

SUP = os.environ.get("MS_SUPPORT", "/Library/Application Support/Marker Studio")
OUT_ROOT = os.path.expanduser(config.setting("transcripts", "~/Movies/Binrunner Transcripts"))
LOG_DIR = os.path.expanduser("~/.binrunner/logs")


def _engine():
    """Marker Studio's file-mode engine when it is installed, else stock whisper.cpp (`whisper-cli`)."""
    ms = os.path.join(SUP, "ms_filemode.py")
    if os.path.isfile(ms):
        spec = importlib.util.spec_from_file_location("ms_filemode", ms)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    return WhisperCpp()


class WhisperCpp:
    """whisper.cpp fallback. Settings: whisper_cli (default `whisper-cli` on PATH), whisper_model (path to a
    ggml model, required), whisper_language (default auto). Writes the same pair Binrunner reads:
    <stem>-transcript.timing.jsonl ({t_start, t_end, text} per segment) and <stem>-transcript.md."""

    def __init__(self, cli=None, model=None, language=None):
        self.cli = cli or config.setting("whisper_cli", "whisper-cli")
        self.model = os.path.expanduser(model or config.setting("whisper_model", "") or "")
        self.language = language or config.setting("whisper_language", "auto")

    def transcribe_file(self, media, outdir, stem, threads=8, log=print):
        import shutil as _sh
        if not self.model or not os.path.isfile(self.model):
            raise RuntimeError("no transcription engine: install whisper.cpp and set whisper_model "
                               "(path to a ggml model) in ~/.binrunner/config.yaml")
        if not _sh.which(self.cli) and not os.path.isfile(self.cli):
            raise RuntimeError(f"whisper.cpp CLI not found: {self.cli!r} (setting whisper_cli)")
        import tempfile as _tf
        with _tf.TemporaryDirectory(prefix="br-whisper-") as td:
            wav = os.path.join(td, "a.wav")
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", media, "-map", "0:a:0", "-ac", "1",
                            "-ar", "16000", "-c:a", "pcm_s16le", wav], check=True, timeout=6 * 3600)
            base = os.path.join(td, "out")
            log("whisper.cpp: " + os.path.basename(media))
            subprocess.run([self.cli, "-m", self.model, "-f", wav, "-t", str(threads), "-l", self.language,
                            "-oj", "-of", base], check=True, capture_output=True, timeout=12 * 3600)
            return write_pair(json.load(open(base + ".json")), outdir, stem)


def write_pair(whisper_json, outdir, stem):
    """whisper.cpp -oj output -> <stem>-transcript.timing.jsonl + .md. Returns the .jsonl path."""
    os.makedirs(outdir, exist_ok=True)
    segs = []
    for t in whisper_json.get("transcription", []):
        text = (t.get("text") or "").strip()
        off = t.get("offsets") or {}
        if text and "from" in off and "to" in off:
            segs.append({"t_start": round(off["from"] / 1000, 3), "t_end": round(off["to"] / 1000, 3), "text": text})
    jl = os.path.join(outdir, f"{stem}-transcript.timing.jsonl")
    with open(jl + ".tmp", "w") as f:
        for sg in segs:
            f.write(json.dumps(sg) + "\n")
    os.replace(jl + ".tmp", jl)
    with open(os.path.join(outdir, f"{stem}-transcript.md"), "w") as f:
        f.write(f"# {stem}\n\n")
        for sg in segs:
            m, sec = divmod(int(sg["t_start"]), 60)
            f.write(f"[{m // 60:02d}:{m % 60:02d}:{sec:02d}] {sg['text']}\n")
    return jl


def _duration(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p],
                       capture_output=True, text=True, timeout=60)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def best_media(gens, lk):
    """Longest playable file among an interview's generations: linked master first (full length, original
    audio), else the managed MXF audio track A1."""
    cands = []
    for g in gens:
        for m in g.get("media") or []:
            if m.get("kind") == "linked" and m.get("path") and paths.exists(m["path"]) and not paths.on_network(m["path"]):
                cands.append((0, m["path"]))
            elif m.get("kind") == "managed" and m.get("media_mob_id"):
                p = lk.get(mediaindex.umid_key(m["media_mob_id"]))
                if p and os.path.exists(p) and os.path.basename(p).upper().startswith("A"):
                    cands.append((1, p))
    if not cands:
        return None
    best = sorted(cands, key=lambda c: (c[0], -_duration(c[1])))[0][1]
    return best


def plan(project, only=None):
    from .transcripts import transcript_tracker, base_name, _config
    name = os.path.basename(proj.find_project(project))
    tt = transcript_tracker(name)
    cfg = _config(name)
    want = [r for r in tt["interviews"] if r["status"] in ("missing", "late")
            and (not only or re.search(only, r["interview"], re.I))]
    r = tools.read_bin(name, tt["bin"], kinds=["clip"], with_media=True, limit=10000)
    by = {}
    for it in r.get("items", []):
        by.setdefault(base_name(it["name"], cfg["generation_suffixes"]), []).append(it)
    lk = mediaindex.lookup()
    outdir = os.path.join(OUT_ROOT, name)
    jobs, skipped = [], []
    for row in want:
        stem = row["interview"]
        if os.path.exists(os.path.join(outdir, f"{stem}-transcript.timing.jsonl")):
            skipped.append({"interview": stem, "why": "already transcribed"}); continue
        media = best_media(by.get(stem, []), lk)
        if not media:
            skipped.append({"interview": stem, "why": "no playable media on local disk"}); continue
        secs = round(_duration(media), 1)
        job = {"interview": stem, "media": media, "seconds": secs}
        expect = (row.get("length_frames") or 0) / 25.0
        if expect and secs < 0.8 * expect:   # e.g. only a partial transcode survives: say so, still transcribe it
            job["warning"] = f"media is {secs / 60:.1f} min but the clip is {expect / 60:.1f} min: transcript will be partial"
        jobs.append(job)
    total = sum(j["seconds"] for j in jobs)
    return {"project": name, "outdir": outdir, "jobs": jobs, "skipped": skipped,
            "audio_hours": round(total / 3600, 2), "estimate_min": round(total / 15 / 60 + 0.5 * len(jobs), 0)}


def run(project, only=None):
    t0 = time.time()
    p = plan(project, only)
    os.makedirs(p["outdir"], exist_ok=True)
    eng = _engine()
    done, failed = [], []
    for i, j in enumerate(p["jobs"], 1):
        s0 = time.time()
        print(f"[{i}/{len(p['jobs'])}] {j['interview']} ({j['seconds'] / 60:.0f} min) <- {os.path.basename(j['media'])}", flush=True)
        try:
            jl = eng.transcribe_file(j["media"], p["outdir"], stem=j["interview"], threads=8,
                                     log=lambda m: print("    " + m, flush=True))
            segs = sum(1 for _ in open(jl))
            done.append({**j, "segments": segs, "took_s": round(time.time() - s0, 1)})
        except Exception as e:
            failed.append({**j, "error": f"{type(e).__name__}: {str(e)[:300]}"})
            print(f"    FAILED: {e}", flush=True)
    rec = {"project": p["project"], "outdir": p["outdir"], "done": done, "failed": failed, "skipped": p["skipped"],
           "seconds": round(time.time() - t0, 1)}
    store.log_run(store.connect(), "transcribe", p["project"], t0, not failed,
                  f"{len(done)} interview(s) transcribed, {len(failed)} failed, {len(p['skipped'])} skipped", rec)
    print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in rec.items()}), flush=True)
    return rec


def start(project, only=None):
    """Launch `run` detached (survives the MCP call); returns the plan + log path."""
    p = plan(project, only)
    if not p["jobs"]:
        return {**p, "started": False, "note": "nothing to transcribe"}
    os.makedirs(LOG_DIR, exist_ok=True)
    log = os.path.join(LOG_DIR, f"transcribe_{p['project']}_{dt.datetime.now():%y%m%d-%H%M}.log")
    cmd = ["nice", "-n", "10", sys.executable, "-m", "avidmcp.transcribe", p["project"]] + (["--only", only] if only else [])
    subprocess.Popen(cmd, stdout=open(log, "w"), stderr=subprocess.STDOUT, start_new_session=True,
                     cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return {**p, "started": True, "log": log}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("--only")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    print(json.dumps(plan(a.project, a.only), indent=1) if a.dry else run(a.project, a.only) and "")
