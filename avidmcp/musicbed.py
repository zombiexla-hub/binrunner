"""music_bed: find music for a set of finished cuts and lay it under them.

Every song in a bin (or the ones named) is analysed once. Each cut then gets the song that fits its length best: a clean edit
that keeps the song's own ending first, then an edit to check by ear, then a dissolve into the ending, then a fade. A song that
is already under one cut of the set is passed over while another one fits, so a set of cuts does not repeat itself.

  stage="plan"   which song goes under which cut, with a preview WAV each, in ~/.binrunner/reports/<project>/musicbed_<stamp>/
  stage="build"  apply=true, Avid closed: copies of the cuts with the music on its own tracks, in a NEW bin
                 `_BINRUNNER/BR MUSIC BED <YYMMDD>[.n]` of a duplicate. The cuts themselves are not changed."""
from __future__ import annotations
import datetime as dt, json, os, re, shutil, tempfile, time

import avb

from . import avbfx, binread, cutwalk, footage, guard, musicedit, musicfit, newbin, papercut, paths, project as proj, roughmix, seqbuild, store
from .mobid import norm_id

TOOL = "music_bed"
SHORT_S = 1.5                                  # a song may end this much before the picture does
RANK = {"clean": 0.0, "by_ear": 1.0, "dissolve": 2.0, "fade": 2.5}
AGAIN = 3.0                                    # what using a song a second time costs: more than any difference in quality


def options(song, seconds, fps, clip_len, dissolve=2):
    """The ways this song covers a cut of `seconds`, best first; never longer than the cut."""
    total, out = int(round(seconds * fps)), []
    target, tol = seconds - SHORT_S / 2, SHORT_S / 2
    if seconds - SHORT_S <= song["end"] <= seconds:
        out.append({"pieces": [(0.0, song["end"])], "length": round(song["end"], 3), "alike": 1.0, "edits": [], "quality": "clean"})
    out += [dict(p, quality="clean") for p in musicfit.fit(song, target, tol, top=1)]
    if not out:
        out += [dict(p, quality="by_ear") for p in musicfit.fit(song, target, tol, musicfit.BY_EAR, top=1)]
    for p, q in ((musicfit.blend(song, target, tol), "dissolve"), (musicfit.fade_out(song, seconds), "fade")):
        if p:
            out.append(dict(p, quality=q))
    good = []
    for o in out:
        o["frames"] = musicfit.frames(o, fps, dissolve, clip_len)
        over = sum(p["len"] for p in o["frames"]) - total
        if 0 < over <= 2:                       # rounding only
            o["frames"][-1]["len"] -= over
        o["fade_frames"] = int(round(musicedit.FADE_S * fps)) if o.get("fade") else 0
        if over <= 2 and all(p["len"] > 0 for p in o["frames"]):
            good.append(o)
    return good


def choose(cuts, songs):
    """cuts: {cut: {song: [options]}} -> {cut: (song, option)}. The cuts with the fewest songs to pick from go first."""
    used, out = {}, {}
    for cut in sorted(cuts, key=lambda c: (sum(1 for s in songs if cuts[c].get(s)), c)):
        rows = [(RANK[o["quality"]] + AGAIN * used.get(s, 0) + (1 - o["alike"]), n, s, o) for n, s in enumerate(songs) for o in cuts[cut].get(s, [])[:1]]
        if rows:
            _, _, s, o = min(rows, key=lambda r: r[:2])
            out[cut] = (s, o)
            used[s] = used.get(s, 0) + 1
    return out


def used_tracks(bin_path, mob_id):
    """{sound track number: does anything play on it}."""
    work = tempfile.mkdtemp(prefix="binrunner-")
    try:
        with avb.open(shutil.copy2(bin_path, os.path.join(work, "s.avb"))) as f:
            seq = next(i.mob for i in f.content.items if norm_id(str(i.mob.mob_id)) == norm_id(mob_id))
            return {t.index: bool(seqbuild.parts(t)) for t in seq.tracks if t.media_kind == "sound"}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def plan(project, sequences=None, bin=None, songs_bin=None, songs=None, tracks=None, level=-15.0):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    no = lambda why, **k: {"ok": False, "stage": "plan", "refused": why, **k}
    if not songs_bin and not songs:
        return no("name the bin the music is in (songs_bin), or the songs")
    if not -60 <= float(level) <= 12:
        return no("level is -60 to 12 dB")
    try:
        want = sorted(roughmix.tracks_of(tracks)) if tracks else None
    except ValueError as e:
        return no(str(e))
    if want and len(want) != 2:
        return no("tracks names two sound tracks for left and right, such as A3-A4")
    names = [sequences] if isinstance(sequences, str) else list(sequences or [])
    if names:
        found = [seqbuild.find_sequence(root, n, bin) for n in names]
    elif bin:
        p = proj.resolve_bin(root, bin)
        found = [(p, i) for i in binread.read_bin(p, with_media=False).to_dict()["items"] if i["kind"] == "sequence"]
    else:
        return no("name the cuts, or a bin to put music under every sequence in it")
    if songs:
        clips = [musicedit.find_song(root, s, songs_bin) for s in ([songs] if isinstance(songs, str) else songs)]
    else:
        p = proj.resolve_bin(root, songs_bin)
        clips = [(p, i) for i in binread.read_bin(p, with_media=True).to_dict()["items"] if i["kind"] == "clip" and i["audio_tracks"] and not i["video_tracks"]]
    if not found or not clips:
        return no("that bin holds no sequence" if not found else "that bin holds no music")
    skipped, lib = [], {}
    rates = {round(seqbuild.exact_rate(i["edit_rate"]), 3) for _, i in found}
    if len(rates) > 1:
        return no(f"the cuts run at different frame rates ({sorted(rates)}): do one rate at a time")
    fps = seqbuild.exact_rate(found[0][1]["edit_rate"])
    for p, it in clips:
        if abs(seqbuild.exact_rate(it["edit_rate"]) - fps) > 0.01:
            skipped.append({"song": it["name"], "why": f"the clip runs at {it['edit_rate']}, the cuts at {fps:.3f}"}); continue
        try:
            media = paths.check_read(musicedit.song_file(it))
            lib[it["mob_id"]] = {"bin": p, "item": it, "media": media, "song": footage._cached(media, f"song1:{fps:.3f}", lambda: musicfit.analyse(media, fps))}
        except (OSError, RuntimeError, ValueError) as e:
            skipped.append({"song": it["name"], "why": str(e)[:160]})
    cuts, fits, seen = {}, {}, set()
    for p, it in found:
        if it["mob_id"] in seen:
            continue
        seen.add(it["mob_id"])
        have = used_tracks(p, it["mob_id"])
        pair = want
        if pair is None:                       # the first empty odd and even pair above everything that plays
            top = max([k for k, on in have.items() if on] or [0])
            pair = [top + 1 + top % 2, top + 2 + top % 2]
        elif any(have.get(k) for k in pair):
            skipped.append({"cut": it["name"], "why": f"something already plays on {tracks}"}); continue
        if pair[1] > 24:
            skipped.append({"cut": it["name"], "why": "no free pair of sound tracks (Avid has 24)"}); continue
        secs = it["length"] / fps
        cuts[it["mob_id"]] = {"source_bin": os.path.relpath(p, root), "sequence": it["name"], "mob_id": it["mob_id"], "frames_total": it["length"], "tracks": pair}
        fits[it["mob_id"]] = {k: options(v["song"], secs, fps, v["item"]["length"]) for k, v in lib.items()} if secs >= 8 else {}
    picked = choose(fits, list(lib))
    skipped += [{"cut": c["sequence"], "why": "no song here covers its length" if c["frames_total"] / fps >= 8 else "shorter than 8 seconds"} for k, c in cuts.items() if k not in picked]
    if not picked:
        return no("no cut could be given music", skipped=skipped)
    out = os.path.join(newbin.REPORT_DIR, pname, "musicbed_" + dt.datetime.now().strftime("%y%m%d_%H%M%S_%f")[:20])
    os.makedirs(out)
    jobs = []
    for k, c in cuts.items():
        if k not in picked:
            continue
        s, o = picked[k]
        v = lib[s]
        wav = os.path.join(out, re.sub(r"[^A-Za-z0-9._-]+", "_", c["sequence"]) + ".wav")
        musicfit.render(v["media"], o["frames"], fps, wav, o["fade_frames"])
        jobs.append({**c, "song": v["item"]["name"], "song_bin": os.path.relpath(v["bin"], root), "song_id": s, "source": musicedit._stamp(v["item"]),
                     "audio_tracks": min(2, v["item"]["audio_tracks"]), "quality": o["quality"], "alike": o["alike"], "length": o["length"], "edits": len(o["edits"]),
                     "pieces": o["frames"], "fade_frames": o["fade_frames"], "preview": wav})
    json.dump({"when": dt.datetime.now().isoformat(timespec="seconds"), "fps": fps, "level": float(level), "jobs": jobs}, open(os.path.join(out, "run.json"), "w"), indent=1)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"plan: {len(jobs)} cuts, {len({j['song_id'] for j in jobs})} songs", {"run": out})
    return {"ok": True, "stage": "plan", "run": out, "cuts": len(jobs), "songs_heard": len(lib), "songs_used": len({j["song_id"] for j in jobs}), "level_db": float(level),
            "music": [{"cut": j["sequence"], "seconds": round(j["frames_total"] / fps, 1), "song": j["song"], "quality": j["quality"], "edits": j["edits"],
                       "tracks": "A{}-A{}".format(*j["tracks"]), "preview": j["preview"]} for j in jobs], "skipped": skipped,
            "listen": [j["sequence"] for j in jobs if j["quality"] in ("by_ear", "dissolve")], "next": "stage='build' with apply=true (Avid closed) writes copies with the music in a new bin"}


def write_bin(root, r, out_path, tag):
    with seqbuild.Build(out_path) as b:
        for j in r["jobs"]:
            mobs, songs = b.open(os.path.join(root, j["source_bin"])), b.open(os.path.join(root, j["song_bin"]))
            old, song = mobs[norm_id(j["mob_id"])], songs[norm_id(j["song_id"])]
            b.carry(mobs, old)
            b.hidden.setdefault(norm_id(j["song_id"]), song)
            b.carry(songs, song)
            seq = b.clone(old, f"{re.sub(r'_BR$', '', j['sequence'])}_MUSIC_{tag}_BR")
            for o in papercut._walk(seq):
                b.keep(o)
            rate, tr = seq.edit_rate, list(seq.tracks)
            model = next(t for t in old.tracks if t.media_kind == "sound")
            for n in range(1, j["tracks"][1] + 1):                        # Avid's sound tracks run without a gap
                if not any(t.media_kind == "sound" and t.index == n for t in tr):
                    t = model.copy(b.g)
                    t.index = n
                    for o in papercut._walk(t):
                        b.keep(o)
                    b.lay(seq, t, [b.filler("sound", j["frames_total"], rate)], rate)
                    tr.insert(max(k for k, x in enumerate(tr) if x.media_kind == "sound" and x.index < n) + 1 if n > 1 else 0, t)
            for side, n in enumerate(j["tracks"]):
                tid = min(side + 1, j["audio_tracks"])                    # a mono song plays on both sides
                comps = [avbfx.gain(b.g, b.keep, x, r["level"], rate) if type(x).__name__ == "SourceClip" and r["level"] else x
                         for x in musicedit.music_parts(b.g, b.keep, song.mob_id, tid, j["pieces"], rate, j["fade_frames"])]
                left = j["frames_total"] - sum(p["len"] for p in j["pieces"])
                b.lay(seq, next(t for t in tr if t.media_kind == "sound" and t.index == n), comps + ([b.filler("sound", left, rate)] if left else []), rate)
            seq.tracks = tr
        return b.write()


def verify(root, path, ids, r):
    """The music is what was planned, and everything else plays as it did."""
    out, bad = seqbuild.check(path), []
    key = lambda u: (u["track"], u["rec"], u["len"], norm_id(u["mob"]), u["src_in"])
    with avb.open(path) as f:
        mobs = {norm_id(str(i.mob.mob_id)): i.mob for i in f.content.items}
        for j, sid in zip(r["jobs"], ids):
            seq, mine = mobs[norm_id(sid)], {f"A{n}" for n in j["tracks"]}
            for side, n in enumerate(j["tracks"]):
                t = next(t for t in seq.tracks if t.media_kind == "sound" and t.index == n)
                got = []
                for x in t.component.components:
                    if type(x).__name__ in ("SourceClip", "PanVolumeEffect"):
                        c = seqbuild.clip_of(x)
                        db = avbfx.to_db(x.level) if type(x).__name__ == "PanVolumeEffect" else 0.0
                        got.append((int(x.length), int(c.start_time), int(c.track_id), norm_id(str(c.mob_id)), abs(db - r["level"]) < 0.11))
                want = [(p["len"] + p["dissolve"], p["in"] - p["dissolve"], min(side + 1, j["audio_tracks"]), norm_id(j["song_id"]), True) for p in j["pieces"]]
                fades = [int(x.length) for x in t.component.components if type(x).__name__ == "TransitionEffect"]
                if got != want or fades != [p["dissolve"] for p in j["pieces"] if p["dissolve"]] + ([j["fade_frames"]] if j["fade_frames"] else []):
                    bad.append(f"{j['sequence']} A{n}: the music reads back as {got}, the plan is {want}")
            was = [key(u) for u in cutwalk.walk(os.path.join(root, j["source_bin"]), j["mob_id"])["uses"]]
            now = [key(u) for u in cutwalk.walk(path, sid)["uses"] if u["track"] not in mine]
            if sorted(was) != sorted(now):
                bad.append(f"{j['sequence']}: the picture or its sound is not the same as in the cut")
    out["readback_mismatches"] = bad[:10]
    out["ok"] = out["ok"] and not bad
    return out


def build(project, run=None, apply=False):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    run = newbin.run_folder(pname, "musicbed", run)
    r = json.load(open(os.path.join(run, "run.json")))
    tag, bin_name, dest = newbin.next_name(root, "BR MUSIC BED", dt.datetime.now().strftime("%y%m%d"))
    todo = {"ok": True, "stage": "build", "run": run, "bin": os.path.relpath(dest, root), "cuts": len(r["jobs"]), "songs": len({j["song_id"] for j in r["jobs"]}),
            "level_db": r["level"], "names": [j["sequence"] for j in r["jobs"]][:20]}
    if not apply:
        return {**todo, "applied": False, "next": "apply=true writes this bin (Avid must be closed)"}
    newbin.check_target(root, dest, "the cuts with music")
    for j in r["jobs"]:
        src = os.path.join(root, j["source_bin"])
        now = next((i for i in binread.read_bin(src, with_media=False).to_dict()["items"] if i["mob_id"] == j["mob_id"]), None)
        have = used_tracks(src, j["mob_id"]) if now else {}
        if not now or now["length"] != j["frames_total"] or any(have.get(n) for n in j["tracks"]) or \
                musicedit.changed(os.path.join(root, j["song_bin"]), {"mob_id": j["song_id"], "source": j["source"]}):
            return {"ok": False, "stage": "build", "refused": f"{j['sequence']} or its song changed since this plan was made: run stage='plan' again"}
    work = tempfile.mkdtemp(prefix="musicbed-", dir=os.path.expanduser("~/.binrunner"))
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
    store.log_run(store.connect(), TOOL, pname, t0, True, f"build: {todo['bin']} ({todo['cuts']} cuts)", {"run": run})
    return {**todo, "applied": True, "sha256": h, "verify": v, "undo": f"delete {os.path.relpath(dest, root)} with Avid closed",
            "next": f"open {pname} in Avid: the cuts with music are in {todo['bin']}"}


def music_bed(project, sequences=None, bin=None, songs_bin=None, songs=None, tracks=None, level=-15.0, stage="plan", apply=False, run=None):
    if stage == "plan":
        return plan(project, sequences, bin, songs_bin, songs, tracks, level)
    if stage == "build":
        return build(project, run, apply)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, build)"}
