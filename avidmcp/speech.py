"""speech search (Phase 4, Associate Editor): find any spoken line in ALL of a project's footage.

  speech_index   every clip with audio in the project's bins (interviews, b-roll, social, archive ...) is grouped by
                 its ORIGINAL source file, so a master, its transcodes and its consolidated pieces count once. The
                 longest playable copy on local disk is transcribed with the same engine as `transcribe`.
                 Output: <speech_index>/<show>/<stem>-transcript.timing.jsonl + index.json (what each transcript
                 is: clip names, bins, media). Interviews that `transcribe` already did are reused, not redone.
                 stage: plan (default) | start (detached, resumable, nice'd, one file at a time) | status.
  speech_search  query words, "quoted phrases", a|b alternatives (as in `pull`) over interviews + footage: where it
                 was said (clip, bins, time into the clip), the line, and the lines around it. The same line found
                 in two copies of one recording is reported once, also when the two transcripts differ.
                 A word of up to 3 letters finds itself and its own forms: "mom" is not "moment", "cry" finds
                 "crying" and not "crystal"; "cry*" asks for the start of a word. Settings speech_whole_word_max,
                 speech_word_forms. A single word does not match inside a set phrase ("oh my god", "mind your
                 business"): `left_out` counts those lines, a quoted phrase finds them. Setting speech_idioms.

Read-only for Avid: never touches a bin, a project folder or the NAS. Music and SFX bins are skipped (setting
speech_exclude_bins, a regex on the bin path); Binrunner's own bins always are.

CLI (runs detached from the MCP tool):  python -m avidmcp.speech <project> [--only REGEX] [--limit N] [--dry]
"""
import argparse, datetime as dt, hashlib, json, os, re, subprocess, sys, time

from . import bible as biblemod, binread, config, mediaindex, paths, project as proj, pull as pullmod, store
from .transcribe import _duration, _engine
from .transcripts import base_name, slug, _config

ROOT = os.path.expanduser(config.setting("speech_index", "~/.binrunner/speech"))
LOG_DIR = os.path.expanduser("~/.binrunner/logs")
OWN_BINS = re.compile(r"(^|/)(_BINRUNNER|_DUPLICATES|BR |AAF EXPORTS)", re.I)
EXCLUDE_DEFAULT = r"MUSIC|SFX|SOUND ?EFFECTS"
PLAYABLE = (".mov", ".mp4", ".m4v", ".mxf", ".wav", ".aif", ".aiff", ".mp3", ".m4a", ".mts", ".avi", ".mkv", ".webm")
MIN_SECONDS = 2.0
SPEED = 15.0          # audio seconds transcribed per second (measured on the interviews, 2026-11-05)
PER_FILE_S = 8.0      # engine start per file


def _show(project):
    """Index name: the show. A duplicate project (its bible `extends` the show) shares the show's index."""
    name = os.path.basename(proj.find_project(project).rstrip("/"))
    try:
        import yaml
        bp = biblemod.path_for(name)
        parent = (yaml.safe_load(open(bp)) or {}).get("extends") if os.path.exists(bp) else None
    except Exception:
        parent = None
    return parent if parent and not str(parent).startswith("_") else name


def _dir(show):
    return os.path.join(ROOT, show)


def _source_key(item):
    """What a clip was made FROM: its source file when Avid recorded one, else its linked file, else its media."""
    media = item.get("media") or []
    for kind in ("source_file", "linked"):
        for m in media:
            if m.get("kind") == kind and m.get("path"):
                return m["path"]
    for m in media:
        if m.get("kind") == "managed" and m.get("media_mob_id"):
            return "mob:" + mediaindex.umid_key(m["media_mob_id"])
    return None


def group_sources(bins, exclude=None):
    """bins = [(bin path relative to the project, [bin items])] -> {source key: group}. One group per original
    source file; clips without audio, Binrunner's bins and excluded bins (music, SFX) are left out."""
    ex = re.compile(exclude if exclude is not None else (config.setting("speech_exclude_bins", EXCLUDE_DEFAULT) or EXCLUDE_DEFAULT), re.I)
    groups, left_out = {}, {"own_bins": 0, "excluded_bins": 0, "no_audio": 0, "no_media_ref": 0}
    for b, items in bins:
        clips = [i for i in items if i.get("kind") == "clip"]
        if OWN_BINS.search(b):
            left_out["own_bins"] += len(clips); continue
        if ex.search(b):
            left_out["excluded_bins"] += len(clips); continue
        for it in clips:
            if not it.get("audio_tracks"):
                left_out["no_audio"] += 1; continue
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


def eval_rate(er):
    s = str(er or "25")
    if "/" in s:
        a, b = s.split("/")
        return float(a) / float(b)
    return float(s)


def stem_for(group):
    """File stem: readable (the shortest clip name: the master, not 'x.new.01') + a hash of the source key."""
    name = sorted(group["names"], key=lambda n: (len(n), n))[0]
    return (slug(os.path.splitext(name)[0])[:60] or "clip") + "-" + hashlib.sha1(group["key"].encode()).hexdigest()[:8]


def pick_media(gens, lk, dur=None):
    """Longest playable copy on local disk: a file (linked or the source file) first, else the managed A1 MXF."""
    dur = dur if dur is not None else {}
    cands = []
    for g in gens:
        for m in g.get("media") or []:
            p = m.get("path") or ""
            if m.get("kind") in ("linked", "source_file") and p.lower().endswith(PLAYABLE):
                if not paths.on_network(p) and not paths.is_denied(p) and paths.exists(p) and os.path.isfile(p):
                    cands.append((0, p))
            elif m.get("kind") == "managed" and m.get("media_mob_id"):
                p = lk.get(mediaindex.umid_key(m["media_mob_id"]))
                if p and os.path.exists(p) and os.path.basename(p).upper().startswith("A"):
                    cands.append((1, p))
    cands = sorted(set(cands))
    if not cands:
        return None, 0.0
    first = [c for c in cands if c[0] == cands[0][0]]

    def d(p):
        if p not in dur:
            dur[p] = _duration(p)
        return dur[p]
    best = first[0][1] if len(first) == 1 else sorted(first, key=lambda c: -d(c[1]))[0][1]
    return best, d(best)


def _failed(show):
    p = os.path.join(_dir(show), "failed.json")
    return json.load(open(p)) if os.path.exists(p) else {}


def load_index(show):
    p = os.path.join(_dir(show), "index.json")
    return json.load(open(p)) if os.path.exists(p) else {"show": show, "sources": {}}


def plan(project, only=None, retry_failed=False):
    """Scan the project's bins and say what there is to index. Writes index.json (the map from transcript to
    clips and bins); starts nothing."""
    show = _show(project)
    root = proj.find_project(project)
    bins = []
    for b in proj.list_bins(project):
        if b["trash"]:
            continue
        try:
            bins.append((b["bin"], binread.read_bin(b["path"], with_media=True).to_dict()["items"]))
        except Exception as e:                       # one unreadable bin never stops the index
            bins.append((b["bin"], []))
    groups, left_out = group_sources(bins)
    cfg = _config(os.path.basename(root.rstrip("/")))
    interviews = set(pullmod.load_transcripts(show))
    lk = mediaindex.lookup()
    out = _dir(show)
    failed = {} if retry_failed else _failed(show)
    dur, sources, jobs, skipped = {}, {}, [], []
    for key, g in sorted(groups.items()):
        cand = list(g["names"]) + ([os.path.splitext(os.path.basename(key))[0]] if not key.startswith("mob:") else [])
        iv = next((n for n in (base_name(x, cfg["generation_suffixes"]) for x in cand) if n in interviews), None)   # by clip name or file name
        if iv:                                       # `transcribe` already did this one: reuse it
            r = sources.setdefault(iv, {"kind": "interview", "key": key, "names": [], "bins": [], "interview": iv, "seconds": 0.0})
            r["names"] = sorted(set(r["names"]) | set(g["names"]))[:8]
            r["bins"] = sorted(set(r["bins"]) | set(g["bins"]))
            r["seconds"] = max(r["seconds"], round(g["seconds"], 1))
            continue
        stem = stem_for(g)
        rec = {"kind": "footage", "key": key, "names": sorted(g["names"])[:8], "bins": sorted(g["bins"]), "seconds": round(g["seconds"], 1)}
        sources[stem] = rec
        if only and not re.search(only, " ".join(g["names"] + g["bins"] + [key]), re.I):
            continue
        if os.path.exists(os.path.join(out, f"{stem}-transcript.timing.jsonl")):
            continue
        if stem in failed:
            skipped.append({"source": stem, "why": "failed before: " + failed[stem][:120]}); continue
        media, secs = pick_media(g["gens"], lk, dur)
        if not media:
            rec["unplayable"] = "no playable copy on local disk"
            skipped.append({"source": stem, "why": rec["unplayable"]}); continue
        if secs < MIN_SECONDS:
            rec["unplayable"] = "too short"
            skipped.append({"source": stem, "why": f"too short ({secs:.1f} s)"}); continue
        rec["media"] = media
        jobs.append({"source": stem, "media": media, "seconds": round(secs, 1), "bins": rec["bins"][:3]})
    done = sum(1 for s, r in sources.items() if r["kind"] == "footage" and os.path.exists(os.path.join(out, f"{s}-transcript.timing.jsonl")))
    old = load_index(show)["sources"]
    for s, r in sources.items():                     # keep the media a transcript was actually made from
        if "media" not in r and old.get(s, {}).get("media"):
            r["media"] = old[s]["media"]
    if True:
        os.makedirs(out, exist_ok=True)
        tmp = os.path.join(out, "index.json.tmp")
        json.dump({"show": show, "updated": dt.datetime.now().isoformat(timespec="seconds"), "sources": sources}, open(tmp, "w"), indent=1)
        os.replace(tmp, os.path.join(out, "index.json"))
    total = sum(j["seconds"] for j in jobs)
    by_bin = {}
    for j in jobs:
        k = (j["bins"] or ["?"])[0]
        by_bin.setdefault(k, [0, 0.0])
        by_bin[k][0] += 1; by_bin[k][1] += j["seconds"]
    why = {}
    for s in skipped:
        k = s["why"].split(":")[0].split(" (")[0]
        why[k] = why.get(k, 0) + 1
    return {"ok": True, "stage": "plan", "show": show, "index": out,
            "sources": len(sources), "interviews_reused": sum(1 for r in sources.values() if r["kind"] == "interview"),
            "footage_indexed": done, "to_transcribe": len(jobs), "audio_hours": round(total / 3600, 2),
            "estimate_min": round((total / SPEED + PER_FILE_S * len(jobs)) / 60),
            "by_bin": {k: {"files": v[0], "hours": round(v[1] / 3600, 2)} for k, v in sorted(by_bin.items(), key=lambda kv: -kv[1][1])},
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


def run(project, only=None, limit=None):
    t0 = time.time()
    p = plan(project, only)
    show, out = p["show"], p["index"]
    os.makedirs(out, exist_ok=True)
    if running(show):
        print("already running", flush=True)
        return {"ok": False, "refused": "a speech index run is already going for this show"}
    open(_pidfile(show), "w").write(f"{os.getpid()} {dt.datetime.now().isoformat(timespec='seconds')}")
    jobs = sorted(p["jobs"], key=lambda j: -j["seconds"])[: (limit or None)]      # long (story) footage first
    eng = _engine()
    done, failed = [], _failed(show)
    try:
        for i, j in enumerate(jobs, 1):
            s0 = time.time()
            print(f"[{i}/{len(jobs)}] {j['source']} ({j['seconds'] / 60:.1f} min) <- {os.path.basename(j['media'])}", flush=True)
            try:
                jl = eng.transcribe_file(j["media"], out, stem=j["source"], threads=8, log=lambda m: None)
                done.append({"source": j["source"], "seconds": j["seconds"], "segments": sum(1 for _ in open(jl)),
                             "took_s": round(time.time() - s0, 1)})
                md = os.path.join(out, f"{j['source']}-transcript.md")      # the .jsonl is the index; drop the reading copy
                if os.path.exists(md):
                    os.remove(md)
            except Exception as e:
                failed[j["source"]] = f"{type(e).__name__}: {str(e)[:300]}"
                json.dump(failed, open(os.path.join(out, "failed.json"), "w"), indent=1)
                print(f"    FAILED: {str(e)[:200]}", flush=True)
    finally:
        try:
            os.remove(_pidfile(show))
        except OSError:
            pass
    rec = {"show": show, "done": len(done), "failed": len(failed), "audio_s": round(sum(d["seconds"] for d in done), 1),
           "took_s": round(time.time() - t0, 1), "segments": sum(d["segments"] for d in done)}
    store.log_run(store.connect(), "speech_index", show, t0, True, f"{len(done)} file(s) indexed, {len(failed)} failed so far", {"done": done[:400]})
    print(json.dumps(rec), flush=True)
    return rec


def start(project, only=None, limit=None):
    p = plan(project, only)
    show = p["show"]
    if running(show):
        return {**{k: v for k, v in p.items() if k not in ("jobs", "skipped_list")}, "stage": "start", "started": False, "note": "already running"}
    if not p["jobs"]:
        return {**{k: v for k, v in p.items() if k not in ("jobs", "skipped_list")}, "stage": "start", "started": False, "note": "nothing to transcribe"}
    os.makedirs(LOG_DIR, exist_ok=True)
    log = os.path.join(LOG_DIR, f"speech_index_{show}_{dt.datetime.now():%y%m%d-%H%M}.log")
    cmd = ["nice", "-n", "10", sys.executable, "-m", "avidmcp.speech", project] + (["--only", only] if only else []) + (["--limit", str(limit)] if limit else [])
    subprocess.Popen(cmd, stdout=open(log, "w"), stderr=subprocess.STDOUT, start_new_session=True,
                     cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return {**{k: v for k, v in p.items() if k not in ("jobs", "skipped_list")}, "stage": "start", "started": True, "log": log,
            "stop": f"kill $(cut -d' ' -f1 '{_pidfile(show)}')  (resumable: finished files are kept)"}


def status(project):
    show = _show(project)
    idx = load_index(show)
    out = _dir(show)
    foot = {s: r for s, r in idx["sources"].items() if r["kind"] == "footage"}
    have = [s for s in foot if os.path.exists(os.path.join(out, f"{s}-transcript.timing.jsonl"))]
    logs = sorted(f for f in (os.listdir(LOG_DIR) if os.path.isdir(LOG_DIR) else []) if f.startswith(f"speech_index_{show}_"))
    tail = []
    if logs:
        tail = open(os.path.join(LOG_DIR, logs[-1])).read().splitlines()[-3:]
    return {"ok": True, "stage": "status", "show": show, "running_pid": running(show), "updated": idx.get("updated"),
            "interviews": sum(1 for r in idx["sources"].values() if r["kind"] == "interview"),
            "footage_sources": len(foot), "footage_indexed": len(have), "failed": len(_failed(show)),
            "unplayable": sum(1 for s, r in foot.items() if r.get("unplayable")),
            "waiting": sum(1 for s, r in foot.items() if s not in have and not r.get("unplayable")),
            "hours_indexed": round(sum(foot[s]["seconds"] for s in have) / 3600, 2), "log": (os.path.join(LOG_DIR, logs[-1]) if logs else None),
            "log_tail": tail}


def speech_index(project, stage="plan", only=None, limit=None):
    if stage == "plan":
        p = plan(project, only)
        return {**{k: v for k, v in p.items() if k not in ("jobs", "skipped_list")}, "longest": p["jobs"] and
                [{"source": j["source"], "min": round(j["seconds"] / 60, 1)} for j in sorted(p["jobs"], key=lambda j: -j["seconds"])[:8]],
                "next": "stage='start' transcribes these in the background (resumable)"}
    if stage == "start":
        return start(project, only, limit)
    if stage == "status":
        return status(project)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, start, status)"}


# ───────── search ─────────

def _norm(t):
    return re.sub(r"[^a-z0-9 ]+", "", (t or "").lower()).strip()


# Set phrases where the word is not about its subject (the editor's stage C, 2026-12-16): "oh my god" is not about God,
# "mind your business" is not about a business. A single search word does not match inside one; a "quoted phrase"
# is matched as typed, so "oh my god" in quotes still finds them. Setting speech_idioms: off; more patterns
# (regex) in the config.yaml list speech_idioms_extra.
IDIOMS = (
    r"oh,? my god\w*", r"oh,? god\b", r"god ?damn\w*", r"swear to god\b", r"for god['\u2019]?s sake",
    r"mind (?:your|my|her|his|their|our) (?:own )?business",
    r"none of (?:your|my|her|his|their|our|\w+['\u2019]s) (?:damn )?business",
    r"(?:wasn['\u2019]?t|isn['\u2019]?t|ain['\u2019]?t|not) (?:your|my|her|his|their|our) business",
)


def _idioms():
    if pullmod._off(config.setting("speech_idioms", "1")):
        return None
    extra = config.setting("speech_idioms_extra", None) or []
    if isinstance(extra, str):
        extra = [extra]
    return re.compile("|".join(f"(?:{p})" for p in list(IDIOMS) + [str(x) for x in extra]), re.I)


def _texts(text, idiom):
    t = text.lower()
    return t, (idiom.sub(" ", t) if idiom else t)


def _hit(text, alts, idiom=None):
    """pull's match with the short-word rule; a single word is looked for outside the set phrases."""
    t, m = _texts(text, idiom)
    return any(all(re.search(pullmod._term_re(term, True), t if " " in term else m) for term in terms) for terms in alts)


def _score(text, alts, idiom=None):
    t, m = _texts(text, idiom)
    n_alt = sum(all(re.search(pullmod._term_re(term, True), t if " " in term else m) for term in terms) for terms in alts)
    n_hit = sum(len(re.findall(pullmod._term_re(term, True), t if " " in term else m)) for terms in alts for term in terms)
    return n_alt, n_hit


def _runs(segs, alts, window=1, skip=None, idiom=None):
    """Index ranges of matching segments; neighbours merge (gap <= 2 s). A match may be split across two segments."""
    hit = set()
    for i, s in enumerate(segs):
        if skip and skip(i):
            continue
        if _hit(s["text"], alts, idiom):
            hit.add(i)
        elif window:
            nxt = segs[i + 1:i + 1 + window]
            if nxt and _hit(" ".join(x["text"] for x in [s] + nxt), alts, idiom) and not any(_hit(x["text"], alts, idiom) for x in nxt):
                hit.update(range(i, i + 1 + len(nxt)))
    runs = []
    for i in sorted(hit):
        if runs and segs[i]["t_start"] - segs[runs[-1][1]]["t_end"] <= 2.0:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    return runs


def _load(path):
    return [json.loads(l) for l in open(path) if l.strip()]


SAME_TAKE_MIN = 10     # three-word runs a passage needs before a share of them can call it a copy (about 12 words)
SAME_TAKE_SHARE = 0.6
SAME_TAKE_RUNS = 8     # this many three-word runs in common = a copy, however differently the two passages are cut


def _shingles(norm_text):
    w = norm_text.split()
    return {" ".join(w[i:i + 3]) for i in range(len(w) - 2)}


def _same_take(a, b):
    """Two transcriptions of one recording never match word for word and never cut the passage at the same places
    (stage C, 2026-12-16: an interview and its raw call file both came back; one passage started earlier, the other
    ran on longer). The same take = the two share 8 three-word runs, or most of the shorter passage's runs are in
    the longer one. Only a footage hit is ever folded into another hit: two interviews are two recordings, and a
    line said again in the second one is a second take. The folded hit keeps its place in `also_at`."""
    n = len(a & b)
    if n >= SAME_TAKE_RUNS:
        return True
    small = min(len(a), len(b))
    return small >= SAME_TAKE_MIN and n >= SAME_TAKE_SHARE * small


def search(project, query, who=None, where="all", max_hits=40, include_sung=False):
    """where = all | interviews | footage. Sung lines (sound_tags) are left out unless include_sung."""
    show = _show(project)
    alts = pullmod._terms(query)
    if not alts:
        return {"ok": False, "refused": "empty query"}
    try:
        b = biblemod.load(show)
    except Exception:
        b = {}
    idx = load_index(show)["sources"]
    out = _dir(show)
    srcs = []
    if where in ("all", "interviews"):
        for iv, segs in pullmod.load_transcripts(show).items():
            if pullmod._cast_match(who, iv, b):
                meta = idx.get(iv, {})
                srcs.append(("interview", iv, iv, meta.get("bins", []), segs))
    n_wait = n_off = 0
    if where in ("all", "footage"):
        for stem, r in idx.items():
            if r["kind"] != "footage":
                continue
            p = os.path.join(out, f"{stem}-transcript.timing.jsonl")
            if not os.path.exists(p):
                if r.get("unplayable"):
                    n_off += 1
                else:
                    n_wait += 1
                continue
            if who and not pullmod._cast_match(who, " ".join(r["names"] + r["bins"] + [r.get("media", ""), r["key"]]), b):
                continue
            srcs.append(("footage", stem, sorted(r["names"], key=lambda n: (len(n), n))[0], r["bins"], _load(p)))
    hits = []
    idiom = _idioms()
    n_idiom = 0
    n_sung = 0
    from . import soundtags
    tagged = 0
    for kind, sid, clip, bins, segs in srcs:
        labels = None
        if kind == "interview":
            from . import voicesplit              # lines holding both voices -> cast / interviewer pieces (2026-12-17)
            segs, labels = voicesplit.view(show, sid, segs)
        skip = (lambda i, segs=segs, labels=labels: pullmod.is_iv(segs, labels, i)) if kind == "interview" else None
        runs = _runs(segs, alts, skip=skip, idiom=idiom)
        if idiom:
            n_idiom += max(0, len(_runs(segs, alts, skip=skip)) - len(runs))
        n_src = len(pullmod.load_transcripts(show).get(sid, [])) if kind == "interview" else len(segs)
        tags = soundtags.tags_for(show, sid, n_src)
        tagged += tags is not None
        for lo, hi in runs:
            text = " ".join(x["text"] for x in segs[lo:hi + 1])
            lt = [tags[segs[x].get("src_i", x)] for x in range(lo, hi + 1)] if tags else []
            lt = [t for t in lt if t]
            is_sung = bool(lt) and sum(soundtags.sung(t) for t in lt) * 2 >= len(lt)
            if is_sung and not include_sung:
                n_sung += 1
                continue
            is_over = not is_sung and bool(lt) and sum(soundtags.sung(t) or soundtags.over_music(t) for t in lt) * 2 >= len(lt)
            hits.append({"kind": kind, "clip": clip, "source": sid, "bins": bins[:3], "t_start": segs[lo]["t_start"], "t_end": segs[hi]["t_end"],
                         "at": pullmod._hms(segs[lo]["t_start"]), "text": text,
                         "before": segs[lo - 1]["text"] if lo else "", "after": segs[hi + 1]["text"] if hi + 1 < len(segs) else "",
                         "score": _score(text, alts, idiom), **({"sung": True} if is_sung else {}),
                         **({"over_music": True} if is_over else {})})
    # the same line in two copies of one recording (an interview, its raw call file, its audio-only file): once
    hits.sort(key=lambda h: (h["kind"] != "interview", h["clip"], h["t_start"]))
    kept, seen = [], {}
    for h in hits:
        k = _norm(h["text"])
        h["_sh"] = _shingles(k)
        twin = next((x for x in seen.get(k, []) if x["source"] != h["source"] and abs(x["t_start"] - h["t_start"]) <= 3.0), None) if len(k) >= 12 else None
        if not twin and h["kind"] == "footage":
            twin = next((x for x in kept if x["source"] != h["source"] and _same_take(x["_sh"], h["_sh"])), None)
        if twin:
            twin.setdefault("also_in", [])
            if h["clip"] not in twin["also_in"]:
                twin["also_in"].append(h["clip"])
            twin.setdefault("also_at", []).append({"clip": h["clip"], "at": h["at"]})
            continue
        seen.setdefault(k, []).append(h)
        kept.append(h)
    for h in kept:
        h.pop("_sh", None)
    total = len(kept)
    # words over music (talk or a record's vocals, not told apart) come after clean speech with the same terms found
    kept.sort(key=lambda h: (-h["score"][0], bool(h.get("over_music")), -h["score"][1], h["kind"] != "interview", h["clip"], h["t_start"]))
    kept = kept[:max_hits]
    for h in kept:
        h.pop("score", None)
    res = {"ok": True, "show": show, "query": query, "who": who, "where": where, "total": total, "shown": len(kept), "hits": kept,
           "searched": {"interviews": sum(1 for s in srcs if s[0] == "interview"), "footage": sum(1 for s in srcs if s[0] == "footage")}}
    if n_idiom:
        res["left_out"] = (f"{n_idiom} line(s) where the word is only part of a set phrase (\"oh my god\", \"mind your business\"); "
                           "put the phrase in quotes to find them")
    if n_sung:
        res["left_out_sung"] = f"{n_sung} sung line(s) (lyrics, not speech); include_sung=True shows them"
    n_over = sum(1 for h in kept if h.get("over_music"))
    if n_over:
        res["over_music"] = (f"{n_over} hit(s) are words over music (talk or a record's vocals, not told apart): "
                             "marked over_music and listed after clean speech")
    if not tagged:
        res["sound_tags"] = "none yet: sung lyrics are not told apart (run sound_tags)"
    if where != "interviews" and (n_wait or n_off):
        res["not_searched"] = "; ".join(x for x in (
            f"{n_wait} footage source(s) not indexed yet (speech_index)" if n_wait else "",
            f"{n_off} with no playable copy on local disk" if n_off else "") if x)
    if where != "interviews" and not idx:
        res["not_searched"] = "no footage index yet: run speech_index"
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("--only")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    if a.dry:
        r = plan(a.project, a.only)
        print(json.dumps({k: v for k, v in r.items() if k not in ("jobs", "skipped_list")}, indent=1))
    else:
        run(a.project, a.only, a.limit)
