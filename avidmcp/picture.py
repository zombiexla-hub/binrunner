"""picture index + search (Phase 4, Associate Editor): find a shot by what is IN the picture, in plain words.

  picture_index   every clip with picture in the project's bins (video with or without sound, stills, graphics) is
                  grouped by its original source file, so a master, its transcodes and its consolidated pieces count
                  once. The best local copy is sampled (one frame every `picture_step_s` seconds, at most
                  `picture_max_frames` per source, so an hour-long interview does not flood the index), black and flat
                  frames are dropped, and each frame gets an embedding from a local image-text model. Small
                  thumbnails are kept for contact sheets. Output: <picture_index>/<show>/.
  picture_search  plain words ("a city skyline at night"), words to avoid (not_words), or "more like this frame"
                  (like="<clip name>@<seconds>"). Neighbouring frames of one clip merge into one shot with a start and
                  an end. Below the floor (`picture_floor`) the answer is "nothing found", not the least bad frames.
                  A second check (a SigLIP yes/no model on the top hits, `picture_check_*` settings) decides
                  "found" vs "nothing found"; on nothing found the near misses come back as `closest`.
                  Writes a contact sheet for the editor to look at.

Read-only for Avid: never touches a bin, a project folder or the NAS. The model runs on this machine; its file is
downloaded once. Needs the optional extra:  pip install 'binrunner[picture]'

CLI (runs detached from the MCP tool):  python -m avidmcp.picture <project> [--only REGEX] [--limit N] [--dry]
"""
import argparse, datetime as dt, json, os, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import bible as biblemod, binread, config, mediaindex, paths, project as proj, pull as pullmod, store
from .speech import OWN_BINS, LOG_DIR, _show, _source_key, eval_rate, stem_for
from .transcripts import slug

ROOT = os.path.expanduser(config.setting("picture_index", "~/.binrunner/picture"))
VIDEO_EXT = (".mov", ".mp4", ".m4v", ".mxf", ".mts", ".avi", ".mkv", ".webm", ".mpg", ".mpeg")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".heic", ".webp", ".psd", ".tga")
THUMB_W = 384
EXTRACT_S = 0.04      # seconds per frame grabbed (seek + decode + scale); measured 0.03 on ProRes proxies, 4 workers
EMBED_S = 0.007       # seconds per frame embedded (ViT-B-32, Apple GPU)
NEED = "picture tools need the optional extra: pip install 'binrunner[picture]' (open_clip_torch, pillow)"


def _step():
    return float(config.setting("picture_step_s", 4.0))


def _cap():
    return int(config.setting("picture_max_frames", 150))


def _model():
    return str(config.setting("picture_model", "ViT-B-32")), str(config.setting("picture_weights", "laion2b_s34b_b79k"))


def model_id():
    return "/".join(_model())


def _floor(like=False):
    return float(config.setting("picture_like_floor", 0.80) if like else config.setting("picture_floor", 0.225))


def _dir(show):
    return os.path.join(ROOT, show)


# ───────── which clips, which file ─────────

def group_sources(bins, exclude=None):
    """bins = [(bin path, [bin items])] -> {source key: group}. One group per original source file. Every clip with a
    video track counts, with or without sound; audio-only clips and Binrunner's own bins are left out."""
    pat = exclude if exclude is not None else (config.setting("picture_exclude_bins", "") or "")
    ex = re.compile(pat, re.I) if pat else None
    groups, left_out = {}, {"own_bins": 0, "excluded_bins": 0, "no_picture": 0, "no_media_ref": 0}
    for b, items in bins:
        clips = [i for i in items if i.get("kind") == "clip"]
        if OWN_BINS.search(b):
            left_out["own_bins"] += len(clips); continue
        if ex and ex.search(b):
            left_out["excluded_bins"] += len(clips); continue
        for it in clips:
            if not it.get("video_tracks"):
                left_out["no_picture"] += 1; continue
            key = _source_key(it)
            if not key:
                left_out["no_media_ref"] += 1; continue
            g = groups.setdefault(key, {"key": key, "names": [], "bins": [], "gens": [], "seconds": 0.0})
            if it["name"] not in g["names"]:
                g["names"].append(it["name"])
            if b not in g["bins"]:
                g["bins"].append(b)
            g["gens"].append(it)
            try:
                g["seconds"] = max(g["seconds"], float(it.get("length") or 0) / float(eval_rate(it.get("edit_rate"))))
            except (TypeError, ValueError, ZeroDivisionError):
                pass
    return groups, left_out


def probe(path, cache=None):
    """(has a video stream, seconds). Cached: an Avid MXF pair is one video file and several audio files, and only
    looking inside tells them apart."""
    if cache is not None and path in cache:
        return tuple(cache[path])
    has, secs = False, 0.0
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_type:format=duration",
                            "-of", "json", path], capture_output=True, text=True, timeout=30)
        d = json.loads(r.stdout or "{}")
        has = any(s.get("codec_type") == "video" for s in d.get("streams") or [])
        secs = float((d.get("format") or {}).get("duration") or 0.0)
    except Exception:
        pass
    if cache is not None:
        cache[path] = [has, round(secs, 3)]
    return has, secs


def _local(p):
    return bool(p) and not paths.on_network(p) and not paths.is_denied(p) and paths.exists(p) and os.path.isfile(p)


def pick_media(gens, lk, cache=None):
    """-> (path, 'video' | 'still', seconds) or (None, None, 0). A local video file first (the longest), else a
    still image, else the managed MXF that carries the picture (never one of its audio files)."""
    vids, stills, managed = set(), set(), set()
    for g in gens:
        for m in g.get("media") or []:
            p = m.get("path") or ""
            if m.get("kind") in ("linked", "source_file"):
                if p.lower().endswith(IMAGE_EXT) and _local(p):
                    stills.add(p)
                elif p.lower().endswith(VIDEO_EXT) and _local(p):
                    vids.add(p)
            elif m.get("kind") == "managed" and m.get("media_mob_id"):
                ps = lk.get(mediaindex.umid_key(m["media_mob_id"])) or []
                for p in ([ps] if isinstance(ps, str) else ps):
                    if os.path.exists(p):
                        managed.add(p)
    def longest(group):
        best = None
        for p in sorted(group):
            has, secs = probe(p, cache)
            if has and (best is None or secs > best[1]):
                best = (p, secs)
        return best
    best = longest(vids)
    if best:
        return best[0], "video", best[1]
    if stills:
        return sorted(stills)[0], "still", 0.0
    best = longest(managed)
    if best:
        return best[0], "video", best[1]
    return None, None, 0.0


def sample_times(seconds, step=None, cap=None):
    """Where to take frames: the middle of each `step`-second stretch; a long source is spread over at most `cap`
    frames; anything shorter than one step gives one frame from its middle."""
    step = step or _step(); cap = cap or _cap()
    if seconds <= 0:
        return [0.0], step
    if seconds < step:
        return [round(seconds / 2, 3)], step
    n = int(seconds // step)
    if n > cap:
        step = seconds / cap; n = cap
    return [round(step * (i + 0.5), 3) for i in range(n)], step


def is_blank(gray):
    """A black or flat frame (fade, slate, solid colour): it matches every search a little and tells nothing."""
    g = np.asarray(gray, dtype=np.float32)
    return bool(g.mean() < 12.0 or g.std() < 4.0)


def thumb_name(t):
    return f"{int(round(t * 1000)):08d}.jpg"


def grab(media, t, out, still=False):
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y"] + ([] if still else ["-ss", f"{t:.3f}"]) + \
          ["-i", media, "-an", "-frames:v", "1", "-vf", f"scale={THUMB_W}:-2", "-q:v", "4", out]
    try:
        subprocess.run(cmd, capture_output=True, timeout=120)
    except Exception:
        pass
    return os.path.exists(out) and os.path.getsize(out) > 0


# ───────── the model ─────────

_ENGINE = None


class _Clip:
    def __init__(self):
        try:
            import torch, open_clip
            from PIL import Image
        except ImportError as e:
            raise RuntimeError(f"{NEED} [{e.name} is missing]")
        m, w = _model()
        self.torch, self.Image, self.id = torch, Image, f"{m}/{w}"
        self.dev = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
        self.model, _, self.pre = open_clip.create_model_and_transforms(m, pretrained=w)
        self.model = self.model.to(self.dev).eval()
        self.tok = open_clip.get_tokenizer(m)

    def _norm(self, e):
        return (e / e.norm(dim=-1, keepdim=True)).float().cpu().numpy()

    def images(self, paths_):
        """-> (vectors of the frames kept, indexes kept): blank frames are dropped here."""
        keep, ims = [], []
        for i, p in enumerate(paths_):
            try:
                im = self.Image.open(p).convert("RGB")
            except Exception:
                continue
            if is_blank(np.asarray(im.convert("L").resize((32, 18)))):
                continue
            keep.append(i); ims.append(im)
        out = []
        with self.torch.no_grad():
            for i in range(0, len(ims), 64):
                out.append(self._norm(self.model.encode_image(self.torch.stack([self.pre(x) for x in ims[i:i + 64]]).to(self.dev))))
        return (np.concatenate(out) if out else np.zeros((0, 1), "float32")), keep

    def texts(self, lines):
        with self.torch.no_grad():
            return self._norm(self.model.encode_text(self.tok(list(lines)).to(self.dev)))


def engine():
    global _ENGINE
    if _ENGINE is None or _ENGINE.id != model_id():
        _ENGINE = _Clip()
    return _ENGINE


def text_vectors(lines):
    return engine().texts(lines)


# ───────── index ─────────

def _failed(show):
    p = os.path.join(_dir(show), "failed.json")
    return json.load(open(p)) if os.path.exists(p) else {}


def load_index(show):
    p = os.path.join(_dir(show), "index.json")
    return json.load(open(p)) if os.path.exists(p) else {"show": show, "sources": {}}


def _npz(show, stem):
    return os.path.join(_dir(show), f"{stem}.npz")


def _done(show, stem):
    p = _npz(show, stem)
    if not os.path.exists(p):
        return False
    try:
        with np.load(p) as z:
            return str(z["model"]) == model_id()
    except Exception:
        return False


def plan(project, only=None, retry_failed=False):
    """Scan the project's bins and say what there is to index. Writes index.json; starts nothing."""
    show = _show(project)
    bins = []
    for b in proj.list_bins(project):
        if b["trash"]:
            continue
        try:
            bins.append((b["bin"], binread.read_bin(b["path"], with_media=True).to_dict()["items"]))
        except Exception:                            # one unreadable bin never stops the index
            bins.append((b["bin"], []))
    groups, left_out = group_sources(bins)
    lk = mediaindex.lookup_all()
    out = _dir(show)
    os.makedirs(out, exist_ok=True)
    pc_path = os.path.join(out, "probe.json")
    cache = json.load(open(pc_path)) if os.path.exists(pc_path) else {}
    failed = {} if retry_failed else _failed(show)
    old = load_index(show)["sources"]
    sources, jobs, skipped = {}, [], []
    for key, g in sorted(groups.items()):
        stem = stem_for(g)
        rec = {"key": key, "names": sorted(g["names"])[:8], "bins": sorted(g["bins"]), "seconds": round(g["seconds"], 1)}
        for k in ("media", "kind", "frames", "blank", "step"):
            if k in old.get(stem, {}):
                rec[k] = old[stem][k]
        sources[stem] = rec
        if only and not re.search(only, " ".join(g["names"] + g["bins"] + [key]), re.I):
            continue
        if _done(show, stem):
            continue
        if stem in failed:
            skipped.append({"source": stem, "why": "failed before: " + failed[stem][:120]}); continue
        media, kind, secs = pick_media(g["gens"], lk, cache)
        if not media:
            rec["unplayable"] = "no local copy with picture"
            skipped.append({"source": stem, "why": rec["unplayable"]}); continue
        rec["media"], rec["kind"] = media, kind
        times, step = sample_times(0.0 if kind == "still" else (secs or g["seconds"]))
        jobs.append({"source": stem, "media": media, "kind": kind, "seconds": round(secs, 1), "times": times, "step": round(step, 3),
                     "bins": rec["bins"][:3]})
    json.dump(cache, open(pc_path, "w"))
    tmp = os.path.join(out, "index.json.tmp")
    json.dump({"show": show, "updated": dt.datetime.now().isoformat(timespec="seconds"), "model": model_id(), "sources": sources},
              open(tmp, "w"), indent=1)
    os.replace(tmp, os.path.join(out, "index.json"))
    n_frames = sum(len(j["times"]) for j in jobs)
    by_bin, why = {}, {}
    for j in jobs:
        k = (j["bins"] or ["?"])[0]
        by_bin.setdefault(k, [0, 0])
        by_bin[k][0] += 1; by_bin[k][1] += len(j["times"])
    for s in skipped:
        k = s["why"].split(":")[0]
        why[k] = why.get(k, 0) + 1
    return {"ok": True, "stage": "plan", "show": show, "index": out, "model": model_id(), "sources": len(sources),
            "indexed": sum(1 for s in sources if _done(show, s)), "to_index": len(jobs),
            "stills": sum(1 for j in jobs if j["kind"] == "still"), "frames": n_frames,
            "estimate_min": round(n_frames * (EXTRACT_S + EMBED_S) / 60 + 0.5),
            "by_bin": {k: {"files": v[0], "frames": v[1]} for k, v in sorted(by_bin.items(), key=lambda kv: -kv[1][1])},
            "skipped": why, "left_out": left_out, "jobs": jobs, "skipped_list": skipped}


def _pidfile(show):
    return os.path.join(_dir(show), "run.pid")


def running(show):
    try:
        pid = int(open(_pidfile(show)).read().split()[0])
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError, IndexError):
        return None


def index_one(show, job, eng, pool):
    """Frames -> thumbnails -> embeddings for one source. Returns (frames kept, blank frames dropped)."""
    tdir = os.path.join(_dir(show), job["source"])
    os.makedirs(tdir, exist_ok=True)
    still = job["kind"] == "still"
    outs = [os.path.join(tdir, thumb_name(t)) for t in job["times"]]
    ok = list(pool.map(lambda a: grab(job["media"], a[0], a[1], still), zip(job["times"], outs)))
    got = [(t, o) for t, o, k in zip(job["times"], outs, ok) if k]
    if not got and not still:                        # an imported still: a 10-second clip whose media file is one frame
        o = os.path.join(tdir, thumb_name(0.0))
        if grab(job["media"], 0.0, o, still=True):
            got = [(0.0, o)]
    if not got:
        raise RuntimeError("no frame could be read")
    emb, keep = eng.images([o for _, o in got])
    kept = {i for i in keep}
    for i, (_, o) in enumerate(got):
        if i not in kept:
            os.remove(o)
    np.savez(_npz(show, job["source"]) + ".tmp.npz", emb=emb.astype("float16"), t=np.array([got[i][0] for i in keep], "float32"),
             step=np.float32(job["step"]), model=np.array(eng.id))
    os.replace(_npz(show, job["source"]) + ".tmp.npz", _npz(show, job["source"]))
    return len(keep), len(got) - len(keep)


def run(project, only=None, limit=None, retry_failed=False):
    t0 = time.time()
    p = plan(project, only, retry_failed)
    show, out = p["show"], p["index"]
    if running(show):
        print("already running", flush=True)
        return {"ok": False, "refused": "a picture index run is already going for this show"}
    open(_pidfile(show), "w").write(f"{os.getpid()} {dt.datetime.now().isoformat(timespec='seconds')}")
    jobs = p["jobs"][: (limit or None)]
    done, failed = [], ({} if retry_failed else _failed(show))
    try:
        eng = engine()
        print(f"model {eng.id} on {eng.dev}; {len(jobs)} source(s), {sum(len(j['times']) for j in jobs)} frame(s)", flush=True)
        idx = load_index(show)
        with ThreadPoolExecutor(max_workers=int(config.setting("picture_workers", 4))) as pool:
            for i, j in enumerate(jobs, 1):
                s0 = time.time()
                try:
                    n, blank = index_one(show, j, eng, pool)
                    done.append({"source": j["source"], "frames": n, "blank": blank, "took_s": round(time.time() - s0, 1)})
                    idx["sources"].setdefault(j["source"], {}).update(frames=n, blank=blank, step=j["step"])
                except Exception as e:
                    failed[j["source"]] = f"{type(e).__name__}: {str(e)[:300]}"
                    json.dump(failed, open(os.path.join(out, "failed.json"), "w"), indent=1)
                    print(f"[{i}/{len(jobs)}] {j['source']} FAILED: {str(e)[:160]}", flush=True)
                if i % 25 == 0 or i == len(jobs):
                    print(f"[{i}/{len(jobs)}] {sum(d['frames'] for d in done)} frame(s) kept, {len(failed)} failed, {time.time() - t0:.0f} s", flush=True)
                    json.dump(idx, open(os.path.join(out, "index.json.tmp"), "w"), indent=1)
                    os.replace(os.path.join(out, "index.json.tmp"), os.path.join(out, "index.json"))
    finally:
        try:
            os.remove(_pidfile(show))
        except OSError:
            pass
    rec = {"show": show, "done": len(done), "failed": len(failed), "frames": sum(d["frames"] for d in done),
           "blank_dropped": sum(d["blank"] for d in done), "took_s": round(time.time() - t0, 1)}
    store.log_run(store.connect(), "picture_index", show, t0, True, f"{len(done)} source(s) indexed, {len(failed)} failed so far", {"done": done[:400]})
    print(json.dumps(rec), flush=True)
    return rec


def start(project, only=None, limit=None, retry_failed=False):
    p = plan(project, only, retry_failed)
    show = p["show"]
    brief = {k: v for k, v in p.items() if k not in ("jobs", "skipped_list")}
    if running(show):
        return {**brief, "stage": "start", "started": False, "note": "already running"}
    if not p["jobs"]:
        return {**brief, "stage": "start", "started": False, "note": "nothing to index"}
    try:
        import open_clip, PIL  # noqa: F401  (fail here, in the editor's face, not in a background log)
    except ImportError as e:
        return {**brief, "stage": "start", "started": False, "refused": f"{NEED} [{e.name} is missing]"}
    os.makedirs(LOG_DIR, exist_ok=True)
    log = os.path.join(LOG_DIR, f"picture_index_{show}_{dt.datetime.now():%y%m%d-%H%M}.log")
    cmd = ["nice", "-n", "10", sys.executable, "-m", "avidmcp.picture", project] + (["--only", only] if only else []) + (["--limit", str(limit)] if limit else []) + \
          (["--retry-failed"] if retry_failed else [])
    subprocess.Popen(cmd, stdout=open(log, "w"), stderr=subprocess.STDOUT, start_new_session=True,
                     cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return {**brief, "stage": "start", "started": True, "log": log,
            "stop": f"kill $(cut -d' ' -f1 '{_pidfile(show)}')  (resumable: finished sources are kept)"}


def status(project):
    show = _show(project)
    idx = load_index(show)
    src = idx["sources"]
    have = [s for s in src if _done(show, s)]
    logs = sorted(f for f in (os.listdir(LOG_DIR) if os.path.isdir(LOG_DIR) else []) if f.startswith(f"picture_index_{show}_"))
    tail = open(os.path.join(LOG_DIR, logs[-1])).read().splitlines()[-3:] if logs else []
    return {"ok": True, "stage": "status", "show": show, "model": model_id(), "running_pid": running(show), "updated": idx.get("updated"),
            "sources": len(src), "indexed": len(have), "failed": len(_failed(show)),
            "unplayable": sum(1 for r in src.values() if r.get("unplayable")),
            "waiting": sum(1 for s, r in src.items() if s not in have and not r.get("unplayable")),
            "frames": sum(int(src[s].get("frames") or 0) for s in have),
            "log": (os.path.join(LOG_DIR, logs[-1]) if logs else None), "log_tail": tail}


def picture_index(project, stage="plan", only=None, limit=None, retry_failed=False):
    if stage == "plan":
        p = plan(project, only, retry_failed)
        return {**{k: v for k, v in p.items() if k not in ("jobs", "skipped_list")},
                "next": "stage='start' indexes these in the background (resumable)"}
    if stage == "start":
        return start(project, only, limit, retry_failed)
    if stage == "status":
        return status(project)
    return {"ok": False, "refused": f"unknown stage {stage!r}: plan | start | status"}


# ───────── search ─────────

def load_frames(show):
    """Every indexed frame of the show: (E [n, d] float32, source stem per frame, time per frame, step per stem)."""
    idx = load_index(show)["sources"]
    E, stems, times, steps = [], [], [], {}
    for stem in sorted(idx):
        p = _npz(show, stem)
        if not os.path.exists(p):
            continue
        try:
            with np.load(p) as z:
                if str(z["model"]) != model_id() or not len(z["t"]):
                    continue
                E.append(z["emb"].astype("float32")); times += [float(x) for x in z["t"]]
                stems += [stem] * len(z["t"]); steps[stem] = float(z["step"])
        except Exception:
            continue
    return (np.concatenate(E) if E else np.zeros((0, 1), "float32")), stems, times, steps, idx


def shots(score, stems, times, steps, floor):
    """Frames at or above the floor -> shots: neighbouring frames of one source merge (gap up to 1.6 steps)."""
    by = {}
    for i in np.nonzero(score >= floor)[0]:
        by.setdefault(stems[i], []).append(int(i))
    out = []
    for stem, ii in by.items():
        ii.sort(key=lambda i: times[i])
        gap = 1.6 * steps.get(stem, _step())
        cur = [ii[0]]
        for i in ii[1:] + [None]:
            if i is not None and times[i] - times[cur[-1]] <= gap:
                cur.append(i); continue
            best = max(cur, key=lambda k: score[k])
            half = steps.get(stem, _step()) / 2
            out.append({"source": stem, "t_start": round(max(0.0, times[cur[0]] - half), 2), "t_end": round(times[cur[-1]] + half, 2),
                        "t_best": times[best], "score": round(float(score[best]), 3), "frames": len(cur)})
            if i is not None:
                cur = [i]
    return sorted(out, key=lambda h: -h["score"])


def _like_vector(like, E, stems, times, idx):
    """like = '<clip name>@<seconds>' -> that frame's own vector (the nearest indexed frame of that clip)."""
    name, _, at = like.rpartition("@")
    try:
        at = float(at)
    except ValueError:
        name, at = like, 0.0
    want = name.strip().lower()
    cands = [s for s, r in idx.items() if want == s.lower() or any(want == n.lower() for n in r.get("names", []))] or \
            [s for s, r in idx.items() if any(want in n.lower() for n in r.get("names", []))]
    rows = [i for i, s in enumerate(stems) if s in cands]
    if not rows:
        return None, None
    i = min(rows, key=lambda k: abs(times[k] - at))
    return E[i], i


def sheet(show, hits, title, path):
    """Contact sheet: 4 across, the best frame of each shot, numbered as in the result."""
    from PIL import Image, ImageDraw
    W, H, cols = THUMB_W, 216, 4
    rows = max(1, -(-len(hits) // cols))
    im = Image.new("RGB", (cols * W, 30 + rows * (H + 34)), "black")
    dr = ImageDraw.Draw(im)
    dr.text((8, 8), title[:200], fill="white")
    for n, h in enumerate(hits):
        x, y = (n % cols) * W, 30 + (n // cols) * (H + 34)
        try:
            t = Image.open(h["thumb"]).convert("RGB"); t.thumbnail((W, H))
            im.paste(t, (x + (W - t.width) // 2, y + (H - t.height) // 2))
        except Exception:
            pass
        dr.text((x + 6, y + H + 4), f"{n + 1}. {h['clip'][:46]}", fill="white")
        dr.text((x + 6, y + H + 17), f"   {h['at']}  ({h['t_end'] - h['t_start']:.0f} s)   score {h['score']:.3f}", fill=(170, 170, 170))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im.save(path, quality=85)
    return path


def search(project, query=None, not_words=None, like=None, who=None, where=None, max_hits=24, per_clip=2, write_sheet=True):
    show = _show(project)
    if not (query or "").strip() and not like:
        return {"ok": False, "refused": "empty query: give plain words (query) or a frame (like='<clip name>@<seconds>')"}
    E, stems, times, steps, idx = load_frames(show)
    if not len(stems):
        return {"ok": False, "refused": "no picture index for this show and model yet: run picture_index (stage='start')"}
    try:
        b = biblemod.load(show)
    except Exception:
        b = {}
    self_row = None
    try:
        if like:
            q, self_row = _like_vector(like, E, stems, times, idx)
            if q is None:
                return {"ok": False, "refused": f"no indexed frame for {like!r}: use '<clip name>@<seconds>' with a clip from a result"}
        else:
            q = text_vectors([query.strip()])[0]
        neg = text_vectors([not_words.strip()])[0] if (not_words or "").strip() else None
    except RuntimeError as e:
        return {"ok": False, "refused": str(e)}
    floor = _floor(like=bool(like))
    score = E @ q
    if neg is not None:                              # a frame that fits the unwanted words loses what it has above their floor
        score = score - np.maximum(0.0, E @ neg - _floor())
    if self_row is not None:
        score[self_row] = -1.0
    wre = re.compile(where, re.I) if where else None
    allow = {s for s, r in idx.items()
             if (not wre or any(wre.search(x) for x in r.get("bins", [])))
             and (not who or pullmod._cast_match(who, " ".join(r.get("names", []) + r.get("bins", []) + [r.get("media", ""), r.get("key", "")]), b))}
    if wre or who:
        score = np.where(np.array([s in allow for s in stems]), score, -1.0)
    found = shots(score, stems, times, steps, floor)
    kept, per = [], {}
    for h in found:
        if per.get(h["source"], 0) >= per_clip:
            continue
        per[h["source"]] = per.get(h["source"], 0) + 1
        r = idx[h["source"]]
        kept.append({"clip": sorted(r["names"], key=lambda n: (len(n), n))[0], "source": h["source"], "bins": r["bins"][:3],
                     "t_start": h["t_start"], "t_end": h["t_end"], "at": pullmod._hms(h["t_best"]), "score": h["score"],
                     "like": f"{sorted(r['names'], key=lambda n: (len(n), n))[0]}@{h['t_best']:g}",
                     "thumb": os.path.join(_dir(show), h["source"], thumb_name(h["t_best"]))})
        if len(kept) >= max_hits:
            break
    res = {"ok": True, "show": show, "query": query, "not_words": not_words, "like": like, "who": who, "where": where,
           "model": model_id(), "floor": floor, "total": len(found), "shown": len(kept), "hits": kept,
           "searched": {"sources": len(set(stems)), "frames": len(stems)}}
    waiting = sum(1 for s, r in idx.items() if not _done(show, s) and not r.get("unplayable"))
    off = sum(1 for r in idx.values() if r.get("unplayable"))
    if waiting or off:
        res["not_searched"] = "; ".join(x for x in (f"{waiting} source(s) not indexed yet (picture_index)" if waiting else "",
                                                     f"{off} with no local copy with picture" if off else "") if x)
    if kept and query and not like and str(config.setting("picture_second_check", "on")).lower() not in ("off", "0", "false", "no"):
        second_check(res, query)
        if res.get("nothing_found"):
            if write_sheet and res.get("closest"):
                try:
                    base = os.path.expanduser(config.setting("outputs", "~/Movies/Binrunner Outputs"))
                    title = f'"{query}"   NOTHING FOUND - closest near misses ({res["second_check"]["model"]})'
                    res["sheet"] = sheet(show, res["closest"], title, os.path.join(
                        base, "picture_search", show, f"{slug(query)[:50] or 'search'}_NONE_{dt.datetime.now():%y%m%d-%H%M%S}.jpg"))
                except Exception as e:
                    res["sheet_error"] = f"{type(e).__name__}: {str(e)[:120]}"
            return res
        kept = res["hits"]
    if not kept:
        res["nothing_found"] = True
        res["best_below_floor"] = round(float(score.max()), 3) if len(score) else None
        res["note"] = "No frame reaches the floor. This is the answer 'not in the footage that is indexed', not an error."
        return res
    if write_sheet:
        try:
            base = os.path.expanduser(config.setting("outputs", "~/Movies/Binrunner Outputs"))
            name = slug((query or like or "search"))[:50] or "search"
            title = (f'"{query}"' if query else f"like {like}") + (f"  NOT {not_words}" if not_words else "") + \
                    f"   ({len(kept)} of {len(found)} shot(s), {model_id()}, floor {floor:g})"
            res["sheet"] = sheet(show, kept, title, os.path.join(base, "picture_search", show, f"{name}_{dt.datetime.now():%y%m%d-%H%M%S}.jpg"))
        except Exception as e:
            res["sheet_error"] = f"{type(e).__name__}: {str(e)[:120]}"
    return res


# ---------- second check: is the thing really there? (2026-12-17) ----------
# Stage C showed one score floor on the index model cannot tell "found" from "nothing found" (right frames down to
# 0.195, wrong up to 0.323). A SigLIP model gives each (frame, words) pair its own yes/no probability, not a score
# that only ranks. Run on the top hits only, it decides "found" vs "nothing found"; it never reorders or drops hits.
# On the editor's 23 marked searches (ViT-SO400M-14-SigLIP-384): "nothing found" for church and astronaut (none right) and
# for test / ski slope / scuba (his only keepers there were near misses: bridal shop, beach sand, a swimmer);
# never for the 17 searches with real hits; the same answer for every setting from 0.01 to 0.1.
_CHECK = {}


def _check_cfg():
    return (str(config.setting("picture_check_model", "ViT-SO400M-14-SigLIP-384")),
            str(config.setting("picture_check_weights", "webli")),
            float(config.setting("picture_check_floor", 0.03)),
            int(config.setting("picture_check_first", 8)),
            int(config.setting("picture_check_top", 24)))


def _checker():
    """(model, preprocess, tokenizer, device) loaded once per process, or None when switched off or not installed."""
    name, weights, _, _, _ = _check_cfg()
    if name.lower() in ("", "off", "none"):
        return None
    if name not in _CHECK:
        try:
            import open_clip, torch
            dev = "mps" if torch.backends.mps.is_available() else "cpu"
            m, _, pre = open_clip.create_model_and_transforms(name, pretrained=weights, device=dev)
            m.eval()
            _CHECK[name] = (m, pre, open_clip.get_tokenizer(name), dev)
        except Exception as e:                           # missing extra (transformers) or no network for the first load
            _CHECK[name] = ("error", f"{type(e).__name__}: {str(e)[:160]}")
    v = _CHECK[name]
    return None if v and v[0] == "error" else v


def match_probs(query, thumbs):
    """Probability per thumbnail that it shows `query` (SigLIP sigmoid). None when the check is off/unavailable."""
    ck = _checker()
    if ck is None or not thumbs:
        return None
    import torch
    from PIL import Image
    m, pre, tok, dev = ck
    q = query.strip()
    text = q if q.lower().startswith(("a photo", "a picture", "an image")) else "a photo of " + q
    with torch.no_grad():
        t = m.encode_text(tok([text]).to(dev)); t = t / t.norm(dim=-1, keepdim=True)
        ims = torch.stack([pre(Image.open(p).convert("RGB")) for p in thumbs]).to(dev)
        f = m.encode_image(ims); f = f / f.norm(dim=-1, keepdim=True)
        p = torch.sigmoid(m.logit_scale.exp() * (f @ t[0]) + m.logit_bias)
    return [float(x) for x in p.cpu()]


def second_check(res, query):
    """Annotate a search result in place: each checked hit gets `match`; if none reaches picture_check_floor the
    answer becomes nothing_found, and the hits move to `closest` (near misses, for the editor to judge)."""
    name, _, floor, first, top = _check_cfg()
    hits = res.get("hits") or []
    pool = [h for h in hits[:top] if h.get("thumb") and os.path.exists(h["thumb"])]
    # top `first` hits, then the rest of the top `top` only when nothing passed (found searches stay fast)
    looked = pool[:first]
    probs = match_probs(query, [h["thumb"] for h in looked]) if looked else None
    if probs is not None and max(probs) < floor and len(pool) > first:
        more = match_probs(query, [h["thumb"] for h in pool[first:]])
        if more is not None:
            looked, probs = pool, probs + more
    if probs is None:
        why = (_CHECK.get(name) or ("", "switched off"))[1] if name in _CHECK or name.lower() in ("off", "none", "") else "no thumbnails"
        res["second_check"] = {"ran": False, "why": why if isinstance(why, str) else "unavailable"}
        return res
    for h, p in zip(looked, probs):
        h["match"] = round(p, 4)
    best = max(probs)
    res["second_check"] = {"ran": True, "model": name, "floor": floor, "checked": len(looked), "best": round(best, 4)}
    if best < floor:
        res["closest"] = hits[:8]
        res["hits"], res["shown"] = [], 0
        res["nothing_found"] = True
        res["note"] = (f"Nothing that shows {query!r} (second check: best {best:.3f} < {floor:g}). "
                       "'closest' lists the near misses, not matches.")
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("--only")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--retry-failed", action="store_true")
    a = ap.parse_args()
    if a.dry:
        r = plan(a.project, a.only, a.retry_failed)
        print(json.dumps({k: v for k, v in r.items() if k not in ("jobs", "skipped_list")}, indent=1))
    else:
        run(a.project, a.only, a.limit, a.retry_failed)
