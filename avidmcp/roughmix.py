"""rough_mix: set clip gain across a cut, so it plays at listening levels before the real mix.

levels maps tracks to a level: {"A1-A2": -5, "A3-A4": -15} sets every clip on them to that gain in dB; "-24 LUFS" measures
each clip (the part the cut plays) and brings it to that loudness; "off" leaves the track out, for a version without music
or a clean-dialogue version. A track is named by number (A3, A1-A4) or by its name in Avid ("MUSIC" fits MUSIC 1, MUSIC 2 and
MUSIC OPTIONS 1). Works on one sequence, several, or all of a bin.

  stage="plan"   every clip with its new gain, in ~/.binrunner/reports/<project>/roughmix_<stamp>/
  stage="build"  apply=true, Avid closed: mixed copies in a NEW bin `_BINRUNNER/BR <label> <YYMMDD>[.n]` of a duplicate (label: MIX, or your own).
Only clip gain is set and "off" tracks emptied; edits, pan and automation stay as they are, and the source sequences are not changed."""
from __future__ import annotations
import datetime as dt, json, math, os, re, shutil, subprocess, tempfile, time

import avb

from . import avbfx, binread, cutwalk, guard, mediaindex, newbin, papercut, paths, project as proj, seqbuild, store
from .mobid import norm_id

TOOL = "rough_mix"
LOW, HIGH = -60.0, avbfx.TOP_DB  # the clip gain a bin can hold
AUTO = (-30.0, avbfx.TOP_DB)           # a measured clip is never pushed further than this


def tracks_of(spec):
    """'A3', 'A1-A4', 'A1,A3' -> track numbers."""
    out = set()
    for part in str(spec).replace(" ", "").upper().split(","):
        m = re.fullmatch(r"A(\d+)(?:-A?(\d+))?", part)
        if not m or int(m[2] or m[1]) < int(m[1]) or int(m[1]) < 1:
            raise ValueError(f"{spec!r} is not a sound track: write A1, A1-A4 or A1,A3")
        out |= set(range(int(m[1]), int(m[2] or m[1]) + 1))
    return out


def read_levels(levels):
    """{track number or track name: ("db" | "lufs" | "off", value)}."""
    out = {}
    if not isinstance(levels, dict) or not levels:
        raise ValueError('levels is needed, such as {"A1-A2": -5, "A3-A4": "-24 LUFS"}')
    for spec, v in levels.items():
        m = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*(DB|LUFS)?", str(v).strip().upper())
        off = v is False or str(v).strip().upper() == "OFF"                # YAML and some clients turn off into false
        if not m and not off:
            raise ValueError(f"{v!r} is not a level: give dB (-12), loudness ('-24 LUFS') or 'off'")
        kind, val = ("off", 0.0) if off else ("lufs" if m[2] == "LUFS" else "db", float(m[1]))
        if kind == "db" and not LOW <= val <= HIGH or kind == "lufs" and not -50 <= val <= -5:
            raise ValueError(f"{v!r} is out of range")
        named = re.fullmatch(r"(?![AV]\d)[A-Z][\w &/+-]*", str(spec).strip().upper())
        for t in [named[0]] if named else tracks_of(spec):
            if t in out:
                raise ValueError(f"{t if named else f'A{t}'} is named twice in levels")
            out[t] = (kind, val)
    return out


def resolve(want, names):
    """{track number: level} for one sequence; names = {track number: its name in Avid}. A name fits whole words from the start."""
    out = {k: v for k, v in want.items() if isinstance(k, int)}
    for k, v in want.items():
        if isinstance(k, int):
            continue
        fits = [n for n, nm in names.items() if re.match(re.escape(k) + r"(?!\w)", nm.strip().upper())]
        if not fits:
            raise ValueError(f"no sound track is called {k!r}; it has {', '.join(sorted({n for n in names.values() if n})) or 'no named tracks'}")
        for n in fits:
            if n in out:
                raise ValueError(f"A{n} ({names[n]}) is named twice in levels")
            out[n] = v
    return out


def loudness(path, start, seconds, channel=None):
    """Integrated loudness in LUFS of a stretch of a file, None when it is silent or too short to tell."""
    pick = ["-af", (f"pan=mono|c0=c{channel}," if channel is not None else "") + "ebur128=framelog=quiet"]
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-ss", f"{start:.3f}", "-t", f"{max(seconds, 0.5):.3f}", "-i", path, "-vn", *pick, "-f", "null", "-"],
                       capture_output=True, text=True)
    m = re.findall(r"I:\s+(-?\d+(?:\.\d+)?|-inf) LUFS", r.stderr)
    if r.returncode or not m or m[-1] == "-inf" or float(m[-1]) <= -69:
        return None
    return float(m[-1])


def _channels(path, cache={}):
    if path not in cache:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels", "-of", "csv=p=0", path], capture_output=True, text=True)
        cache[path] = int(r.stdout.strip() or 0)
    return cache[path]


def _sound_file(mob, track, raw, lk):
    """(file, channel) that a clip's sound track plays from."""
    for m in binread._media_for(mob, raw):
        if m.kind == "linked" and m.path and not paths.on_network(m.path) and os.path.isfile(m.path):
            n = _channels(m.path)
            return (m.path, track - 1 if 1 < n and track <= n else None) if n else (None, None)
    for t in mob.tracks:                                       # Avid's own media: one file per track
        if t.media_kind == "sound" and t.index == track:
            for sc in binread._source_clips(t.component):
                p = lk.get(mediaindex.umid_key(str(sc.mob_id)))
                p = p if isinstance(p, str) else next(iter(p or []), None)
                if p and os.path.exists(p):
                    return p, None
    return None, None


def survey(bin_path, mob_id, want, fps):
    """What each named track's clips get: [{"track", "at", "len", "clip", "was", "db", "why"}]; db None = left alone."""
    work, out, lk = tempfile.mkdtemp(prefix="binrunner-"), [], None
    try:
        with avb.open(shutil.copy2(bin_path, os.path.join(work, "s.avb"))) as f:
            raw = {str(i.mob.mob_id): i.mob for i in f.content.items}
            seq = next(m for k, m in raw.items() if norm_id(k) == norm_id(mob_id))
            for t in seq.tracks:
                if t.media_kind != "sound" or t.index not in want:
                    continue
                kind, val = want[t.index]
                for pos, ln, seg in seqbuild.parts(t):
                    sc = seqbuild.clip_of(seg)
                    mob = raw.get(str(sc.mob_id)) if sc is not None else None
                    row = {"track": f"A{t.index}", "at": pos, "len": ln, "clip": mob.name if mob is not None else "",
                           "was": avbfx.to_db(seg.level) if type(seg).__name__ == "PanVolumeEffect" and seg.level_set else 0.0, "db": None}
                    out.append(row)
                    if kind == "off":
                        row["off"] = True
                    elif type(seg).__name__ == "PanVolumeEffect" and (seg.property_data.get("param_list") or seg.property_data.get("keyframes")):
                        row["why"] = "has volume automation: left alone"
                    elif kind == "db":
                        row["db"] = val
                    elif mob is None:
                        row["why"] = "its clip is not in this bin: not measured"
                    else:
                        lk = mediaindex.lookup() if lk is None else lk
                        path, ch = _sound_file(mob, int(sc.track_id), raw, lk)
                        lufs = loudness(path, int(sc.start_time) / fps, ln / fps, ch) if path else None
                        if lufs is None:
                            row["why"] = "silent" if path else "its media is not on this Mac: not measured"
                        else:
                            row["lufs"] = lufs
    finally:
        shutil.rmtree(work, ignore_errors=True)
    pairs = {}
    for row in out:                                            # left and right of one clip move together, or the stereo picture tilts
        if "lufs" in row:
            pairs.setdefault((row["at"], row["len"], row["clip"], want[int(row["track"][1:])]), []).append(row)
    for (*_, (_kind, val)), rows in pairs.items():
        lufs = round(10 * math.log10(sum(10 ** (r["lufs"] / 10) for r in rows) / len(rows)), 1)
        for r in rows:
            r["lufs"], r["db"] = lufs, round(min(max(val - lufs, AUTO[0]), AUTO[1]), 1)
            if abs(val - lufs - r["db"]) > 0.1:
                r["short_by"] = round(val - lufs - r["db"], 1)              # dB it still misses the target by
    return out


def plan(project, levels, sequence=None, bin=None, label=None):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    try:
        want = read_levels(levels)
        label = str(label or "MIX").strip().upper()
        if not re.fullmatch(r"[A-Z0-9-]{1,20}", label):
            raise ValueError("label may hold letters, digits and - (it goes into the copies' names)")
    except ValueError as e:
        return {"ok": False, "stage": "plan", "refused": str(e)}
    names = [sequence] if isinstance(sequence, str) else list(sequence or [])
    if names:
        found = [seqbuild.find_sequence(root, n, bin) for n in names]
    elif bin:
        p = proj.resolve_bin(root, bin)
        found = [(p, i) for i in binread.read_bin(p, with_media=False).to_dict()["items"] if i["kind"] == "sequence"]
    else:
        return {"ok": False, "stage": "plan", "refused": "name the sequence (or several), or a bin to mix every sequence in it"}
    jobs, seen = [], set()
    for src, it in found:
        if it["mob_id"] in seen:
            continue
        seen.add(it["mob_id"])
        try:
            mine = want if all(isinstance(k, int) for k in want) else resolve(
                want, {int(k[1:]): v["name"] for k, v in cutwalk.track_info(src, it["mob_id"]).items() if k[0] == "A"})
        except ValueError as e:
            return {"ok": False, "stage": "plan", "refused": f"{it['name']}: {e}"}
        clips = survey(src, it["mob_id"], mine, seqbuild.exact_rate(it["edit_rate"]))
        jobs.append({"source_bin": os.path.relpath(src, root), "sequence": it["name"], "mob_id": it["mob_id"], "frames": it["length"],
                     "tracks": sorted(mine), "off": sorted(k for k, v in mine.items() if v[0] == "off"), "clips": clips})
    if not any(c["db"] is not None or c.get("off") for j in jobs for c in j["clips"]):
        return {"ok": False, "stage": "plan", "refused": "no clip on those tracks can be set", "why": sorted({c["why"] for j in jobs for c in j["clips"] if c.get("why")})}
    out = os.path.join(newbin.REPORT_DIR, pname, "roughmix_" + dt.datetime.now().strftime("%y%m%d_%H%M%S_%f")[:20])
    os.makedirs(out)
    json.dump({"when": dt.datetime.now().isoformat(timespec="seconds"), "label": label, "levels": {f"A{k}" if isinstance(k, int) else k: v for k, v in want.items()}, "jobs": jobs},
              open(os.path.join(out, "run.json"), "w"), indent=1)
    n = sum(1 for j in jobs for c in j["clips"] if c["db"] is not None)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"plan: {len(jobs)} sequences, {n} clips", {"run": out})
    short = sum(1 for j in jobs for c in j["clips"] if c.get("short_by"))
    gone = sum(1 for j in jobs for c in j["clips"] if c.get("off"))
    silent = [j["sequence"] for j in jobs if j["off"] and not sounding(root, j)]
    return {"ok": True, "stage": "plan", "run": out, "sequences": len(jobs), "clips": n, "off_target": short, "clips_left_out": gone,
            **({"silent": silent, "warning": f"{len(silent)} sequences have no sound left: {', '.join(silent[:5])}"} if silent else {}),
            **({"note": f"{short} clips are too quiet or too loud for clip gain ({AUTO[0]:g} to +{AUTO[1]:g} dB) to reach the loudness: see short_by"} if short else {}),
            "detail": [{"sequence": j["sequence"], "set": sum(1 for c in j["clips"] if c["db"] is not None), "left_out": [f"A{t}" for t in j["off"]],
                        "clips": j["clips"][:25], "left_alone": [c for c in j["clips"] if c["db"] is None and not c.get("off")][:10]} for j in jobs[:20]],
            "next": "stage='build' with apply=true (Avid closed) writes mixed copies in a new bin"}


def sounding(root, j):
    """Does the cut still play a sound once its "off" tracks are gone?"""
    gone = {f"A{t}" for t in j["off"]}
    return any(u["track"][0] == "A" and u["track"] not in gone and not u.get("muted")
               for u in cutwalk.walk(os.path.join(root, j["source_bin"]), j["mob_id"])["uses"])


def write_bin(root, r, out_path, tag):
    ids = []
    with seqbuild.Build(out_path) as b:
        for j in r["jobs"]:
            mobs = b.open(os.path.join(root, j["source_bin"]))
            old = mobs[norm_id(j["mob_id"])]
            seq = b.clone(old, f"{re.sub(r'_BR$', '', j['sequence'])}_{r.get('label', 'MIX')}_{tag}_BR")
            for o in papercut._walk(seq):
                b.keep(o)
            want = {(c["track"], c["at"], c["len"]): c["db"] for c in j["clips"] if c["db"] is not None}
            for t in seq.tracks:
                if t.media_kind != "sound" or type(t.component).__name__ != "Sequence":
                    continue
                if t.index in j.get("off", ()):
                    b.lay(seq, t, [b.filler("sound", int(t.component.length), seq.edit_rate)], seq.edit_rate)
                    continue
                pos, new = 0, []
                for x in t.component.components:
                    n = int(x.length)
                    if type(x).__name__ == "TransitionEffect":
                        pos -= n
                        new.append(x)
                        continue
                    db = want.get((f"A{t.index}", pos, n)) if type(x).__name__ != "Filler" else None
                    if db is not None and type(x).__name__ == "PanVolumeEffect":
                        x.level = avbfx.level(db); x.level_set = True
                        x.property_data["precomputed"] = None
                    elif db is not None:
                        x = avbfx.gain(b.g, b.keep, x, db, seq.edit_rate)
                    new.append(b.keep(x))
                    pos += n
                t.component.components = new
                b.keep(t.component)
            b.carry(mobs, seq)                             # what the copy still plays: a track left out leaves no clip behind
        ids = b.write()
    return ids


def verify(root, path, ids, r):
    """The levels are the planned ones, the tracks left out are empty, and nothing else changed."""
    out, bad = seqbuild.check(path), []
    key = lambda u: (u["track"], u["rec"], u["len"], norm_id(u["mob"]), u["src_in"])
    with avb.open(path) as f:
        mobs = {norm_id(str(i.mob.mob_id)): i.mob for i in f.content.items}
        for j, sid in zip(r["jobs"], ids):
            got = {(f"A{t.index}", pos, n): avbfx.to_db(s.level) if type(s).__name__ == "PanVolumeEffect" else 0.0
                   for t in mobs[norm_id(sid)].tracks if t.media_kind == "sound" for pos, n, s in seqbuild.parts(t)}
            gone = {f"A{t}" for t in j.get("off", ())}
            for c in j["clips"]:
                if c["track"] in gone:
                    continue                               # the edit check below finds a clip that is still there
                level, want = got.get((c["track"], c["at"], c["len"])), c["was"] if c["db"] is None else c["db"]
                if level is None or (level != want and abs(level - want) > 0.11):
                    bad.append(f"{j['sequence']} {c['track']} at {c['at']}: {level} dB instead of {want}")
            if [key(u) for u in cutwalk.walk(os.path.join(root, j["source_bin"]), j["mob_id"])["uses"] if u["track"] not in gone] != [key(u) for u in cutwalk.walk(path, sid)["uses"]]:
                bad.append(f"{j['sequence']}: the edit is not the same as in the source")
    out["readback_mismatches"] = bad[:10]
    out["ok"] = out["ok"] and not bad
    return out


def tracks_planned(r, j):
    """The tracks a plan covers. Plans made before 0.1.2 list them only in their levels, by number."""
    return j["tracks"] if "tracks" in j else sorted(int(k[1:]) for k in r["levels"])


def build(project, run=None, apply=False):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    run = newbin.run_folder(pname, "roughmix", run)
    r = json.load(open(os.path.join(run, "run.json")))
    tag, bin_name, dest = newbin.next_name(root, f"BR {r.get('label', 'MIX')}", dt.datetime.now().strftime("%y%m%d"))
    todo = {"ok": True, "stage": "build", "run": run, "bin": os.path.relpath(dest, root), "sequences": len(r["jobs"]),
            "clips": sum(1 for j in r["jobs"] for c in j["clips"] if c["db"] is not None),
            "clips_left_out": sum(1 for j in r["jobs"] for c in j["clips"] if c.get("off")), "names": [j["sequence"] for j in r["jobs"]][:20]}
    if not apply:
        return {**todo, "applied": False, "next": "apply=true writes this bin (Avid must be closed)"}
    newbin.check_target(root, dest, "the mix")
    for j in r["jobs"]:
        now = {i["mob_id"]: i for i in binread.read_bin(os.path.join(root, j["source_bin"]), with_media=False).to_dict()["items"]}.get(j["mob_id"])
        want = {t: ("db", 0.0) for t in tracks_planned(r, j)}
        same = now and now["length"] == j["frames"] and [(c["track"], c["at"], c["len"], c["was"]) for c in j["clips"]] == [
            (c["track"], c["at"], c["len"], c["was"]) for c in survey(os.path.join(root, j["source_bin"]), j["mob_id"], want, 1)]
        if not same:
            return {"ok": False, "stage": "build", "refused": f"{j['sequence']} changed since this plan was made: run stage='plan' again"}
    work = tempfile.mkdtemp(prefix="roughmix-", dir=os.path.expanduser("~/.binrunner"))
    try:
        built = os.path.join(work, bin_name)
        ids = write_bin(root, r, built, tag)
        v = verify(root, built, ids, r)
        if not v["ok"]:
            return {"ok": False, "stage": "build", "refused": "the bin did not pass its checks; nothing was written", "detail": v}
        h, why = newbin.place(root, built, dest, TOOL, run)
        if why:
            return {**todo, "ok": False, "applied": False, "refused": why}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    json.dump({**todo, "mob_ids": ids, "sha256": h, "verify": v}, open(os.path.join(run, "receipt.json"), "w"), indent=1)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"build: {todo['bin']} ({todo['clips']} clips)", {"run": run})
    return {**todo, "applied": True, "sha256": h, "verify": v, "undo": f"delete {os.path.relpath(dest, root)} with Avid closed",
            "next": f"open {pname} in Avid: the mixed copies are in {todo['bin']}"}


def rough_mix(project, levels=None, sequence=None, bin=None, stage="plan", apply=False, run=None, label=None):
    if stage == "plan":
        return plan(project, levels, sequence, bin, label)
    if stage == "build":
        return build(project, run, apply)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, build)"}
